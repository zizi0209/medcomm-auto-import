"""Importer for DAV (dichvucong.dav.gov.vn) and Medcomm product catalog files."""

import csv
from io import BytesIO, StringIO
import openpyxl
from app.db import utc_now_iso
from app.models import DavCatalogEntry, DavImportResult
from app.services.medcomm_rules import normalize_fuzzy_key


COLUMN_ALIASES: dict[str, str] = {
    "so dang ky": "so_dang_ky",
    "sdk": "so_dang_ky",
    "so dang ky ()": "so_dang_ky",
    "so dk cu": "so_dang_ky_cu",
    "so dang ky cu": "so_dang_ky_cu",
    "ma duoc quoc gia": "ma_duoc_quoc_gia",
    "ma duoc": "ma_duoc_quoc_gia",
    "ten thuoc": "ten_thuoc",
    "ten san pham": "ten_thuoc",
    "ten san pham ()": "ten_thuoc",
    "hoat chat": "hoat_chat",
    "hoat chat chinh": "hoat_chat",
    "hoat chat chinh ()": "hoat_chat",
    "ham luong": "ham_luong",
    "nong do": "ham_luong",
    "ham luong nong do": "ham_luong",
    "ham luong nong do ()": "ham_luong",
    "dang bao che": "dang_bao_che",
    "quy cach dong goi": "quy_cach_dong_goi",
    "dang dong goi": "quy_cach_dong_goi",
    "dang dong goi ()": "quy_cach_dong_goi",
    "hang san xuat": "hang_san_xuat",
    "co so san xuat": "hang_san_xuat",
    "cong ty san xuat": "hang_san_xuat",
    "hang san xuat ()": "hang_san_xuat",
    "nuoc san xuat": "nuoc_san_xuat",
    "nuoc san xuat ()": "nuoc_san_xuat",
    "don vi tinh": "don_vi_tinh",
    "don vi tinh nho nhat ()": "don_vi_tinh",
    "gia ke khai": "gia_ke_khai",
    "gia dang ky": "gia_ke_khai",
}


def _parse_optional_price(raw_val: object) -> float | None:
    if raw_val is None:
        return None
    text = str(raw_val).replace(",", "").replace(" ", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _map_header_indices(header_cells: list[str]) -> dict[str, int]:
    indices: dict[str, int] = {}
    for idx, cell_text in enumerate(header_cells):
        norm = normalize_fuzzy_key(cell_text)
        mapped = COLUMN_ALIASES.get(norm)
        if mapped is not None and mapped not in indices:
            indices[mapped] = idx
    return indices


def _rows_to_catalog_entries(
    rows: list[list[str]],
    source_file: str,
) -> tuple[list[DavCatalogEntry], int]:
    header_row_idx = -1
    col_map: dict[str, int] = {}
    for idx, row in enumerate(rows[:15]):
        candidate_map = _map_header_indices(row)
        if "ten_thuoc" in candidate_map and (
            "so_dang_ky" in candidate_map or "hoat_chat" in candidate_map or "ma_duoc_quoc_gia" in candidate_map
        ):
            header_row_idx = idx
            col_map = candidate_map
            break

    if header_row_idx == -1:
        raise ValueError(
            f"Không nhận diện được cột tiêu đề chuẩn (Tên thuốc / Số đăng ký / Hoạt chất) trong file '{source_file}'."
        )

    now = utc_now_iso()
    entries: list[DavCatalogEntry] = []
    skipped = 0

    def _get(row: list[str], field: str) -> str:
        col_idx = col_map.get(field)
        if col_idx is None or col_idx >= len(row):
            return ""
        return row[col_idx].strip()

    for row in rows[header_row_idx + 1 :]:
        ten_thuoc = _get(row, "ten_thuoc")
        if not ten_thuoc:
            skipped += 1
            continue
        entries.append(
            DavCatalogEntry(
                id=0,
                so_dang_ky=_get(row, "so_dang_ky"),
                so_dang_ky_cu=_get(row, "so_dang_ky_cu"),
                ma_duoc_quoc_gia=_get(row, "ma_duoc_quoc_gia"),
                ten_thuoc=ten_thuoc,
                ten_thuoc_norm=normalize_fuzzy_key(ten_thuoc),
                hoat_chat=_get(row, "hoat_chat"),
                ham_luong=_get(row, "ham_luong"),
                dang_bao_che=_get(row, "dang_bao_che"),
                quy_cach_dong_goi=_get(row, "quy_cach_dong_goi"),
                hang_san_xuat=_get(row, "hang_san_xuat"),
                nuoc_san_xuat=_get(row, "nuoc_san_xuat"),
                don_vi_tinh=_get(row, "don_vi_tinh"),
                gia_ke_khai=_parse_optional_price(_get(row, "gia_ke_khai")),
                source_file=source_file,
                updated_at=now,
            )
        )
    return entries, skipped


def parse_dav_catalog_file(raw_bytes: bytes, filename: str) -> tuple[list[DavCatalogEntry], DavImportResult]:
    """Parse an uploaded .xlsx or .csv DAV/Medcomm catalog file into DavCatalogEntry records."""
    lower_name = filename.lower()
    rows: list[list[str]] = []

    if lower_name.endswith(".xlsx"):
        wb = openpyxl.load_workbook(BytesIO(raw_bytes), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        for row in ws.iter_rows(values_only=True):
            rows.append(["" if cell is None else str(cell) for cell in row])
        wb.close()
    elif lower_name.endswith(".csv"):
        decoded = ""
        for encoding in ("utf-8-sig", "utf-8", "cp1258", "latin-1"):
            try:
                decoded = raw_bytes.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if not decoded:
            raise ValueError(f"Không thể giải mã encoding của file CSV '{filename}'.")
        reader = csv.reader(StringIO(decoded))
        rows = [[cell for cell in row] for row in reader]
    else:
        raise ValueError(
            f"Chỉ hỗ trợ file danh mục .xlsx hoặc .csv, nhận được '{filename}'."
        )

    entries, skipped = _rows_to_catalog_entries(rows, filename)
    summary = DavImportResult(
        imported_count=len(entries),
        skipped_count=skipped,
        source_file=filename,
    )
    return entries, summary
