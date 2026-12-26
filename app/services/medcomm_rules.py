"""Medcomm Excel catalog rules, 46 allowed units, and row validation."""

import re
import unicodedata
import uuid
from app.models import MedcommExportRow


ALLOWED_CATEGORIES: tuple[str, ...] = (
    "Dược phẩm",
    "Vật tư y tế",
    "Sản phẩm khác",
)

DEFAULT_PRODUCT_GROUP: str = "Nhóm sản phẩm mặc định"
ALLOWED_PRODUCT_GROUPS: tuple[str, ...] = (
    "Nhóm sản phẩm mặc định",
    "Kiểm soát đặc biệt",
)

# Exact 46 units from MauNhapDanhMucSanPham.xlsx ('Sheet ghi chú'!G6:G51), normalized to NFC.
ALLOWED_UNITS: tuple[str, ...] = (
    "Bánh",
    "Bình",
    "Bịch",
    "Bộ",
    "Bơm tiêm",
    "Bút tiêm",
    "Cái",
    "Can",
    "Cặp",
    "Cuộn",
    "Chai",
    "Chiếc",
    "Đôi",
    "Gói",
    "Hoàn",
    "Hộp",
    "Hũ",
    "Kit",
    "Kg",
    "Liều",
    "Lọ",
    "Lốc",
    "Miếng",
    "Nang",
    "Ống",
    "Que",
    "Thùng",
    "Túi",
    "Tuýp",
    "Tube",
    "Vỉ",
    "Viên",
    "Vòng",
    "Xy lanh",
    "Dụng cụ",
    "Kim tiêm",
    "mCi",
    "Que cấy",
    "Thanh cấy",
    "Bì",
    "Quả",
    "Lon",
    "Sợi",
    "Gam",
    "Tép",
    "Ml",
)

MEDCOMM_HEADERS: tuple[str, ...] = (
    "Loại hàng(*)",
    "Mã dược quốc gia",
    "Mã sản phẩm",
    "Mã barcode",
    "Tên sản phẩm (*)",
    "Tên viết tắt (nếu có)",
    "Số đăng ký (*)",
    "Tên nhóm sản phẩm",
    "Đơn vị tính nhỏ nhất (*)",
    "Giá đăng ký",
    "Giá bán (*)",
    "Đơn vị chuyển đổi",
    "Số lượng chuyển đổi tương đương",
    "Đơn giá quy đổi",
    "Nước sản xuất (*)",
    "Hãng sản xuất (*)",
    "Liều dùng (*)",
    "Hoạt chất chính (*)",
    "Hàm lượng/ Nồng độ (*)",
    "Đường dùng (*)",
    "Dạng đóng gói (*)",
    "Dạng bào chế",
    "Mô tả",
)


def strip_vietnamese_accents(text: str) -> str:
    """Remove Vietnamese diacritics and normalize đ/Đ for fuzzy matching."""
    nfd = unicodedata.normalize("NFD", text)
    without_marks = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return without_marks.replace("đ", "d").replace("Đ", "D")


def normalize_lookup_key(text: str) -> str:
    """Normalize text for deterministic dictionary and database lookup."""
    clean = unicodedata.normalize("NFC", text).strip().lower()
    clean = re.sub(r"\s+", " ", clean)
    return clean


def normalize_fuzzy_key(text: str) -> str:
    """Normalize text without accents or punctuation for catalog search."""
    no_accent = strip_vietnamese_accents(text).lower()
    alnum = re.sub(r"[^a-z0-9]+", " ", no_accent)
    return re.sub(r"\s+", " ", alnum).strip()


def _build_unit_lookup() -> dict[str, str]:
    lookup: dict[str, str] = {}
    for unit in ALLOWED_UNITS:
        lookup[normalize_lookup_key(unit)] = unit
        lookup[normalize_fuzzy_key(unit)] = unit

    aliases: dict[str, str] = {
        "v": "Viên",
        "vien nen": "Viên",
        "vien nang": "Nang",
        "vien bao phim": "Viên",
        "vien sui": "Viên",
        "cap": "Cặp",
        "g": "Gam",
        "gr": "Gam",
        "gram": "Gam",
        "milliliter": "Ml",
        "ong uong": "Ống",
        "ong tiem": "Ống",
        "tuip": "Tuýp",
        "tip": "Tuýp",
        "sylanh": "Xy lanh",
        "xilanh": "Xy lanh",
        "bom kim tiem": "Bơm tiêm",
        "hop": "Hộp",
        "vi": "Vỉ",
        "lo": "Lọ",
        "chai": "Chai",
        "goi": "Gói",
        "cai": "Cái",
        "chiec": "Chiếc",
        "bich": "Bịch",
        "tep": "Tép",
        "mieng": "Miếng",
        "cuon": "Cuộn",
    }
    for alias, canonical in aliases.items():
        lookup[alias] = canonical
    return lookup


UNIT_LOOKUP: dict[str, str] = _build_unit_lookup()


