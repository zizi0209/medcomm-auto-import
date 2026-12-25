"""Keyless public client for Vietnam DAV (dichvucong.dav.gov.vn/congbothuoc) and XLSX export."""

from io import BytesIO
import logging
import re
import time
import httpx
import openpyxl
from pydantic import BaseModel, ConfigDict, ValidationError
from app.db import utc_now_iso
from app.models import DavCatalogEntry
from app.services.dav_matching import extract_meaningful_tokens
from app.services.medcomm_rules import normalize_fuzzy_key


logger = logging.getLogger(__name__)

DAV_PUBLIC_URL = "https://dichvucong.dav.gov.vn/api/services/app/soDangKy/GetAllPublicServerPaging"
DAV_REFERER_URL = "https://dichvucong.dav.gov.vn/congbothuoc/index"
DAV_ORIGIN_URL = "https://dichvucong.dav.gov.vn"
DAV_SOURCE_LABEL = "dichvucong.dav.gov.vn"

DEFAULT_DAV_SYNC_QUERIES: tuple[str, ...] = (
    "Mekophar",
    "Domesco",
    "DHG",
    "Imexpharm",
    "Traphaco",
    "Hà Tây",
    "Hải Dương",
    "Usarichpharm",
    "150",
    "3/2",
    "Boston",
    "Stellapharm",
)


class DavLookupError(Exception):
    """Explicit error raised when querying dichvucong.dav.gov.vn fails after retries."""


class DavPublicRegistrationInfo(BaseModel):
    """Nested registration metadata returned by DAV public search."""

    model_config = ConfigDict(extra="ignore")

    ngayCapSoDangKy: str | None = None
    ngayHetHanSoDangKy: str | None = None
    soQuyetDinh: str | None = None
    dotCap: str | None = None


class DavPublicBasicInfo(BaseModel):
    """Nested active-ingredient and formulation fields returned by DAV public search."""

    model_config = ConfigDict(extra="ignore")

    hoatChatChinh: str | None = None
    hamLuong: str | None = None
    dangBaoChe: str | None = None
    dongGoi: str | None = None


class DavPublicManufacturerInfo(BaseModel):
    """Nested manufacturer fields returned by DAV public search."""

    model_config = ConfigDict(extra="ignore")

    tenCongTySanXuat: str | None = None
    nuocSanXuat: str | None = None


class DavPublicApplicantInfo(BaseModel):
    """Nested applicant company fields returned by DAV public search."""

    model_config = ConfigDict(extra="ignore")

    tenCongTyDangKy: str | None = None
    nuocDangKy: str | None = None


class DavPublicDrugItem(BaseModel):
    """Validated drug item from DAV GetAllPublicServerPaging response."""

    model_config = ConfigDict(extra="ignore")

    id: int
    tenThuoc: str | None = None
    soDangKy: str | None = None
    soDangKyCu: str | None = None
    isHetHan: bool | None = None
    isDaRutSoDangKy: bool | None = None
    thongTinDangKyThuoc: DavPublicRegistrationInfo | None = None
    thongTinThuocCoBan: DavPublicBasicInfo | None = None
    congTyDangKy: DavPublicApplicantInfo | None = None
    congTySanXuat: DavPublicManufacturerInfo | None = None


class DavPublicPagingResult(BaseModel):
    """Validated paging container from DAV GetAllPublicServerPaging response."""

    model_config = ConfigDict(extra="ignore")

    totalCount: int
    items: list[DavPublicDrugItem]


class DavPublicResponseEnvelope(BaseModel):
    """Validated ABP response envelope from dichvucong.dav.gov.vn."""

    model_config = ConfigDict(extra="ignore")

    success: bool
    result: DavPublicPagingResult | None = None


