"""Deterministic rule-based inference of Medcomm fields from Vietnamese invoice text."""

from dataclasses import dataclass
import re
from app.services.medcomm_rules import normalize_fuzzy_key, strip_vietnamese_accents


@dataclass(frozen=True)
class InferredInvoiceMetadata:
    """Medcomm fields deterministically inferred from an invoice product line."""

    loai_hang: str
    ten_san_pham_chuan: str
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
    "gac y te",
    "gac vo trung",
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
    "ngoc lien": ("Ngọc Liên", "Việt Nam"),
    "vglover": ("Công ty CP Khải Hoàn (VGlove)", "Việt Nam"),
    "vglove": ("Công ty CP Khải Hoàn (VGlove)", "Việt Nam"),
    "vinahankook": ("Công ty CP Thiết bị Y tế Vinahankook", "Việt Nam"),
    "merck": ("Merck", "Đức"),
    "sanofi": ("Sanofi", "Pháp"),
    "gsk": ("GlaxoSmithKline", "Anh"),
    "servier": ("Servier", "Pháp"),
    "bayer": ("Bayer", "Đức"),
    "novartis": ("Novartis", "Thụy Sĩ"),
    "roche": ("Roche", "Thụy Sĩ"),
}

# Tuple of (keywords, active_ingredient, default_route, default_dosage_form, default_strength_unit, is_abbreviated_generic).
DRUG_PATTERNS: tuple[tuple[tuple[str, ...], str, str, str, str, bool], ...] = (
    (("augmentin", "augbactam", "amox clav"), "Amoxicillin + Acid clavulanic", "Uống", "Viên nén bao phim", "mg", False),
    (("amox", "amoxicillin"), "Amoxicillin", "Uống", "Viên nang cứng", "mg", True),
    (("doxy", "ix xy", "doxycyclin"), "Doxycyclin", "Uống", "Viên nang cứng", "mg", True),
    (("methylpred", "domenol"), "Methylprednisolon", "Uống", "Viên nén", "mg", True),
    (("prednisolon", "predn"), "Prednisolon", "Uống", "Viên nén", "mg", False),
    (("dexa", "dexamethason"), "Dexamethason", "Uống", "Viên nén", "mg", True),
    (("lope", "loperamid"), "Loperamid", "Uống", "Viên nén", "mg", True),
    (("calcitriol", "cawitrjol", "cawjtrjol"), "Calcitriol", "Uống", "Viên nang mềm", "mcg", False),
    (("tobcol", "tobradex", "tobra"), "Tobramycin + Dexamethason", "Nhỏ mắt", "Dung dịch nhỏ mắt", "ml", False),
    (("kentax", "ketoconazol"), "Ketoconazol", "Bôi ngoài da", "Kem bôi da", "%", False),
    (("milian",), "Xanh methylen + Tím tinh thể", "Dùng ngoài", "Dung dịch dùng ngoài", "%", False),
    (("con 90", "con 70", "ethanol"), "Ethanol", "Dùng ngoài", "Dung dịch dùng ngoài", "%", False),
    (("concor",), "Bisoprolol", "Uống", "Viên nén bao phim", "mg", False),
    (("lansoprazol", "lanso"), "Lansoprazol", "Uống", "Viên nang kháng dịch dạ dày", "mg", False),
    (("glucophage",), "Metformin", "Uống", "Viên nén bao phim", "mg", False),
    (("losartan",), "Losartan", "Uống", "Viên nén bao phim", "mg", False),
    (("amlodipin", "amlo"), "Amlodipin", "Uống", "Viên nén", "mg", True),
    (("atorvastatin",), "Atorvastatin", "Uống", "Viên nén bao phim", "mg", False),
    (("rosuvastatin",), "Rosuvastatin", "Uống", "Viên nén bao phim", "mg", False),
    (("para", "paracetamol", "hapacol", "efferalgan", "panadol"), "Paracetamol", "Uống", "Viên nén", "mg", True),
    (("cefa", "cefalexin"), "Cefalexin", "Uống", "Viên nang cứng", "mg", True),
    (("cefixim",), "Cefixim", "Uống", "Viên nén bao phim", "mg", False),
    (("cefuroxim",), "Cefuroxim", "Uống", "Viên nén bao phim", "mg", False),
    (("azithro", "azithromycin"), "Azithromycin", "Uống", "Viên nén bao phim", "mg", True),
    (("cipro", "ciprofloxacin"), "Ciprofloxacin", "Uống", "Viên nén bao phim", "mg", True),
    (("levo", "levofloxacin"), "Levofloxacin", "Uống", "Viên nén bao phim", "mg", True),
    (("ome", "omeprazol"), "Omeprazol", "Uống", "Viên nang kháng dịch dạ dày", "mg", True),
    (("panto", "pantoprazol"), "Pantoprazol", "Uống", "Viên nén bao tan trong ruột", "mg", True),
    (("eso", "esomeprazol"), "Esomeprazol", "Uống", "Viên nén kháng dịch dạ dày", "mg", True),
    (("loratadin",), "Loratadin", "Uống", "Viên nén", "mg", False),
    (("cetirizin",), "Cetirizin", "Uống", "Viên nén bao phim", "mg", False),
    (("fexofenadin",), "Fexofenadin", "Uống", "Viên nén bao phim", "mg", False),
    (("alpha chym", "alphachymotrypsin"), "Alphachymotrypsin", "Uống", "Viên nén", "mg", False),
    (("berberin",), "Berberin", "Uống", "Viên nén", "mg", False),
    (("smecta", "diosmectit"), "Diosmectit", "Uống", "Bột pha hỗn dịch uống", "g", False),
    (("oresol",), "Glucose + Natri clorid + Kali clorid", "Uống", "Bột pha dung dịch uống", "g", False),
    (("vitamin c", "vit c"), "Acid ascorbic", "Uống", "Viên nén", "mg", False),
    (("3b",), "Vitamin B1 + B6 + B12", "Uống", "Viên nén bao phim", "", False),
)

