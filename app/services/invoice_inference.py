"""Deterministic rule-based inference of Medcomm fields from Vietnamese invoice text."""

from dataclasses import dataclass
import re
from app.services.medcomm_rules import normalize_fuzzy_key, strip_vietnamese_accents


@dataclass(frozen=True)
class InferredInvoiceMetadata:
    """Medcomm fields deterministically inferred from an invoice product line."""

    loai_hang: str
    ten_viet_tat: str
    hoat_chat_chinh: str
    ham_luong_nong_do: str
    hang_san_xuat: str
    nuoc_san_xuat: str
    duong_dung: str
    dang_dong_goi: str
    dang_bao_che: str
    lieu_dung: str


# Common medical supplies / non-drug keywords found on Vietnamese pharmacy invoices.
MEDICAL_SUPPLY_KEYWORDS: tuple[str, ...] = (
    "gang tay",
    "khau trang",
    "gac ",
    "gac small",
    "bong y te",
    "bang keo",
    "bang ca nhan",
    "bom tiem",
    "kim tiem",
    "xy lanh",
    "day truyen",
    "que thu",
    "nhiet ke",
    "mieng dan ha sot",
    "tam bong",
)

# Common Vietnamese & international pharma manufacturer codes in parentheses.
MANUFACTURER_MAP: dict[str, tuple[str, str]] = {
    "mekophar": ("Công ty CP Hóa - Dược phẩm Mekophar", "Việt Nam"),
    "domesco": ("Công ty CP XNK Y tế Domesco", "Việt Nam"),
    "dhg": ("Công ty CP Dược Hậu Giang", "Việt Nam"),
    "traphaco": ("Công ty CP Traphaco", "Việt Nam"),
    "imexpharm": ("Công ty CP Dược phẩm Imexpharm", "Việt Nam"),
    "pymepharco": ("Công ty CP Pymepharco", "Việt Nam"),
    "opv": ("Công ty CP Dược phẩm OPV", "Việt Nam"),
    "stella": ("Công ty TNHH Liên doanh Stellapharm", "Việt Nam"),
    "stada": ("Công ty TNHH Liên doanh Stellapharm", "Việt Nam"),
    "hdvn": ("Công ty CP Dược VTYT Hải Dương", "Việt Nam"),
    "h tay": ("Công ty CP Dược phẩm Hà Tây", "Việt Nam"),
    "htay": ("Công ty CP Dược phẩm Hà Tây", "Việt Nam"),
    "dht": ("Công ty CP Dược phẩm Hà Tây", "Việt Nam"),
    "xn150": ("Công ty CP Dược phẩm 150 (Cophavina)", "Việt Nam"),
    "xniso": ("Công ty CP Dược phẩm 150 (Cophavina)", "Việt Nam"),
    "3 2": ("Công ty CP Dược phẩm 3/2 (F.T.Pharma)", "Việt Nam"),
    "0 2": ("Công ty CP Dược phẩm 3/2 (F.T.Pharma)", "Việt Nam"),
    "ftpharma": ("Công ty CP Dược phẩm 3/2 (F.T.Pharma)", "Việt Nam"),
    "v phuc": ("Công ty CP Dược phẩm Vĩnh Phúc (Vinphaco)", "Việt Nam"),
    "vthuc": ("Công ty CP Dược phẩm Vĩnh Phúc (Vinphaco)", "Việt Nam"),
    "vinphaco": ("Công ty CP Dược phẩm Vĩnh Phúc (Vinphaco)", "Việt Nam"),
    "b nguyen": ("Công ty CP Dược phẩm Bảo Nguyên", "Việt Nam"),
    "bnguyen": ("Công ty CP Dược phẩm Bảo Nguyên", "Việt Nam"),
    "usar": ("Công ty CP Dược phẩm Usarichpharm", "Việt Nam"),
    "boston": ("Công ty CP Dược phẩm Boston Việt Nam", "Việt Nam"),
    "pharmedic": ("Công ty CP Dược phẩm Pharmedic", "Việt Nam"),
    "opc": ("Công ty CP Dược phẩm OPC", "Việt Nam"),
    "vidipha": ("Công ty CP Dược phẩm TW Vidipha", "Việt Nam"),
    "pharbaco": ("Công ty CP Dược phẩm TW1 Pharbaco", "Việt Nam"),
    "tw1": ("Công ty CP Dược phẩm TW1 Pharbaco", "Việt Nam"),
    "tw2": ("Công ty CP Dược phẩm TW2", "Việt Nam"),
    "tw3": ("Công ty CP Dược phẩm TW3", "Việt Nam"),
    "d pha": ("Công ty CP Dược Danapha", "Việt Nam"),
    "dtha": ("Công ty CP Dược Danapha", "Việt Nam"),
    "otha": ("Công ty CP Dược Danapha", "Việt Nam"),
    "danapha": ("Công ty CP Dược Danapha", "Việt Nam"),
    "hasan": ("Công ty TNHH Liên doanh Hasan - Dermapharm", "Việt Nam"),
    "detapham": ("Công ty TNHH Dược phẩm Detapham", "Việt Nam"),
    "vglover": ("Công ty CP Khải Hoàn (VGlove)", "Việt Nam"),
    "vglove": ("Công ty CP Khải Hoàn (VGlove)", "Việt Nam"),
    "vinahankook": ("Công ty CP Thiết bị Y tế Vinahankook", "Việt Nam"),
    "sanofi": ("Sanofi", "Pháp"),
    "gsk": ("GlaxoSmithKline", "Anh"),
    "servier": ("Servier", "Pháp"),
    "bayer": ("Bayer", "Đức"),
    "novartis": ("Novartis", "Thụy Sĩ"),
    "roche": ("Roche", "Thụy Sĩ"),
}

