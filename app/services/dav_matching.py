"""Deterministic matching and scoring helpers for DAV drug catalog candidates."""

import re
from app.models import DavCatalogEntry
from app.services.medcomm_rules import normalize_fuzzy_key


NOISE_TOKENS: frozenset[str] = frozenset(
    {
        "vno",
        "wico",
        "w30",
        "vi",
        "vien",
        "hop",
        "goi",
        "chai",
        "lo",
        "tuyp",
        "ong",
        "bich",
        "cai",
        "nen",
        "nang",
        "cung",
        "mem",
        "bao",
        "phim",
        "tan",
        "xit",
        "nm",
        "roi",
        "nho",
        "mat",
        "mui",
        "tai",
        "boi",
        "uong",
        "small",
        "medium",
        "large",
        "size",
        "thuoc",
        "dung",
        "dich",
        "duoc",
        "pham",
        "merck",
        "dhg",
        "mekophar",
        "domesco",
        "hdvn",
        "htay",
        "usar",
        "vphuc",
        "vthuc",
        "bnguyen",
        "dpha",
        "dtha",
        "otha",
        "vglover",
        "vglove",
        "xn150",
        "xniso",
        "ngoc",
        "lien",
        "v",
        "h",
        "c",
        "mg",
        "mcg",
        "ug",
        "ml",
        "g",
        "iu",
        "ui",
    }
)

GENERIC_CORP_TOKENS: frozenset[str] = frozenset(
    {
        "cong",
        "ty",
        "cp",
        "co",
        "phan",
        "tnhh",
        "mtv",
        "lien",
        "doanh",
        "duoc",
        "pham",
        "y",
        "te",
        "chi",
        "nhanh",
        "nha",
        "may",
        "viet",
        "nam",
        "xnk",
        "xuat",
        "nhap",
        "khau",
        "thuong",
        "mai",
        "hoa",
        "vat",
        "tu",
        "tw",
        "tw1",
        "tw2",
        "tw3",
        "trung",
        "uong",
        "ltd",
        "gmbh",
        "pvt",
        "inc",
    }
)


def canonicalize_pharma_stem(text: str) -> str:
    """Normalize Vietnamese/English pharmaceutical spelling variants (e.g. -one/-on, ll/l)."""
    norm = normalize_fuzzy_key(text)
    words: list[str] = []
    for word in norm.split():
        stemmed = word.replace("ll", "l")
        if len(stemmed) > 5 and stemmed.endswith("e"):
            stemmed = stemmed[:-1]
        words.append(stemmed)
    return " ".join(words)


def extract_meaningful_tokens(text: str) -> list[str]:
    """Return non-noise normalized drug name tokens suitable for catalog matching."""
    norm = normalize_fuzzy_key(text)
    tokens: list[str] = []
    for tok in norm.split():
        if len(tok) < 2:
            continue
        if tok.isdigit():
            continue
        if re.fullmatch(r"\d+(?:mg|mcg|ug|iu|ui|ml|g)", tok):
            continue
        if tok in NOISE_TOKENS:
            continue
        if tok not in tokens:
            tokens.append(tok)
    return tokens


def _token_matches_text(tok: str, text_norm: str) -> tuple[bool, bool]:
    """Return (is_exact_word_match, is_word_prefix_match) without mid-word substring collisions."""
    if not tok or not text_norm:
        return False, False
    exact = re.search(rf"(?:^|\s){re.escape(tok)}(?:\s|$)", text_norm) is not None
    if exact:
        return True, True
    if len(tok) >= 4:
        prefix = re.search(rf"(?:^|\s){re.escape(tok)}", text_norm) is not None
        return False, prefix
    return False, False


def extract_strength_tokens(text: str) -> list[str]:
    """Extract normalized dosage strength strings such as '500mg', '0.25mcg', '90%'."""
    raw = text.lower().replace(",", ".")
    raw = raw.replace("µg", "mcg").replace("ug", "mcg").replace("ui", "iu")
    matches = re.findall(r"\b(\d+(?:\.\d+)?)\s*(mg|mcg|iu|ml|g|%)\b", raw)
    result: list[str] = []
    for num_str, unit in matches:
        try:
            num_val = float(num_str)
            clean_num = str(int(num_val)) if num_val.is_integer() else f"{num_val:g}"
        except ValueError:
            clean_num = num_str
        token = f"{clean_num}{unit}"
        if token not in result:
            result.append(token)
    return result


def extract_manufacturer_keywords(hang_san_xuat: str) -> list[str]:
    """Extract distinctive manufacturer keywords from a company name string."""
    norm = normalize_fuzzy_key(hang_san_xuat)
    if not norm or norm == "null":
        return []

    known_aliases: tuple[tuple[str, list[str]], ...] = (
        ("mekophar", ["mekophar"]),
        ("domesco", ["domesco"]),
        ("hau giang", ["hau giang", "dhg"]),
        ("dhg", ["hau giang", "dhg"]),
        ("traphaco", ["traphaco"]),
        ("imexpharm", ["imexpharm"]),
        ("pymepharco", ["pymepharco"]),
        ("stellapharm", ["stellapharm", "stella", "stada"]),
        ("stada", ["stellapharm", "stada"]),
        ("hai duong", ["hai duong", "hdvn"]),
        ("ha tay", ["ha tay"]),
        ("cophavina", ["150", "cophavina"]),
        ("150", ["150", "cophavina"]),
        ("ftpharma", ["3 2", "ftpharma"]),
        ("3 2", ["3 2", "ftpharma"]),
        ("vinphaco", ["vinh phuc", "vinphaco"]),
        ("vinh phuc", ["vinh phuc", "vinphaco"]),
        ("bao nguyen", ["bao nguyen"]),
        ("usarichpharm", ["usarichpharm"]),
        ("boston", ["boston"]),
        ("pharmedic", ["pharmedic"]),
        ("opc", ["opc"]),
        ("vidipha", ["vidipha"]),
        ("pharbaco", ["pharbaco"]),
        ("danapha", ["danapha"]),
        ("opv", ["opv"]),
        ("sanofi", ["sanofi"]),
        ("servier", ["servier"]),
        ("bayer", ["bayer"]),
        ("novartis", ["novartis"]),
        ("roche", ["roche"]),
    )
    for trigger, keywords in known_aliases:
        if trigger in norm:
            return keywords

    tokens = [tok for tok in norm.split() if tok not in GENERIC_CORP_TOKENS and len(tok) >= 2]
    if not tokens:
        return []
    return [" ".join(tokens[-2:])] if len(tokens) >= 2 else [tokens[0]]