def _clean_text(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(value.split())


def _item_to_catalog_entry(item: DavPublicDrugItem, timestamp: str) -> DavCatalogEntry | None:
    if item.isDaRutSoDangKy is True:
        return None
    ten_thuoc = _clean_text(item.tenThuoc)
    so_dang_ky = _clean_text(item.soDangKy)
    so_dang_ky_cu = _clean_text(item.soDangKyCu)
    if not ten_thuoc or (not so_dang_ky and not so_dang_ky_cu):
        return None

    basic = item.thongTinThuocCoBan or DavPublicBasicInfo()
    maker = item.congTySanXuat or DavPublicManufacturerInfo()
    applicant = item.congTyDangKy or DavPublicApplicantInfo()

    hang_san_xuat = _clean_text(maker.tenCongTySanXuat) or _clean_text(applicant.tenCongTyDangKy)
    nuoc_san_xuat = _clean_text(maker.nuocSanXuat) or _clean_text(applicant.nuocDangKy)

    return DavCatalogEntry(
        id=0,
        so_dang_ky=so_dang_ky or so_dang_ky_cu,
        so_dang_ky_cu=so_dang_ky_cu,
        ma_duoc_quoc_gia="",
        ten_thuoc=ten_thuoc,
        ten_thuoc_norm=normalize_fuzzy_key(ten_thuoc),
        hoat_chat=_clean_text(basic.hoatChatChinh),
        ham_luong=_clean_text(basic.hamLuong),
        dang_bao_che=_clean_text(basic.dangBaoChe),
        quy_cach_dong_goi=_clean_text(basic.dongGoi),
        hang_san_xuat=hang_san_xuat,
        nuoc_san_xuat=nuoc_san_xuat,
        don_vi_tinh="",
        gia_ke_khai=None,
        source_file=DAV_SOURCE_LABEL,
        updated_at=timestamp,
    )


def _extract_dav_manufacturer_filter(hang_san_xuat: str) -> str:
    norm = normalize_fuzzy_key(hang_san_xuat)
    if not norm or norm == "null":
        return ""
    mapping: tuple[tuple[str, str], ...] = (
        ("mekophar", "Mekophar"),
        ("domesco", "Domesco"),
        ("hau giang", "Hậu Giang"),
        ("dhg", "Hậu Giang"),
        ("traphaco", "Traphaco"),
        ("imexpharm", "Imexpharm"),
        ("pymepharco", "Pymepharco"),
        ("stellapharm", "Stellapharm"),
        ("stada", "Stellapharm"),
        ("hai duong", "Hải Dương"),
        ("ha tay", "Hà Tây"),
        ("150", "150"),
        ("cophavina", "150"),
        ("3 2", "3/2"),
        ("ftpharma", "3/2"),
        ("vinphaco", "Vĩnh Phúc"),
        ("vinh phuc", "Vĩnh Phúc"),
        ("bao nguyen", "Bảo Nguyên"),
        ("usarichpharm", "Usarichpharm"),
        ("boston", "Boston"),
        ("pharmedic", "Pharmedic"),
        ("opc", "OPC"),
        ("vidipha", "Vidipha"),
        ("pharbaco", "Pharbaco"),
        ("danapha", "Danapha"),
        ("opv", "OPV"),
        ("sanofi", "Sanofi"),
        ("servier", "Servier"),
        ("bayer", "Bayer"),
        ("novartis", "Novartis"),
        ("roche", "Roche"),
    )
    for trigger, filter_val in mapping:
        if trigger in norm:
            return filter_val
    return ""


def _deduplicate_entries(entries: list[DavCatalogEntry]) -> list[DavCatalogEntry]:
    seen: set[tuple[str, str]] = set()
    unique: list[DavCatalogEntry] = []
    for entry in entries:
        key = (entry.so_dang_ky.strip().upper(), entry.ten_thuoc_norm)
        if key in seen:
            continue
        seen.add(key)
        unique.append(entry)
    return unique


class DavPublicConnector:
    """Connector for the keyless public drug registry at dichvucong.dav.gov.vn."""

    def __init__(self, timeout_seconds: float, max_attempts: int) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_attempts = max_attempts
        self._headers: dict[str, str] = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": DAV_ORIGIN_URL,
            "Referer": DAV_REFERER_URL,
        }

    def query_paging(
        self,
        filter_text: str,
        so_dang_ky: str,
        so_dang_ky_cu: str,
        ten_thuoc: str,
        hoat_chat: str,
        hang_san_xuat: str,
        skip_count: int,
        max_result_count: int,
    ) -> tuple[int, list[DavCatalogEntry]]:
        """Execute a single paged query against GetAllPublicServerPaging with retries."""
        filter_obj: dict[str, str] = {}
        if so_dang_ky.strip():
            filter_obj["SoDangKy"] = so_dang_ky.strip()
        if so_dang_ky_cu.strip():
            filter_obj["SoDangKyCu"] = so_dang_ky_cu.strip()
        if ten_thuoc.strip():
            filter_obj["TenThuoc"] = ten_thuoc.strip()
        if hoat_chat.strip():
            filter_obj["HoatChatChinh"] = hoat_chat.strip()
        if hang_san_xuat.strip():
            filter_obj["TenCongTySanXuat"] = hang_san_xuat.strip()

        payload: dict[str, object] = {
            "filterText": filter_text.strip(),
            "SoDangKyThuoc": filter_obj,
            "KichHoat": True,
            "skipCount": skip_count,
            "maxResultCount": max_result_count,
            "sorting": None,
        }

        last_error: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    response = client.post(DAV_PUBLIC_URL, headers=self._headers, json=payload)
                if response.status_code != 200:
                    raise DavLookupError(
                        f"DAV query failed with HTTP {response.status_code} for payload={payload}: "
                        f"{response.text[:300]}"
                    )
                envelope = DavPublicResponseEnvelope.model_validate(response.json())
                if not envelope.success or envelope.result is None:
                    raise DavLookupError(
                        f"DAV query returned unsuccessful envelope for payload={payload}: "
                        f"{response.text[:300]}"
                    )
                now = utc_now_iso()
                entries: list[DavCatalogEntry] = []
                for item in envelope.result.items:
                    converted = _item_to_catalog_entry(item, now)
                    if converted is not None:
                        entries.append(converted)
                return envelope.result.totalCount, entries
            except (httpx.HTTPError, ValidationError, ValueError, DavLookupError) as exc:
                last_error = exc
                logger.warning(
                    "DAV lookup attempt failed",
                    extra={
                        "attempt": attempt,
                        "max_attempts": self.max_attempts,
                        "filter_text": filter_text,
                        "filter_obj": filter_obj,
                        "error": str(exc),
                    },
                )
                if attempt < self.max_attempts:
                    time.sleep(0.5 * attempt)

        raise DavLookupError(
            f"Tra cứu dichvucong.dav.gov.vn thất bại sau {self.max_attempts} lần thử "
            f"(filterText='{filter_text}', filters={filter_obj}): {last_error}"
        ) from last_error

    def search_entries(self, query: str, sdk: str, limit: int) -> list[DavCatalogEntry]:
        """Search public DAV records interactively by registration number or keyword."""
        collected: list[DavCatalogEntry] = []
        clean_sdk = sdk.strip()
        clean_query = query.strip()

        if clean_sdk:
            _, sdk_hits = self.query_paging(
                filter_text=clean_sdk,
                so_dang_ky="",
                so_dang_ky_cu="",
                ten_thuoc="",
                hoat_chat="",
                hang_san_xuat="",
                skip_count=0,
                max_result_count=min(limit, 50),
            )
            collected.extend(sdk_hits)

        if clean_query and len(collected) < limit:
            _, text_hits = self.query_paging(
                filter_text=clean_query,
                so_dang_ky="",
                so_dang_ky_cu="",
                ten_thuoc="",
                hoat_chat="",
                hang_san_xuat="",
                skip_count=0,
                max_result_count=min(limit, 50),
            )
            collected.extend(text_hits)

        return _deduplicate_entries(collected)[:limit]

    def lookup_candidates_for_item(
        self,
        product_name: str,
        active_ingredient: str,
        manufacturer: str,
        sdk: str,
    ) -> list[DavCatalogEntry]:
        """Run targeted DAV queries using SĐK, active ingredient, drug name, and manufacturer."""
        collected: list[DavCatalogEntry] = []

        if sdk.strip():
            _, hits = self.query_paging(
                filter_text=sdk.strip(),
                so_dang_ky="",
                so_dang_ky_cu="",
                ten_thuoc="",
                hoat_chat="",
                hang_san_xuat="",
                skip_count=0,
                max_result_count=20,
            )
            collected.extend(hits)
            if collected:
                return _deduplicate_entries(collected)

        mfg_filter = _extract_dav_manufacturer_filter(manufacturer)
        primary_active = re.split(r"[+;]", active_ingredient)[0].strip()

        if primary_active and mfg_filter:
            _, active_hits = self.query_paging(
                filter_text="",
                so_dang_ky="",
                so_dang_ky_cu="",
                ten_thuoc="",
                hoat_chat=primary_active,
                hang_san_xuat=mfg_filter,
                skip_count=0,
                max_result_count=50,
            )
            collected.extend(active_hits)

        meaningful_tokens = [
            tok for tok in extract_meaningful_tokens(product_name) if not tok.isdigit() and len(tok) >= 4
        ]
        brand_token = meaningful_tokens[0] if meaningful_tokens else ""

        if brand_token and mfg_filter and (
            not collected or normalize_fuzzy_key(brand_token) != normalize_fuzzy_key(primary_active)
        ):
            _, brand_hits = self.query_paging(
                filter_text="",
                so_dang_ky="",
                so_dang_ky_cu="",
                ten_thuoc=brand_token,
                hoat_chat="",
                hang_san_xuat=mfg_filter,
                skip_count=0,
                max_result_count=50,
            )
            collected.extend(brand_hits)

        if not collected and brand_token and normalize_fuzzy_key(brand_token) != normalize_fuzzy_key(primary_active):
            _, brand_only_hits = self.query_paging(
                filter_text="",
                so_dang_ky="",
                so_dang_ky_cu="",
                ten_thuoc=brand_token,
                hoat_chat="",
                hang_san_xuat="",
                skip_count=0,
                max_result_count=50,
            )
            collected.extend(brand_only_hits)

        if not collected:
            fallback_query = primary_active or brand_token
            if fallback_query:
                _, fallback_hits = self.query_paging(
                    filter_text=fallback_query,
                    so_dang_ky="",
                    so_dang_ky_cu="",
                    ten_thuoc="",
                    hoat_chat="",
                    hang_san_xuat="",
                    skip_count=0,
                    max_result_count=50,
                )
                collected.extend(fallback_hits)

        return _deduplicate_entries(collected)

    def sync_catalog_by_queries(
        self,
        queries: list[str],
        max_pages_per_query: int,
    ) -> tuple[list[str], list[DavCatalogEntry]]:
        """Download paged drug records from DAV for the given manufacturer or keyword queries."""
        effective_queries = [q.strip() for q in queries if q.strip()]
        if not effective_queries:
            effective_queries = list(DEFAULT_DAV_SYNC_QUERIES)

        all_entries: list[DavCatalogEntry] = []
        for query in effective_queries:
            mfg_filter = _extract_dav_manufacturer_filter(query)
            use_mfg_field = bool(mfg_filter) and (
                normalize_fuzzy_key(query) in ("150", "3 2", "dhg")
                or normalize_fuzzy_key(mfg_filter) == normalize_fuzzy_key(query)
            )
            for page_idx in range(max_pages_per_query):
                skip_count = page_idx * 50
                total_count, page_entries = self.query_paging(
                    filter_text="" if use_mfg_field else query,
                    so_dang_ky="",
                    so_dang_ky_cu="",
                    ten_thuoc="",
                    hoat_chat="",
                    hang_san_xuat=mfg_filter if use_mfg_field else "",
                    skip_count=skip_count,
                    max_result_count=50,
                )
                if not page_entries and page_idx == 0 and use_mfg_field:
                    total_count, page_entries = self.query_paging(
                        filter_text=query,
                        so_dang_ky="",
                        so_dang_ky_cu="",
                        ten_thuoc="",
                        hoat_chat="",
                        hang_san_xuat="",
                        skip_count=0,
                        max_result_count=50,
                    )
                all_entries.extend(page_entries)
                if skip_count + 50 >= total_count or not page_entries:
                    break

        return effective_queries, _deduplicate_entries(all_entries)


def export_dav_entries_to_xlsx(entries: list[DavCatalogEntry]) -> bytes:
    """Export persisted DAV catalog entries into an .xlsx file compatible with DavImporter."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "DanhMucThuoc_DAV"
    ws.append(
        [
            "Số đăng ký",
            "Số ĐK cũ",
            "Mã dược quốc gia",
            "Tên thuốc",
            "Hoạt chất",
            "Hàm lượng",
            "Dạng bào chế",
            "Quy cách đóng gói",
            "Hãng sản xuất",
            "Nước sản xuất",
            "Đơn vị tính",
            "Giá kê khai",
        ]
    )
    for entry in entries:
        ws.append(
            [
                entry.so_dang_ky,
                entry.so_dang_ky_cu,
                entry.ma_duoc_quoc_gia,
                entry.ten_thuoc,
                entry.hoat_chat,
                entry.ham_luong,
                entry.dang_bao_che,
                entry.quy_cach_dong_goi,
                entry.hang_san_xuat,
                entry.nuoc_san_xuat,
                entry.don_vi_tinh,
                entry.gia_ke_khai,
            ]
        )
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()