# Tuple of (keywords, active_ingredient, default_route, default_dosage_form, default_strength_unit).
DRUG_PATTERNS: tuple[tuple[tuple[str, ...], str, str, str, str], ...] = (
    (("augmentin", "augbactam", "amox clav"), "Amoxicillin + Acid clavulanic", "Uống", "Viên nén bao phim", "mg"),
    (("amox", "amoxicillin"), "Amoxicillin", "Uống", "Viên nang cứng", "mg"),
    (("doxy", "ix xy", "doxycyclin"), "Doxycyclin", "Uống", "Viên nang cứng", "mg"),
    (("methylpred", "domenol"), "Methylprednisolon", "Uống", "Viên nén", "mg"),
    (("prednisolon", "predn"), "Prednisolon", "Uống", "Viên nén", "mg"),
    (("dexa", "dexamethason"), "Dexamethason", "Uống", "Viên nén", "mg"),
    (("lope", "loperamid"), "Loperamid", "Uống", "Viên nén", "mg"),
    (("calcitriol", "cawitrjol", "cawjtrjol"), "Calcitriol", "Uống", "Viên nang mềm", "mcg"),
    (("tobcol", "tobradex", "tobra"), "Tobramycin + Dexamethason", "Nhỏ mắt", "Dung dịch nhỏ mắt", "ml"),
    (("kentax", "ketoconazol"), "Ketoconazol", "Bôi ngoài da", "Kem bôi da", "%"),
    (("con 90", "con 70", "ethanol"), "Ethanol", "Dùng ngoài", "Dung dịch dùng ngoài", "%"),
    (("para", "paracetamol", "hapacol", "efferalgan", "panadol"), "Paracetamol", "Uống", "Viên nén", "mg"),
    (("cefa", "cefalexin"), "Cefalexin", "Uống", "Viên nang cứng", "mg"),
    (("cefixim",), "Cefixim", "Uống", "Viên nén bao phim", "mg"),
    (("cefuroxim",), "Cefuroxim", "Uống", "Viên nén bao phim", "mg"),
    (("azithro", "azithromycin"), "Azithromycin", "Uống", "Viên nén bao phim", "mg"),
    (("cipro", "ciprofloxacin"), "Ciprofloxacin", "Uống", "Viên nén bao phim", "mg"),
    (("levo", "levofloxacin"), "Levofloxacin", "Uống", "Viên nén bao phim", "mg"),
    (("ome", "omeprazol"), "Omeprazol", "Uống", "Viên nang kháng dịch dạ dày", "mg"),
    (("panto", "pantoprazol"), "Pantoprazol", "Uống", "Viên nén bao tan trong ruột", "mg"),
    (("eso", "esomeprazol"), "Esomeprazol", "Uống", "Viên nén kháng dịch dạ dày", "mg"),
    (("loratadin",), "Loratadin", "Uống", "Viên nén", "mg"),
    (("cetirizin",), "Cetirizin", "Uống", "Viên nén bao phim", "mg"),
    (("fexofenadin",), "Fexofenadin", "Uống", "Viên nén bao phim", "mg"),
    (("alpha chym", "alphachymotrypsin"), "Alphachymotrypsin", "Uống", "Viên nén", "mg"),
    (("berberin",), "Berberin", "Uống", "Viên nén", "mg"),
    (("smecta", "diosmectit"), "Diosmectit", "Uống", "Bột pha hỗn dịch uống", "g"),
    (("oresol",), "Glucose + Natri clorid + Kali clorid", "Uống", "Bột pha dung dịch uống", "g"),
    (("vitamin c", "vit c"), "Acid ascorbic", "Uống", "Viên nén", "mg"),
    (("3b",), "Vitamin B1 + B6 + B12", "Uống", "Viên nén bao phim", ""),
)