def canonicalize_unit(raw_unit: str) -> str:
    """Map a unit string to one of the 46 canonical Medcomm units, or empty string if unknown."""
    trimmed = unicodedata.normalize("NFC", raw_unit).strip()
    if not trimmed:
        return ""
    direct = UNIT_LOOKUP.get(normalize_lookup_key(trimmed))
    if direct is not None:
        return direct
    fuzzy = UNIT_LOOKUP.get(normalize_fuzzy_key(trimmed))
    if fuzzy is not None:
        return fuzzy
    return ""


def canonicalize_category(raw_category: str) -> str:
    """Map a category label to one of the 3 allowed Medcomm product categories."""
    key = normalize_fuzzy_key(raw_category)
    if key in ("duoc pham", "thuoc", "drug", "medicine"):
        return "Dược phẩm"
    if key in ("vat tu y te", "vtyt", "medical supply", "medical device", "thiet bi y te"):
        return "Vật tư y tế"
    if key in ("san pham khac", "thuc pham chuc nang", "tpcn", "my pham", "khac", "other"):
        return "Sản phẩm khác"
    return raw_category.strip()


def canonicalize_product_group(raw_group: str) -> str:
    """Normalize product group to Medcomm's two valid options, defaulting to 'Nhóm sản phẩm mặc định'."""
    trimmed = unicodedata.normalize("NFC", raw_group).strip()
    if not trimmed:
        return DEFAULT_PRODUCT_GROUP
    key = normalize_fuzzy_key(trimmed)
    if key in ("nhom san pham mac dinh", "mac dinh", "default"):
        return "Nhóm sản phẩm mặc định"
    if key in ("kiem soat dac biet", "dac biet", "ksdb"):
        return "Kiểm soát đặc biệt"
    return trimmed


def generate_unique_product_code(used_codes: set[str]) -> str:
    """Generate a unique non-empty Medcomm product code (e.g. SP3A9F1C2B) avoiding used_codes."""
    normalized_used = {code.strip().upper() for code in used_codes if code.strip()}
    while True:
        candidate = f"SP{uuid.uuid4().hex[:8].upper()}"
        if candidate not in normalized_used:
            used_codes.add(candidate)
            return candidate


def validate_medcomm_row(row: MedcommExportRow) -> list[str]:
    """Validate a MedcommExportRow against Medcomm import rules in SPEC.md."""
    errors: list[str] = []
    category = row.loai_hang.strip()
    if category not in ALLOWED_CATEGORIES:
        errors.append("Loại hàng(*) phải là Dược phẩm, Vật tư y tế hoặc Sản phẩm khác.")

    if not row.ma_san_pham.strip():
        errors.append("Thiếu Mã sản phẩm.")

    product_group = canonicalize_product_group(row.ten_nhom_san_pham)
    if product_group not in ALLOWED_PRODUCT_GROUPS:
        errors.append(
            "Tên nhóm sản phẩm phải là 'Nhóm sản phẩm mặc định' hoặc 'Kiểm soát đặc biệt'."
        )

    if row.gia_dang_ky is not None and row.gia_dang_ky < 0:
        errors.append("Giá đăng ký không hợp lệ (>= 0).")

    has_dqg = bool(row.ma_duoc_quoc_gia.strip())
    if row.gia_ban is None or row.gia_ban <= 0:
        errors.append("Thiếu hoặc sai Giá bán (*) (> 0).")

    if row.don_vi_tinh_nho_nhat.strip():
        if canonicalize_unit(row.don_vi_tinh_nho_nhat) == "":
            errors.append(
                f"Đơn vị tính nhỏ nhất '{row.don_vi_tinh_nho_nhat}' không thuộc danh mục 46 đơn vị chuẩn."
            )

    if category == "Vật tư y tế" or category == "Sản phẩm khác":
        if not row.ten_san_pham.strip():
            errors.append("Thiếu Tên sản phẩm (*).")
        if not row.don_vi_tinh_nho_nhat.strip():
            errors.append("Thiếu Đơn vị tính nhỏ nhất (*).")
        return errors

    if category == "Dược phẩm" and has_dqg:
        if not row.lieu_dung.strip():
            errors.append("Thiếu Liều dùng (*).")
        if not row.duong_dung.strip():
            errors.append("Thiếu Đường dùng (*).")
        return errors

    if category == "Dược phẩm":
        required_pairs: list[tuple[str, str]] = [
            (row.ten_san_pham, "Tên sản phẩm (*)"),
            (row.so_dang_ky, "Số đăng ký (*)"),
            (row.don_vi_tinh_nho_nhat, "Đơn vị tính nhỏ nhất (*)"),
            (row.nuoc_san_xuat, "Nước sản xuất (*)"),
            (row.hang_san_xuat, "Hãng sản xuất (*)"),
            (row.lieu_dung, "Liều dùng (*)"),
            (row.hoat_chat_chinh, "Hoạt chất chính (*)"),
            (row.ham_luong_nong_do, "Hàm lượng/ Nồng độ (*)"),
            (row.duong_dung, "Đường dùng (*)"),
            (row.dang_dong_goi, "Dạng đóng gói (*)"),
        ]
        for value, label in required_pairs:
            if not value.strip():
                errors.append(f"Thiếu {label}.")

    return errors