_OCR_ABBR_SHORT_LABELS: dict[str, str] = {
    "amox": "Amox",
    "doxy": "Doxy",
    "dexa": "Dexa",
    "lope": "Lope",
    "para": "Para",
    "cefa": "Cefa",
    "azithro": "Azithro",
    "cipro": "Cipro",
    "levo": "Levo",
    "ome": "Ome",
    "panto": "Panto",
    "eso": "Eso",
    "amlo": "Amlo",
    "methylpred": "Methylpred",
    "predn": "Predn",
}

_SUPPLY_DISPLAY_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    (r"\bgang\s+tay\s+roi\b", "Găng tay rời"),
    (r"\bgang\s+tay\b", "Găng tay"),
    (r"\bkhau\s+trang\b", "Khẩu trang"),
    (r"\bgac\s+small\b", "Gạc y tế Small"),
    (r"\bgac\s+y\s+te\b", "Gạc y tế"),
    (r"\bgac\b", "Gạc y tế"),
    (r"\bbom\s+tiem\b", "Bơm tiêm"),
    (r"\bkim\s+tiem\b", "Kim tiêm"),
    (r"\bbong\s+y\s+te\b", "Bông y tế"),
    (r"\bbang\s+keo\b", "Băng keo"),
    (r"\bbang\s+ca\s+nhan\b", "Băng cá nhân"),
)


def clean_ocr_invoice_product_text(raw_name: str) -> str:
    """Repair common Windows OCR character confusions in Vietnamese pharmacy invoice lines."""
    text = " ".join(raw_name.split())
    if not text:
        return ""

    # Repair known garbled brand/manufacturer tokens first.
    text = re.sub(r"\bMILIAN(?:INGQC|[\s(]*GQCL[IÍÉ]*[ÉE]N?|[\s(]*NGQC\s*LIEN)\)?", "MILIAN (NGỌC LIÊN)", text, flags=re.IGNORECASE)
    text = re.sub(r"\bIX\)\s*XY\b", "DOXY", text, flags=re.IGNORECASE)
    text = re.sub(r"\bCAW[IJ]TRJOL\b", "CALCITRIOL", text, flags=re.IGNORECASE)
    text = re.sub(r"\b([A-Za-z]+)\s*\.\s*(500|250|100|200|400|soo)\b", r"\1 \2", text, flags=re.IGNORECASE)
    text = re.sub(r"\bSOO\b", "500", text)
    text = re.sub(r"\bsmg\b", "5MG", text, flags=re.IGNORECASE)

    # Repair packaging shorthand OCR noise (vno, 1--1/100, 11/30, WICO, W30, V/J0, v!15, VII).
    text = re.sub(r"\b1\s*[-–]+\s*1\s*/\s*(\d+)\b", r"H/\1", text)
    text = re.sub(r"\b11\s*/\s*(\d+)\b", r"H/\1", text)
    text = re.sub(r"\bv\s*no\b", "V/10", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(?:wico|wi\s+co|h\s*/\s*1\s*co|h\s*/\s*i00)\b", "H/100", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(?:w|wi)\s*/?\s*(\d+)\b", r"H/\1", text, flags=re.IGNORECASE)
    text = re.sub(r"\bv\s*[!|/lji]\s*(\d+)\b", r"V/\1", text, flags=re.IGNORECASE)
    text = re.sub(r"\bV/J0\b", "V/10", text, flags=re.IGNORECASE)
    text = re.sub(r"\bVII\b(?=\s*(?:\(|H/))", "V/10", text)
    text = re.sub(r"\bC\s*/\s*5Ml\b", "C/5ML", text, flags=re.IGNORECASE)

    # Repair manufacturer tags missing an opening parenthesis or containing OCR letter swaps.
    text = re.sub(r"\(\s*VTHUC\s*\)", "(V.PHUC)", text, flags=re.IGNORECASE)
    text = re.sub(r"\(\s*(?:DTHA|OTHA)\s*\)", "(D.PHA)", text, flags=re.IGNORECASE)
    text = re.sub(r"\(\s*XNISO\s*\)", "(XN150)", text, flags=re.IGNORECASE)
    text = re.sub(r"\(\s*VGLOVER\s*\)", "(VGLOVE)", text, flags=re.IGNORECASE)
    text = re.sub(r"(?<!\()\b0\s*/\s*2\s*\)\s*$", "(3/2)", text)
    text = re.sub(r"(?<!\()\b3\s*/\s*2\s*\)\s*$", "(3/2)", text)
    text = re.sub(r"([A-Za-zÀ-ỹ0-9])\(", r"\1 (", text)

    return " ".join(text.split())