def _infer_manufacturer(invoice_name: str) -> tuple[str, str]:
    paren_matches = re.findall(r"\(([^()]+)\)", invoice_name)
    for raw_tag in reversed(paren_matches):
        tag_norm = normalize_fuzzy_key(raw_tag)
        if tag_norm in MANUFACTURER_MAP:
            return MANUFACTURER_MAP[tag_norm]
        for key, pair in MANUFACTURER_MAP.items():
            if key in tag_norm:
                return pair
    # Handle OCR missing open paren like 'SIZE S VGLOVER)' or '0/2)'
    close_match = re.search(r"([A-Za-z0-9./ ]{2,20})\)\s*$", invoice_name)
    if close_match:
        tail_norm = normalize_fuzzy_key(close_match.group(1))
        for key, pair in MANUFACTURER_MAP.items():
            if key in tail_norm:
                return pair
        cleaned_tail = close_match.group(1).strip()
        if cleaned_tail and not re.fullmatch(r"\d+/\d+", cleaned_tail):
            return cleaned_tail, "Việt Nam"
    if paren_matches:
        last_tag = paren_matches[-1].strip()
        if not re.match(r"size\s+[sml]", normalize_fuzzy_key(last_tag)):
            return last_tag, "Việt Nam"
    return "", ""


def _infer_strength(invoice_name: str, default_unit: str) -> str:
    raw_lower = strip_vietnamese_accents(invoice_name).lower()
    # Strip packaging shorthand (C/500ML, V/10, H/50) so pack counts are not mistaken for strength.
    no_pack = re.sub(r"1\s*[-–]+\s*1\s*/\s*\d+", " ", raw_lower)
    no_pack = re.sub(r"(?:v|h|c)\s*/\s*\d+\s*(?:ml|g|l|vi)?", " ", no_pack)

    if "con 90" in no_pack:
        return "90%"
    if "con 70" in no_pack:
        return "70%"

    explicit = re.search(
        r"\b(\d+(?:[.,]\d+)?\s*(?:mg|mcg|ug|iu|ui|ml|g|%)(?:\s*/\s*\d*\s*(?:ml|g|mg))?)\b",
        no_pack,
    )
    if explicit:
        return re.sub(r"\s+", "", explicit.group(1))
    # Fix OCR 'SMG' -> '5mg'
    if re.search(r"\bsmg\b", no_pack):
        return "5mg"
    if default_unit:
        num_match = re.search(
            r"\b(5|10|20|25|40|50|100|150|200|250|300|400|500|625|875|1000)\b",
            no_pack,
        )
        if num_match:
            return f"{num_match.group(1)}{default_unit}"
    return ""