def is_raw_material_entry(entry: DavCatalogEntry) -> bool:
    """Return True when a DAV catalog entry is a bulk API/raw material rather than a retail drug."""
    name_norm = normalize_fuzzy_key(entry.ten_thuoc)
    if any(marker in name_norm for marker in ("compacted", "powder", "dang ket hat", "dang bot nguyen lieu")):
        return True
    if not entry.quy_cach_dong_goi.strip() and not entry.dang_bao_che.strip() and not entry.ham_luong.strip():
        return True
    return False


def score_dav_candidate(
    entry: DavCatalogEntry,
    so_dang_ky: str,
    product_name: str,
    active_ingredient: str,
    strength: str,
    manufacturer: str,
) -> int:
    """Compute a deterministic relevance score for matching an invoice line to a DAV entry."""
    score = 0
    clean_sdk = so_dang_ky.strip().upper()
    sdk_matched = False
    if clean_sdk:
        if entry.so_dang_ky.strip().upper() == clean_sdk or entry.so_dang_ky_cu.strip().upper() == clean_sdk:
            score += 500
            sdk_matched = True

    entry_mfg_norm = normalize_fuzzy_key(entry.hang_san_xuat)
    mfg_keywords = extract_manufacturer_keywords(manufacturer)
    if mfg_keywords and entry_mfg_norm:
        if any(kw in entry_mfg_norm for kw in mfg_keywords):
            score += 80

    entry_active_stem = canonicalize_pharma_stem(entry.hoat_chat)
    entry_name_stem = canonicalize_pharma_stem(entry.ten_thuoc)
    item_active_stem = canonicalize_pharma_stem(active_ingredient)

    matched_active = 0
    if item_active_stem:
        active_tokens = [tok for tok in item_active_stem.split() if len(tok) >= 3]
        if active_tokens:
            for tok in active_tokens:
                _, active_hit = _token_matches_text(tok, entry_active_stem)
                _, name_hit = _token_matches_text(tok, entry_name_stem)
                if active_hit or name_hit:
                    matched_active += 1
            if not sdk_matched and matched_active == 0:
                return -200
            if matched_active == len(active_tokens):
                score += 45
            elif matched_active > 0:
                score += 15 * matched_active

        item_is_combo = "+" in active_ingredient or "/" in active_ingredient
        entry_is_combo = "+" in entry.hoat_chat or ";" in entry.hoat_chat or "clavulanic" in entry_active_stem
        if not item_is_combo and entry_is_combo:
            score -= 45

    item_strengths = extract_strength_tokens(f"{strength} {product_name}")
    entry_strengths = extract_strength_tokens(f"{entry.ham_luong} {entry.ten_thuoc}")
    if item_strengths and entry_strengths:
        if any(st in entry_strengths for st in item_strengths):
            score += 60
        else:
            score -= 60

    item_tokens = extract_meaningful_tokens(product_name)
    matched_name_tokens = 0
    if item_tokens:
        item_name_norm = normalize_fuzzy_key(product_name)
        if entry.ten_thuoc_norm == item_name_norm:
            score += 100
        for tok in item_tokens:
            tok_stem = canonicalize_pharma_stem(tok)
            exact_hit, prefix_hit = _token_matches_text(tok, entry.ten_thuoc_norm)
            _, stem_hit = _token_matches_text(tok_stem, entry_name_stem) if tok_stem else (False, False)
            if exact_hit:
                score += 40
                matched_name_tokens += 1
            elif prefix_hit or stem_hit:
                score += 25
                matched_name_tokens += 1

    if not sdk_matched and matched_active == 0 and matched_name_tokens == 0:
        return -100

    if is_raw_material_entry(entry):
        score -= 80
    elif entry.quy_cach_dong_goi.strip():
        score += 20

    return score


def pick_best_dav_candidate(
    candidates: list[DavCatalogEntry],
    so_dang_ky: str,
    product_name: str,
    active_ingredient: str,
    strength: str,
    manufacturer: str,
    min_score: int,
) -> DavCatalogEntry | None:
    """Select the highest-scoring DAV candidate above min_score, or None."""
    scored: list[tuple[int, int, DavCatalogEntry]] = []
    for entry in candidates:
        if not entry.so_dang_ky.strip() and not entry.ma_duoc_quoc_gia.strip():
            continue
        val = score_dav_candidate(
            entry=entry,
            so_dang_ky=so_dang_ky,
            product_name=product_name,
            active_ingredient=active_ingredient,
            strength=strength,
            manufacturer=manufacturer,
        )
        if val >= min_score:
            pack_bonus = 1 if entry.quy_cach_dong_goi.strip() else 0
            scored.append((val, pack_bonus, entry))

    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1], -len(item[2].ten_thuoc)), reverse=True)
    return scored[0][2]