def _strip_packaging_and_maker_tags(invoice_name: str) -> tuple[str, list[str]]:
    """Remove packaging shorthand and parenthetical maker tags, keeping size qualifiers."""
    cleaned = clean_ocr_invoice_product_text(invoice_name)
    size_tags: list[str] = []

    def _keep_size_or_drop(match: re.Match[str]) -> str:
        inner = " ".join(match.group(1).split())
        size_match = re.search(r"\b(SIZE\s+[SMLXL]+)\b", inner, flags=re.IGNORECASE)
        if size_match:
            size_tags.append(size_match.group(1).title())
        return " "

    no_parens = re.sub(r"\(([^()]*)\)", _keep_size_or_drop, cleaned)
    # Remove unmatched trailing close paren fragments such as '0/2)' or 'VGLOVE)'
    no_parens = re.sub(r"\b[A-Za-z0-9./]{1,12}\)\s*$", " ", no_parens)
    # Remove packaging shorthand (V/10, H/100, H/50 VI, C/500ML, 1--1/100)
    no_pack = re.sub(r"\b(?:v|h|c)\s*/\s*\d+(?:\s*(?:ml|g|l|vi))?\b", " ", no_parens, flags=re.IGNORECASE)
    no_pack = re.sub(r"\b\d+\s*(?:ml|g|l)\b(?=\s*$)", lambda m: m.group(0), no_pack, flags=re.IGNORECASE)
    no_pack = re.sub(r"\bvi\b\s*$", " ", no_pack, flags=re.IGNORECASE)
    # Remove standalone trailing dosage-form noise words like 'tan' when preceded by another word
    no_pack = re.sub(r"(?<=\S)\s+\btan\b\s*$", " ", no_pack, flags=re.IGNORECASE)
    core = " ".join(no_pack.split()).strip(" -.,/")
    return core, size_tags


def sanitize_short_name(raw_short: str, full_product_name: str) -> str:
    """Keep only a clean, meaningful short/abbreviated name distinct from full_product_name."""
    core, _ = _strip_packaging_and_maker_tags(raw_short)
    if not core:
        return ""
    # Strip trailing 'nen'/'vien' noise in short names
    core = re.sub(r"(?<=\S)\s+\b(?:nen|vien)\b\s*$", "", core, flags=re.IGNORECASE).strip()
    core_norm = normalize_fuzzy_key(core)
    if not core_norm or re.fullmatch(r"[\d\s]+", core_norm):
        return ""
    # Reject obvious OCR noise tokens that have no real drug word
    if re.fullmatch(r"[wh]\d+", core_norm):
        return ""
    full_norm = normalize_fuzzy_key(full_product_name)
    if core_norm == full_norm:
        return ""
    # If core is just the full name with a minor unit suffix omitted (e.g. 'Prednisolon 5mg' vs 'Prednisolon 5mg')
    if core_norm.replace(" ", "") == full_norm.replace(" ", ""):
        return ""
    return core