def _infer_packaging_text(invoice_name: str, invoice_unit: str) -> str:
    raw_lower = strip_vietnamese_accents(invoice_name).lower()
    cleaned = re.sub(r"1\s*[-–]+\s*1\s*/\s*(\d+)", r"h/\1", raw_lower)
    v_match = re.search(r"\bv\s*/\s*(\d+)", cleaned)
    h_match = re.search(r"h\s*/\s*(\d+)\s*(vi\b)?", cleaned)
    c_match = re.search(r"\bc\s*/\s*(\d+\s*(?:ml|g|l))\b", cleaned)

    if c_match:
        compact = re.sub(r"\s+", "", c_match.group(1))
        return f"Chai {compact}"
    if v_match and h_match:
        v_num = int(v_match.group(1))
        h_raw = int(h_match.group(1))
        has_vi = h_match.group(2) is not None
        if v_num > 0 and h_raw > 0:
            if has_vi or h_raw < v_num or (h_raw % v_num != 0):
                return f"Hộp {h_raw} vỉ x {v_num} viên"
            blisters = h_raw // v_num
            return f"Hộp {blisters} vỉ x {v_num} viên"
    if h_match:
        return f"Hộp {h_match.group(1)} viên"
    if v_match:
        return f"Vỉ {v_match.group(1)} viên"

    unit_clean = invoice_unit.strip()
    if unit_clean:
        return f"{unit_clean} 1 {unit_clean.lower()}"
    return ""


def infer_medcomm_fields_from_invoice_name(
    invoice_name: str,
    invoice_unit: str,
    default_dosage_rule: str,
) -> InferredInvoiceMetadata:
    """Infer Medcomm fields deterministically from invoice product description and unit."""
    name_norm = normalize_fuzzy_key(invoice_name)
    raw_lower = strip_vietnamese_accents(invoice_name).lower()
    unit_norm = normalize_fuzzy_key(invoice_unit)

    is_supply = any(kw in name_norm for kw in MEDICAL_SUPPLY_KEYWORDS)
    loai_hang = "Vật tư y tế" if is_supply else "Dược phẩm"

    hang_sx, nuoc_sx = _infer_manufacturer(invoice_name)
    if not hang_sx.strip():
        hang_sx = "NULL"
    if not nuoc_sx.strip():
        nuoc_sx = "NULL"
    dang_dong_goi = _infer_packaging_text(invoice_name, invoice_unit)

    if is_supply:
        if "gang tay" in name_norm:
            h_match = re.search(r"\bh\s*/\s*(\d+)", raw_lower)
            if h_match:
                dang_dong_goi = f"Hộp {h_match.group(1)} cái"
        return InferredInvoiceMetadata(
            loai_hang=loai_hang,
            ten_viet_tat=invoice_name.strip(),
            hoat_chat_chinh="",
            ham_luong_nong_do="",
            hang_san_xuat=hang_sx,
            nuoc_san_xuat=nuoc_sx,
            duong_dung="",
            dang_dong_goi=dang_dong_goi,
            dang_bao_che="",
            lieu_dung="",
        )

    hoat_chat = ""
    duong_dung = ""
    dang_bao_che = ""
    strength_unit = "mg"

    for keywords, active, route, form, s_unit in DRUG_PATTERNS:
        if any(kw in name_norm for kw in keywords):
            hoat_chat = active
            duong_dung = route
            dang_bao_che = form
            strength_unit = s_unit
            break

    # Fallback route/dosage form from invoice unit and packaging words
    if not duong_dung:
        if unit_norm == "tuyp" or "kem" in name_norm or "boi" in name_norm:
            duong_dung = "Bôi ngoài da"
            dang_bao_che = dang_bao_che or "Kem bôi da"
        elif "nho mat" in name_norm or "c 5ml" in name_norm:
            duong_dung = "Nhỏ mắt"
            dang_bao_che = dang_bao_che or "Dung dịch nhỏ mắt"
        elif "xit" in name_norm:
            duong_dung = "Dùng ngoài"
            dang_bao_che = dang_bao_che or "Dung dịch dùng ngoài"
        elif unit_norm in ("hop", "vi", "vien", "goi") or "nen" in name_norm or "v/" in raw_lower:
            duong_dung = "Uống"
            dang_bao_che = dang_bao_che or "Viên nén"
        elif unit_norm == "chai":
            duong_dung = "Dùng ngoài" if "con " in name_norm else "Uống"
            dang_bao_che = dang_bao_che or "Dung dịch"

    ham_luong = _infer_strength(invoice_name, strength_unit)

    return InferredInvoiceMetadata(
        loai_hang=loai_hang,
        ten_viet_tat=invoice_name.strip(),
        hoat_chat_chinh=hoat_chat,
        ham_luong_nong_do=ham_luong,
        hang_san_xuat=hang_sx,
        nuoc_san_xuat=nuoc_sx,
        duong_dung=duong_dung,
        dang_dong_goi=dang_dong_goi,
        dang_bao_che=dang_bao_che,
        lieu_dung=default_dosage_rule,
    )


