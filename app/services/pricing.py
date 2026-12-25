"""Pure business-logic functions for invoice math audit, cost, and price rounding."""

import re
from app.services.medcomm_rules import normalize_fuzzy_key, strip_vietnamese_accents


def audit_line_math(
    quantity: float,
    unit_price: float,
    vat_percent: float,
    line_total: float,
) -> tuple[float, bool]:
    """Verify Quantity * UnitPrice * (1 + VAT%) ~= LineTotal and return (computed, mismatch)."""
    computed = round(quantity * unit_price * (1.0 + vat_percent / 100.0), 2)
    if quantity <= 0 or line_total <= 0:
        mismatch = not (quantity == 0 and unit_price == 0 and line_total == 0)
        return computed, mismatch
    tolerance = max(100.0, line_total * 0.01)
    mismatch = abs(computed - line_total) > tolerance
    return computed, mismatch


def calculate_cost_per_smallest_unit(
    line_total_after_vat: float,
    quantity: float,
    units_per_invoice_unit: float,
) -> float:
    """Compute cost per smallest unit from post-VAT line total and conversion factor."""
    if quantity <= 0:
        raise ValueError(f"Quantity must be > 0 to compute cost, got {quantity}.")
    if units_per_invoice_unit <= 0:
        raise ValueError(
            f"units_per_invoice_unit must be > 0 to compute cost, got {units_per_invoice_unit}."
        )
    return round(line_total_after_vat / (quantity * units_per_invoice_unit), 2)


def round_sale_price(raw_price: float, rounding_step: int) -> int:
    """Round a positive price to the nearest configured step (minimum 1 step)."""
    if rounding_step <= 0:
        raise ValueError(f"rounding_step must be > 0, got {rounding_step}.")
    if raw_price <= 0:
        return 0
    rounded = int(((raw_price + (rounding_step / 2.0)) // rounding_step) * rounding_step)
    return max(rounding_step, rounded)


def calculate_suggested_sale_price(
    cost_per_smallest_unit: float,
    profit_percent: float,
    rounding_step: int,
) -> float:
    """Apply configured profit markup to cost per smallest unit and round."""
    if cost_per_smallest_unit <= 0:
        return 0.0
    raw = cost_per_smallest_unit * (1.0 + profit_percent / 100.0)
    return float(round_sale_price(raw, rounding_step))


def parse_conversion_multipliers(conversion_quantities: str) -> list[float]:
    """Parse 1-level ('100') or 2-level ('10 - 100') conversion multipliers."""
    if not conversion_quantities.strip():
        return []
    parts = re.split(r"\s*[-/|,]\s*", conversion_quantities.strip())
    multipliers: list[float] = []
    for part in parts:
        cleaned = part.replace(",", "").strip()
        if not cleaned:
            continue
        try:
            val = float(cleaned)
        except ValueError:
            continue
        if val > 0:
            multipliers.append(val)
    return multipliers


def compute_conversion_prices(
    base_sale_price: float | None,
    conversion_quantities: str,
) -> str:
    """Calculate converted unit sale prices matching 1-level or 2-level multipliers."""
    if base_sale_price is None or base_sale_price <= 0:
        return ""
    multipliers = parse_conversion_multipliers(conversion_quantities)
    if not multipliers:
        return ""
    prices = [str(int(round(base_sale_price * factor))) for factor in multipliers]
    return "-".join(prices)


def infer_units_per_invoice_unit(
    invoice_unit: str,
    smallest_unit: str,
    dang_dong_goi: str,
    don_vi_chuyen_doi: str,
    so_luong_chuyen_doi: str,
) -> float:
    """Infer how many smallest units are inside one invoice unit from packaging metadata."""
    inv_key = normalize_fuzzy_key(invoice_unit)
    small_key = normalize_fuzzy_key(smallest_unit)
    if not inv_key or inv_key == small_key:
        return 1.0

    # Check explicit conversion columns first (e.g. "Vỉ - Hộp" with "10 - 100").
    if don_vi_chuyen_doi.strip() and so_luong_chuyen_doi.strip():
        conv_units = [normalize_fuzzy_key(u) for u in re.split(r"\s*[-/|,]\s*", don_vi_chuyen_doi) if u.strip()]
        conv_nums = parse_conversion_multipliers(so_luong_chuyen_doi)
        if len(conv_units) == len(conv_nums):
            for conv_u, conv_n in zip(conv_units, conv_nums):
                if conv_u == inv_key:
                    return conv_n

    # Fallback to parsing packaging strings like "Hộp 10 vỉ x 10 viên" or "H/100".
    pack_key = normalize_fuzzy_key(dang_dong_goi)
    if pack_key:
        if inv_key == "vi":
            vi_match = re.search(r"x\s*(\d+)\s*vien", pack_key)
            if vi_match:
                return float(vi_match.group(1))
        if inv_key in ("hop", "thung", "chai", "lo"):
            mul_match = re.search(r"(\d+)\s*[a-z]*\s*x\s*(\d+)", pack_key)
            if mul_match:
                return float(mul_match.group(1)) * float(mul_match.group(2))
            single_match = re.search(rf"{re.escape(inv_key)}\s*[/]?\s*(\d+)", pack_key)
            if single_match:
                return float(single_match.group(1))
            if small_key:
                small_match = re.search(rf"(\d+)\s*{re.escape(small_key)}", pack_key)
                if small_match:
                    return float(small_match.group(1))

    return 1.0


def infer_conversion_from_shorthand(
    invoice_unit: str,
    product_text: str,
) -> tuple[str, str, str, float]:
    """Default smallest unit to 'Viên' and take conversion unit directly from invoice_unit."""
    inv_clean = invoice_unit.strip()
    inv_key = normalize_fuzzy_key(inv_clean)
    raw_lower = strip_vietnamese_accents(product_text).lower()

    # Fix common OCR confusions in shorthand like "1--1/100" -> "h/100"
    cleaned = re.sub(r"1\s*[-–]+\s*1\s*/\s*(\d+)", r"h/\1", raw_lower)
    v_match = re.search(r"\bv\s*/\s*(\d+)", cleaned)
    h_match = re.search(r"h\s*/\s*(\d+)\s*(vi\b)?", cleaned)

    units_per_inv = 1.0
    conv_qty = ""

    if v_match and h_match:
        v_num = int(v_match.group(1))
        h_raw = int(h_match.group(1))
        has_vi_suffix = h_match.group(2) is not None
        if v_num > 0 and h_raw > 0:
            if has_vi_suffix or h_raw < v_num or (h_raw % v_num != 0):
                h_total = v_num * h_raw
            else:
                h_total = h_raw
            units_per_inv = float(v_num if inv_key == "vi" else h_total)
            conv_qty = str(int(units_per_inv))
    elif v_match:
        v_num = int(v_match.group(1))
        if v_num > 0 and inv_key == "vi":
            units_per_inv = float(v_num)
            conv_qty = str(v_num)
    elif h_match:
        h_num = int(h_match.group(1))
        if h_num > 0 and inv_key in ("hop", ""):
            units_per_inv = float(h_num)
            conv_qty = str(h_num)

    conv_unit = "" if inv_key == "vien" else inv_clean
    return "Viên", conv_unit, conv_qty, units_per_inv