def _smart_title_case(text: str) -> str:
    words = text.split()
    out: list[str] = []
    for word in words:
        if re.fullmatch(r"\d+(?:[.,]\d+)?(?:mg|mcg|ug|iu|ui|ml|g|%)", word, flags=re.IGNORECASE):
            out.append(word.lower())
        elif re.fullmatch(r"[A-Z]{2,4}", word) and word.lower() in ("nm",):
            out.append(word.upper())
        else:
            out.append(word.capitalize())
    return " ".join(out)


def _infer_manufacturer(invoice_name: str) -> tuple[str, str]:
    cleaned = clean_ocr_invoice_product_text(invoice_name)
    paren_matches = re.findall(r"\(([^()]+)\)", cleaned)
    for raw_tag in reversed(paren_matches):
        tag_norm = normalize_fuzzy_key(raw_tag)
        if tag_norm in MANUFACTURER_MAP:
            return MANUFACTURER_MAP[tag_norm]
        for key, pair in MANUFACTURER_MAP.items():
            if key in tag_norm:
                return pair
    # Handle OCR missing open paren like 'SIZE S VGLOVE)' or '0/2)'
    close_match = re.search(r"([A-Za-z0-9./ ]{2,20})\)\s*$", cleaned)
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
    raw_lower = strip_vietnamese_accents(clean_ocr_invoice_product_text(invoice_name)).lower()
    # Strip packaging shorthand (C/500ML, V/10, H/50) so pack counts are not mistaken for strength.
    no_pack = re.sub(r"1\s*[-–]+\s*1\s*/\s*\d+", " ", raw_lower)
    no_pack = re.sub(r"\b(?:v|h|c)\s*/\s*\d+\s*(?:ml|g|l|vi)?\b", " ", no_pack)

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
    if default_unit:
        num_match = re.search(
            r"\b(5|10|20|25|40|50|100|150|200|250|300|400|500|625|875|1000)\b",
            no_pack,
        )
        if num_match:
            return f"{num_match.group(1)}{default_unit}"
    return ""


def _infer_packaging_text(invoice_name: str, invoice_unit: str) -> str:
    raw_lower = strip_vietnamese_accents(clean_ocr_invoice_product_text(invoice_name)).lower()
    cleaned = re.sub(r"1\s*[-–]+\s*1\s*/\s*(\d+)", r"h/\1", raw_lower)
    v_match = re.search(r"\bv\s*/\s*(\d+)", cleaned)
    h_match = re.search(r"\bh\s*/\s*(\d+)\s*(vi\b)?", cleaned)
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


def _build_supply_display_name(cleaned_name: str) -> str:
    core, size_tags = _strip_packaging_and_maker_tags(cleaned_name)
    if not core:
        return cleaned_name
    if core == strip_vietnamese_accents(core):
        display = core.lower()
        for pattern, replacement in _SUPPLY_DISPLAY_REPLACEMENTS:
            display = re.sub(pattern, replacement, display, flags=re.IGNORECASE)
        words = display.split()
        normalized_words = [
            w.capitalize() if w.islower() and w not in ("y", "tế", "rời", "tay", "khẩu", "trang", "tiêm", "keo", "cá", "nhân") else w
            for w in words
        ]
        if normalized_words:
            normalized_words[0] = normalized_words[0][0].upper() + normalized_words[0][1:]
        display = " ".join(normalized_words)
    else:
        display = core
    if size_tags:
        display = f"{display} ({', '.join(size_tags)})"
    return display


def _build_drug_names(
    cleaned_name: str,
    matched_kw: str,
    active_ingredient: str,
    strength: str,
    is_abbreviated_generic: bool,
) -> tuple[str, str]:
    core, size_tags = _strip_packaging_and_maker_tags(cleaned_name)
    if not core:
        return cleaned_name, ""

    core_norm = normalize_fuzzy_key(core)
    if "con 90" in core_norm:
        deg_name = "Cồn 90° xịt" if "xit" in core_norm else "Cồn 90°"
        return deg_name, ""
    if "con 70" in core_norm:
        deg_name = "Cồn 70° xịt" if "xit" in core_norm else "Cồn 70°"
        return deg_name, ""

    if is_abbreviated_generic and matched_kw in _OCR_ABBR_SHORT_LABELS:
        short_label = _OCR_ABBR_SHORT_LABELS[matched_kw]
        num_match = re.search(r"\b(\d+(?:[.,]\d+)?)\b", core)
        short_strength = num_match.group(1) if num_match else ""
        short_name = f"{short_label} {short_strength}".strip()
        full_name = f"{active_ingredient} {strength}".strip() if active_ingredient else _smart_title_case(core)
        return full_name, sanitize_short_name(short_name, full_name)

    if re.match(r"^nm\s+", core_norm):
        brand_raw = re.sub(r"^nm\s+", "", core, flags=re.IGNORECASE).strip()
        brand_title = _smart_title_case(brand_raw)
        full_name = f"Thuốc nhỏ mắt {brand_title}".strip()
        short_name = f"NM {brand_title}".strip()
        return full_name, sanitize_short_name(short_name, full_name)

    if core != strip_vietnamese_accents(core):
        display = core
    else:
        display = _smart_title_case(core)
    if size_tags:
        display = f"{display} ({', '.join(size_tags)})"
    return display, ""