def infer_route_from_dosage_form(dang_bao_che: str) -> str:
    """Infer Medcomm administration route from DAV dosage form text."""
    norm = normalize_fuzzy_key(dang_bao_che)
    if not norm:
        return ""
    if "nho mat" in norm:
        return "Nhỏ mắt"
    if "nho mui" in norm or "xit mui" in norm:
        return "Xịt mũi"
    if "nho tai" in norm:
        return "Nhỏ tai"
    if any(k in norm for k in ("kem", "thuoc mo", "gel", "boi", "dung ngoai", "xoa")):
        return "Bôi ngoài da"
    if any(k in norm for k in ("tiem", "truyen")):
        return "Tiêm"
    if "dat" in norm:
        return "Đặt"
    if any(k in norm for k in ("vien", "nang", "siro", "uong", "bot pha", "com", "hon dich")):
        return "Uống"
    return ""


def infer_smallest_unit_from_dosage_form(dang_bao_che: str, dang_dong_goi: str) -> str:
    """Infer canonical smallest Medcomm unit from DAV dosage form and packaging."""
    form_norm = normalize_fuzzy_key(dang_bao_che)
    pack_norm = normalize_fuzzy_key(dang_dong_goi)
    if not form_norm and not pack_norm:
        return ""
    if any(k in form_norm for k in ("vien", "nang")):
        return "Viên"
    if any(k in form_norm for k in ("bot pha", "com pha", "bot uong")):
        return "Gói"
    if any(k in form_norm for k in ("kem", "thuoc mo", "gel")):
        return "Tuýp"
    if "tiem" in form_norm and "ong" in pack_norm:
        return "Ống"
    if any(k in form_norm for k in ("nho mat", "dung dich", "siro")):
        if "chai" in pack_norm:
            return "Chai"
        if "lo" in pack_norm:
            return "Lọ"
        if "ong" in pack_norm:
            return "Ống"
        return "Lọ"
    return ""


def extract_strength_from_active_ingredient(hoat_chat: str) -> str:
    """Extract concentration or dosage strength tokens from a DAV active-ingredient string."""
    cleaned = re.sub(
        r"mỗi\s+\d+(?:[.,]\d+)?\s*(?:ml|g|l|viên|gói|ống|lọ)\s+(?:dung\s+dịch\s+)?chứa\s*[:\-]?",
        " ",
        hoat_chat,
        flags=re.IGNORECASE,
    )
    matches = re.findall(
        r"\d+(?:[.,]\d+)?\s*(?:mg|mcg|µg|ug|iu|ui|ml|g|%)(?:\s*/\s*\d*\s*(?:ml|g|l))?",
        cleaned,
        flags=re.IGNORECASE,
    )
    unique: list[str] = []
    for match in matches:
        compact = re.sub(r"\s+", "", match)
        if compact not in unique:
            unique.append(compact)
    return " + ".join(unique)