def infer_medcomm_fields_from_invoice_name(
    invoice_name: str,
    invoice_unit: str,
    default_dosage_rule: str,
) -> InferredInvoiceMetadata:
    """Infer Medcomm fields deterministically from invoice product description and unit."""
    cleaned_name = clean_ocr_invoice_product_text(invoice_name)
    core_only, _ = _strip_packaging_and_maker_tags(cleaned_name)
    core_norm = normalize_fuzzy_key(core_only)
    full_norm = normalize_fuzzy_key(cleaned_name)
    raw_lower = strip_vietnamese_accents(cleaned_name).lower()
    unit_norm = normalize_fuzzy_key(invoice_unit)

    is_supply = any(kw in full_norm for kw in MEDICAL_SUPPLY_KEYWORDS)
    loai_hang = "Vật tư y tế" if is_supply else "Dược phẩm"

    hang_sx, nuoc_sx = _infer_manufacturer(cleaned_name)
    if not hang_sx.strip():
        hang_sx = "NULL"
    if not nuoc_sx.strip():
        nuoc_sx = "NULL"
    dang_dong_goi = _infer_packaging_text(cleaned_name, invoice_unit)

    if is_supply:
        if "gang tay" in full_norm:
            h_match = re.search(r"\bh\s*/\s*(\d+)", raw_lower)
            if h_match:
                dang_dong_goi = f"Hộp {h_match.group(1)} cái"
        display_supply = _build_supply_display_name(cleaned_name)
        return InferredInvoiceMetadata(
            loai_hang=loai_hang,
            ten_san_pham_chuan=display_supply,
            ten_viet_tat="",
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
    matched_kw = ""
    is_abbr_generic = False

    search_norm = core_norm or full_norm
    for keywords, active, route, form, s_unit, is_abbr in DRUG_PATTERNS:
        hit_kw = next(
            (kw for kw in keywords if re.search(rf"\b{re.escape(kw)}\b", search_norm)),
            "",
        )
        if hit_kw:
            hoat_chat = active
            duong_dung = route
            dang_bao_che = form
            strength_unit = s_unit
            matched_kw = hit_kw
            is_abbr_generic = is_abbr
            break

    # Fallback route/dosage form from invoice unit and packaging words
    if not duong_dung:
        if unit_norm == "tuyp" or "kem" in full_norm or "boi" in full_norm:
            duong_dung = "Bôi ngoài da"
            dang_bao_che = dang_bao_che or "Kem bôi da"
        elif "nho mat" in full_norm or "c 5ml" in full_norm or re.match(r"^nm\b", search_norm):
            duong_dung = "Nhỏ mắt"
            dang_bao_che = dang_bao_che or "Dung dịch nhỏ mắt"
        elif "xit" in full_norm:
            duong_dung = "Dùng ngoài"
            dang_bao_che = dang_bao_che or "Dung dịch dùng ngoài"
        elif unit_norm in ("hop", "vi", "vien", "goi") or "nen" in full_norm or "v/" in raw_lower:
            duong_dung = "Uống"
            dang_bao_che = dang_bao_che or "Viên nén"
        elif unit_norm == "chai":
            duong_dung = "Dùng ngoài" if "con " in full_norm else "Uống"
            dang_bao_che = dang_bao_che or "Dung dịch"

    ham_luong = _infer_strength(cleaned_name, strength_unit)
    ten_san_pham_chuan, ten_viet_tat = _build_drug_names(
        cleaned_name=cleaned_name,
        matched_kw=matched_kw,
        active_ingredient=hoat_chat,
        strength=ham_luong,
        is_abbreviated_generic=is_abbr_generic,
    )

    return InferredInvoiceMetadata(
        loai_hang=loai_hang,
        ten_san_pham_chuan=ten_san_pham_chuan,
        ten_viet_tat=ten_viet_tat,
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
