"""3-tier drug catalog enrichment, invoice audit, and review-grid recalculation."""

import sqlite3
from app import db
from app.models import (
    DavCatalogEntry,
    InvoiceItemRecord,
    InvoiceItemUpdateRequest,
    MatchTier,
    MedcommExportRow,
    RegistrationPriceSource,
    RowColor,
    SettingsData,
    VisionExtractedItem,
    VisionInvoiceExtraction,
)
from app.services.dav_matching import pick_best_dav_candidate
from app.services.dav_online import DavPublicConnector
from app.services.invoice_inference import (
    clean_ocr_invoice_product_text,
    extract_strength_from_active_ingredient,
    infer_medcomm_fields_from_invoice_name,
    infer_route_from_dosage_form,
    infer_smallest_unit_from_dosage_form,
    sanitize_short_name,
)
from app.services.medcomm_rules import (
    DEFAULT_PRODUCT_GROUP,
    canonicalize_category,
    canonicalize_product_group,
    canonicalize_unit,
    generate_unique_product_code,
    normalize_fuzzy_key,
    validate_medcomm_row,
)
from app.services.pricing import (
    audit_line_math,
    calculate_cost_per_smallest_unit,
    calculate_suggested_sale_price,
    compute_conversion_prices,
    infer_units_per_invoice_unit,
)


def resolve_registration_price(
    source: RegistrationPriceSource,
    unit_price: float,
    cost_per_unit: float,
    dav_price: float | None,
) -> float:
    """Resolve Medcomm 'Giá đăng ký' according to user-configured pricing source."""
    if source == "invoice_unit_price":
        if unit_price > 0:
            return round(unit_price, 2)
        return dav_price if dav_price is not None and dav_price >= 0 else 0.0
    if source == "cost_per_unit":
        if cost_per_unit > 0:
            return round(cost_per_unit, 2)
        if unit_price > 0:
            return round(unit_price, 2)
        return dav_price if dav_price is not None and dav_price >= 0 else 0.0
    if dav_price is not None and dav_price >= 0:
        return dav_price
    return 0.0


def compute_row_color(
    match_tier: MatchTier,
    math_mismatch: bool,
    validation_errors: list[str],
) -> RowColor:
    """Determine traffic-light review color (green, yellow, red) for an item row."""
    if math_mismatch or validation_errors:
        return "red"
    if match_tier == "tier1_cache":
        return "green"
    return "yellow"


def _build_tier3_medcomm(
    raw_item: VisionExtractedItem,
    settings: SettingsData,
) -> MedcommExportRow:
    category = canonicalize_category(raw_item.loai_hang)
    invoice_unit_canon = canonicalize_unit(raw_item.don_vi_hoa_don) or raw_item.don_vi_hoa_don.strip()
    smallest_unit = canonicalize_unit(raw_item.don_vi_tinh_nho_nhat) or "Viên"

    conversion_unit = raw_item.don_vi_chuyen_doi.strip()
    if (
        not conversion_unit
        and invoice_unit_canon
        and normalize_fuzzy_key(invoice_unit_canon) != normalize_fuzzy_key(smallest_unit)
    ):
        conversion_unit = invoice_unit_canon

    conversion_qty = raw_item.so_luong_chuyen_doi.strip()
    if (
        not conversion_qty
        and conversion_unit
        and raw_item.so_luong_dvt_nho_nhat_trong_1_dvt_hd > 1
        and "-" not in conversion_unit
    ):
        conversion_qty = str(int(round(raw_item.so_luong_dvt_nho_nhat_trong_1_dvt_hd)))

    dosage = raw_item.lieu_dung.strip()
    if category == "Dược phẩm" and not dosage:
        dosage = settings.default_dosage_rule

    cleaned_invoice_name = clean_ocr_invoice_product_text(raw_item.ten_hang_hoa_don)
    inferred = infer_medcomm_fields_from_invoice_name(
        invoice_name=cleaned_invoice_name,
        invoice_unit=invoice_unit_canon,
        default_dosage_rule=settings.default_dosage_rule,
    )
    if category == "Dược phẩm" and inferred.loai_hang == "Vật tư y tế":
        category = "Vật tư y tế"

    raw_std = raw_item.ten_san_pham_chuan.strip()
    raw_inv = raw_item.ten_hang_hoa_don.strip()
    if not raw_std or normalize_fuzzy_key(raw_std) == normalize_fuzzy_key(raw_inv):
        ten_san_pham = inferred.ten_san_pham_chuan or cleaned_invoice_name or raw_inv
    else:
        ten_san_pham = raw_std

    ten_viet_tat = sanitize_short_name(
        raw_item.ten_viet_tat.strip() or inferred.ten_viet_tat,
        ten_san_pham,
    )

    return MedcommExportRow(
        loai_hang=category,
        ma_duoc_quoc_gia="",
        ma_san_pham="",
        ma_barcode="",
        ten_san_pham=ten_san_pham,
        ten_viet_tat=ten_viet_tat,
        so_dang_ky=raw_item.so_dang_ky_goi_y.strip(),
        ten_nhom_san_pham=DEFAULT_PRODUCT_GROUP,
        don_vi_tinh_nho_nhat=smallest_unit,
        gia_dang_ky=0.0,
        gia_ban=None,
        don_vi_chuyen_doi=conversion_unit,
        so_luong_chuyen_doi_tuong_duong=conversion_qty,
        don_gia_quy_doi="",
        nuoc_san_xuat=raw_item.nuoc_san_xuat.strip() or inferred.nuoc_san_xuat or "NULL",
        hang_san_xuat=raw_item.hang_san_xuat.strip() or inferred.hang_san_xuat or "NULL",
        lieu_dung=dosage if category == "Dược phẩm" else raw_item.lieu_dung.strip(),
        hoat_chat_chinh=raw_item.hoat_chat_chinh.strip() or inferred.hoat_chat_chinh,
        ham_luong_nong_do=raw_item.ham_luong.strip() or inferred.ham_luong_nong_do,
        duong_dung=raw_item.duong_dung.strip() or inferred.duong_dung,
        dang_dong_goi=raw_item.dang_dong_goi.strip() or inferred.dang_dong_goi,
        dang_bao_che=raw_item.dang_bao_che.strip() or inferred.dang_bao_che,
        mo_ta="",
    )


def _clean_dav_text(text: str) -> str:
    return " ".join(text.split())


def _apply_dav_fields(base: MedcommExportRow, dav: DavCatalogEntry) -> MedcommExportRow:
    updated = base.model_copy(deep=True)
    if dav.so_dang_ky.strip():
        updated.so_dang_ky = _clean_dav_text(dav.so_dang_ky)
    if dav.ma_duoc_quoc_gia.strip():
        updated.ma_duoc_quoc_gia = _clean_dav_text(dav.ma_duoc_quoc_gia)
    if dav.ten_thuoc.strip():
        updated.ten_san_pham = _clean_dav_text(dav.ten_thuoc)
        updated.ten_viet_tat = sanitize_short_name(updated.ten_viet_tat, updated.ten_san_pham)
    if dav.hoat_chat.strip():
        updated.hoat_chat_chinh = _clean_dav_text(dav.hoat_chat)
    if dav.ham_luong.strip():
        updated.ham_luong_nong_do = _clean_dav_text(dav.ham_luong)
    elif not updated.ham_luong_nong_do.strip() and updated.hoat_chat_chinh.strip():
        extracted_strength = extract_strength_from_active_ingredient(updated.hoat_chat_chinh)
        if extracted_strength:
            updated.ham_luong_nong_do = extracted_strength
    if dav.dang_bao_che.strip():
        updated.dang_bao_che = _clean_dav_text(dav.dang_bao_che)
    if dav.quy_cach_dong_goi.strip():
        updated.dang_dong_goi = _clean_dav_text(dav.quy_cach_dong_goi)
    if dav.hang_san_xuat.strip():
        updated.hang_san_xuat = _clean_dav_text(dav.hang_san_xuat)
    if dav.nuoc_san_xuat.strip():
        updated.nuoc_san_xuat = _clean_dav_text(dav.nuoc_san_xuat)
    if dav.gia_ke_khai is not None:
        updated.gia_dang_ky = dav.gia_ke_khai
    if not updated.duong_dung.strip() and updated.dang_bao_che:
        inferred_route = infer_route_from_dosage_form(updated.dang_bao_che)
        if inferred_route:
            updated.duong_dung = inferred_route
    if dav.don_vi_tinh.strip():
        unit_canon = canonicalize_unit(dav.don_vi_tinh)
        if unit_canon and not updated.don_vi_tinh_nho_nhat.strip():
            updated.don_vi_tinh_nho_nhat = unit_canon
    else:
        inferred_unit = infer_smallest_unit_from_dosage_form(
            updated.dang_bao_che,
            updated.dang_dong_goi,
        )
        if inferred_unit and (
            not updated.don_vi_tinh_nho_nhat.strip()
            or (updated.don_vi_tinh_nho_nhat == "Viên" and inferred_unit != "Viên")
        ):
            updated.don_vi_tinh_nho_nhat = inferred_unit
    return updated


def enrich_extracted_invoice(
    conn: sqlite3.Connection,
    extraction: VisionInvoiceExtraction,
    settings: SettingsData,
) -> tuple[list[InvoiceItemRecord], float, bool]:
    """Enrich AI-extracted invoice items via Tier-1 cache, Tier-2 DAV, and Tier-3 AI."""
    enriched_items: list[InvoiceItemRecord] = []
    computed_total = 0.0
    used_product_codes: set[str] = set()

    for idx, raw_item in enumerate(extraction.items, start=1):
        invoice_name = raw_item.ten_hang_hoa_don.strip()
        invoice_name_norm = normalize_fuzzy_key(invoice_name)
        computed_line_total, math_mismatch = audit_line_math(
            quantity=raw_item.so_luong,
            unit_price=raw_item.don_gia,
            vat_percent=raw_item.vat_percent,
            line_total=raw_item.thanh_tien_sau_vat,
        )
        computed_total += raw_item.thanh_tien_sau_vat

        match_tier: MatchTier = "tier3_ai"
        medcomm = _build_tier3_medcomm(raw_item, settings)
        units_per_inv = raw_item.so_luong_dvt_nho_nhat_trong_1_dvt_hd
        if units_per_inv <= 0:
            units_per_inv = infer_units_per_invoice_unit(
                invoice_unit=raw_item.don_vi_hoa_don,
                smallest_unit=medcomm.don_vi_tinh_nho_nhat,
                dang_dong_goi=medcomm.dang_dong_goi,
                don_vi_chuyen_doi=medcomm.don_vi_chuyen_doi,
                so_luong_chuyen_doi=medcomm.so_luong_chuyen_doi_tuong_duong,
            )

        # Tier 1: Internal approved product cache
        cached = db.find_approved_product(conn, invoice_name_norm)
        if cached is not None:
            match_tier = "tier1_cache"
            medcomm = cached.medcomm.model_copy(deep=True)
            if (
                raw_item.don_vi_hoa_don.strip()
                and normalize_fuzzy_key(raw_item.don_vi_hoa_don)
                == normalize_fuzzy_key(cached.default_invoice_unit)
                and cached.units_per_invoice_unit > 0
            ):
                units_per_inv = cached.units_per_invoice_unit
        else:
            # Tier 2: Official DAV / Medcomm local catalog lookup (drugs only)
            dav_match = None
            if medcomm.loai_hang == "Dược phẩm":
                dav_match = db.find_best_dav_match(
                    conn=conn,
                    so_dang_ky=medcomm.so_dang_ky,
                    product_name=medcomm.ten_san_pham or invoice_name,
                    active_ingredient=medcomm.hoat_chat_chinh,
                    strength=medcomm.ham_luong_nong_do,
                    manufacturer=medcomm.hang_san_xuat,
                )
            if dav_match is not None:
                match_tier = "tier2_dav"
                medcomm = _apply_dav_fields(medcomm, dav_match)
                inferred = infer_units_per_invoice_unit(
                    invoice_unit=raw_item.don_vi_hoa_don,
                    smallest_unit=medcomm.don_vi_tinh_nho_nhat,
                    dang_dong_goi=medcomm.dang_dong_goi,
                    don_vi_chuyen_doi=medcomm.don_vi_chuyen_doi,
                    so_luong_chuyen_doi=medcomm.so_luong_chuyen_doi_tuong_duong,
                )
                if inferred > 1.0:
                    units_per_inv = inferred

        cost_per_unit = 0.0
        if raw_item.so_luong > 0 and units_per_inv > 0:
            cost_per_unit = calculate_cost_per_smallest_unit(
                line_total_after_vat=raw_item.thanh_tien_sau_vat,
                quantity=raw_item.so_luong,
                units_per_invoice_unit=units_per_inv,
            )

        if cost_per_unit > 0:
            medcomm.gia_ban = calculate_suggested_sale_price(
                cost_per_smallest_unit=cost_per_unit,
                profit_percent=settings.default_profit_percent,
                rounding_step=settings.price_rounding_step,
            )
        medcomm.gia_dang_ky = resolve_registration_price(
            source=settings.registration_price_source,
            unit_price=raw_item.don_gia,
            cost_per_unit=cost_per_unit,
            dav_price=medcomm.gia_dang_ky,
        )
        medcomm.ten_nhom_san_pham = canonicalize_product_group(medcomm.ten_nhom_san_pham)
        code_upper = medcomm.ma_san_pham.strip().upper()
        if not code_upper or code_upper in used_product_codes:
            medcomm.ma_san_pham = generate_unique_product_code(used_product_codes)
        else:
            used_product_codes.add(code_upper)
        medcomm.don_gia_quy_doi = compute_conversion_prices(
            base_sale_price=medcomm.gia_ban,
            conversion_quantities=medcomm.so_luong_chuyen_doi_tuong_duong,
        )

        validation_errors = validate_medcomm_row(medcomm)
        row_color = compute_row_color(match_tier, math_mismatch, validation_errors)

        enriched_items.append(
            InvoiceItemRecord(
                id=0,
                invoice_id=0,
                line_no=idx,
                invoice_name=invoice_name,
                lot_number=raw_item.so_lo.strip(),
                expiry_date=raw_item.han_dung.strip(),
                invoice_unit=raw_item.don_vi_hoa_don.strip(),
                quantity=raw_item.so_luong,
                unit_price=raw_item.don_gia,
                pre_tax_amount=raw_item.thanh_tien_truoc_thue,
                vat_percent=raw_item.vat_percent,
                vat_amount=raw_item.tien_thue,
                line_total=raw_item.thanh_tien_sau_vat,
                computed_line_total=computed_line_total,
                math_mismatch=math_mismatch,
                units_per_invoice_unit=units_per_inv,
                cost_per_smallest_unit=cost_per_unit,
                profit_percent=settings.default_profit_percent,
                match_tier=match_tier,
                row_color=row_color,
                validation_errors=validation_errors,
                medcomm=medcomm,
            )
        )

    computed_total = round(computed_total, 2)
    ocr_total = extraction.invoice_total_after_vat
    total_tolerance = max(500.0, ocr_total * 0.01)
    total_mismatch = ocr_total > 0 and abs(computed_total - ocr_total) > total_tolerance
    return enriched_items, computed_total, total_mismatch


def recalculate_item_from_edit(
    existing: InvoiceItemRecord,
    patch: InvoiceItemUpdateRequest,
    rounding_step: int,
    registration_price_source: RegistrationPriceSource,
) -> InvoiceItemRecord:
    """Recompute line audit, cost, suggested sale price, and validation after user edit."""
    computed_line_total, math_mismatch = audit_line_math(
        quantity=patch.quantity,
        unit_price=patch.unit_price,
        vat_percent=patch.vat_percent,
        line_total=patch.line_total,
    )

    cost_per_unit = 0.0
    if patch.quantity > 0 and patch.units_per_invoice_unit > 0:
        cost_per_unit = calculate_cost_per_smallest_unit(
            line_total_after_vat=patch.line_total,
            quantity=patch.quantity,
            units_per_invoice_unit=patch.units_per_invoice_unit,
        )

    medcomm = patch.medcomm.model_copy(deep=True)
    medcomm.loai_hang = canonicalize_category(medcomm.loai_hang)
    medcomm.ten_nhom_san_pham = canonicalize_product_group(medcomm.ten_nhom_san_pham)
    if medcomm.gia_dang_ky is None:
        medcomm.gia_dang_ky = 0.0
    canon_unit = canonicalize_unit(medcomm.don_vi_tinh_nho_nhat)
    if canon_unit:
        medcomm.don_vi_tinh_nho_nhat = canon_unit

    if patch.recalculate_price and cost_per_unit > 0:
        medcomm.gia_ban = calculate_suggested_sale_price(
            cost_per_smallest_unit=cost_per_unit,
            profit_percent=patch.profit_percent,
            rounding_step=rounding_step,
        )
        if registration_price_source in ("invoice_unit_price", "cost_per_unit"):
            medcomm.gia_dang_ky = resolve_registration_price(
                source=registration_price_source,
                unit_price=patch.unit_price,
                cost_per_unit=cost_per_unit,
                dav_price=medcomm.gia_dang_ky,
            )
    medcomm.don_gia_quy_doi = compute_conversion_prices(
        base_sale_price=medcomm.gia_ban,
        conversion_quantities=medcomm.so_luong_chuyen_doi_tuong_duong,
    )

    validation_errors = validate_medcomm_row(medcomm)
    new_tier: MatchTier = "manual" if existing.match_tier == "tier3_ai" else existing.match_tier
    row_color = compute_row_color(new_tier, math_mismatch, validation_errors)
    if not math_mismatch and not validation_errors and new_tier == "manual":
        row_color = "green"

    return InvoiceItemRecord(
        id=existing.id,
        invoice_id=existing.invoice_id,
        line_no=existing.line_no,
        invoice_name=patch.invoice_name.strip(),
        lot_number=patch.lot_number.strip(),
        expiry_date=patch.expiry_date.strip(),
        invoice_unit=patch.invoice_unit.strip(),
        quantity=patch.quantity,
        unit_price=patch.unit_price,
        pre_tax_amount=patch.pre_tax_amount,
        vat_percent=patch.vat_percent,
        vat_amount=patch.vat_amount,
        line_total=patch.line_total,
        computed_line_total=computed_line_total,
        math_mismatch=math_mismatch,
        units_per_invoice_unit=patch.units_per_invoice_unit,
        cost_per_smallest_unit=cost_per_unit,
        profit_percent=patch.profit_percent,
        match_tier=new_tier,
        row_color=row_color,
        validation_errors=validation_errors,
        medcomm=medcomm,
    )


def apply_dav_candidate_to_item(
    existing: InvoiceItemRecord,
    dav: DavCatalogEntry,
) -> InvoiceItemRecord:
    """Apply a user-selected DAV catalog candidate onto an existing invoice item."""
    updated_medcomm = _apply_dav_fields(existing.medcomm, dav)
    updated_medcomm.don_gia_quy_doi = compute_conversion_prices(
        base_sale_price=updated_medcomm.gia_ban,
        conversion_quantities=updated_medcomm.so_luong_chuyen_doi_tuong_duong,
    )
    validation_errors = validate_medcomm_row(updated_medcomm)
    row_color = compute_row_color("tier2_dav", existing.math_mismatch, validation_errors)
    return InvoiceItemRecord(
        id=existing.id,
        invoice_id=existing.invoice_id,
        line_no=existing.line_no,
        invoice_name=existing.invoice_name,
        lot_number=existing.lot_number,
        expiry_date=existing.expiry_date,
        invoice_unit=existing.invoice_unit,
        quantity=existing.quantity,
        unit_price=existing.unit_price,
        pre_tax_amount=existing.pre_tax_amount,
        vat_percent=existing.vat_percent,
        vat_amount=existing.vat_amount,
        line_total=existing.line_total,
        computed_line_total=existing.computed_line_total,
        math_mismatch=existing.math_mismatch,
        units_per_invoice_unit=existing.units_per_invoice_unit,
        cost_per_smallest_unit=existing.cost_per_smallest_unit,
        profit_percent=existing.profit_percent,
        match_tier="tier2_dav",
        row_color=row_color,
        validation_errors=validation_errors,
        medcomm=updated_medcomm,
    )


def _apply_dav_and_reprice(
    existing: InvoiceItemRecord,
    dav: DavCatalogEntry,
    rounding_step: int,
) -> InvoiceItemRecord:
    updated_medcomm = _apply_dav_fields(existing.medcomm, dav)
    units_per_inv = existing.units_per_invoice_unit
    if units_per_inv <= 1.0:
        inferred = infer_units_per_invoice_unit(
            invoice_unit=existing.invoice_unit,
            smallest_unit=updated_medcomm.don_vi_tinh_nho_nhat,
            dang_dong_goi=updated_medcomm.dang_dong_goi,
            don_vi_chuyen_doi=updated_medcomm.don_vi_chuyen_doi,
            so_luong_chuyen_doi=updated_medcomm.so_luong_chuyen_doi_tuong_duong,
        )
        if inferred > 1.0:
            units_per_inv = inferred

    cost_per_unit = existing.cost_per_smallest_unit
    if existing.quantity > 0 and units_per_inv > 0 and units_per_inv != existing.units_per_invoice_unit:
        cost_per_unit = calculate_cost_per_smallest_unit(
            line_total_after_vat=existing.line_total,
            quantity=existing.quantity,
            units_per_invoice_unit=units_per_inv,
        )
        if cost_per_unit > 0:
            updated_medcomm.gia_ban = calculate_suggested_sale_price(
                cost_per_smallest_unit=cost_per_unit,
                profit_percent=existing.profit_percent,
                rounding_step=rounding_step,
            )

    updated_medcomm.don_gia_quy_doi = compute_conversion_prices(
        base_sale_price=updated_medcomm.gia_ban,
        conversion_quantities=updated_medcomm.so_luong_chuyen_doi_tuong_duong,
    )
    validation_errors = validate_medcomm_row(updated_medcomm)
    row_color = compute_row_color("tier2_dav", existing.math_mismatch, validation_errors)
    return InvoiceItemRecord(
        id=existing.id,
        invoice_id=existing.invoice_id,
        line_no=existing.line_no,
        invoice_name=existing.invoice_name,
        lot_number=existing.lot_number,
        expiry_date=existing.expiry_date,
        invoice_unit=existing.invoice_unit,
        quantity=existing.quantity,
        unit_price=existing.unit_price,
        pre_tax_amount=existing.pre_tax_amount,
        vat_percent=existing.vat_percent,
        vat_amount=existing.vat_amount,
        line_total=existing.line_total,
        computed_line_total=existing.computed_line_total,
        math_mismatch=existing.math_mismatch,
        units_per_invoice_unit=units_per_inv,
        cost_per_smallest_unit=cost_per_unit,
        profit_percent=existing.profit_percent,
        match_tier="tier2_dav",
        row_color=row_color,
        validation_errors=validation_errors,
        medcomm=updated_medcomm,
    )


def enrich_invoice_items_with_online_dav(
    conn: sqlite3.Connection,
    items: list[InvoiceItemRecord],
    dav_connector: DavPublicConnector,
    rounding_step: int,
) -> tuple[list[InvoiceItemRecord], int]:
    """Query dichvucong.dav.gov.vn for drug items still missing DAV registration data."""
    updated_items: list[InvoiceItemRecord] = []
    matched_count = 0

    for item in items:
        needs_dav = (
            item.medcomm.loai_hang == "Dược phẩm"
            and not item.medcomm.ma_duoc_quoc_gia.strip()
            and (item.match_tier == "tier3_ai" or not item.medcomm.so_dang_ky.strip())
        )
        if not needs_dav:
            updated_items.append(item)
            continue

        product_query = item.medcomm.ten_san_pham or item.invoice_name
        local_hit = db.find_best_dav_match(
            conn=conn,
            so_dang_ky=item.medcomm.so_dang_ky,
            product_name=product_query,
            active_ingredient=item.medcomm.hoat_chat_chinh,
            strength=item.medcomm.ham_luong_nong_do,
            manufacturer=item.medcomm.hang_san_xuat,
        )
        if local_hit is not None:
            updated_items.append(_apply_dav_and_reprice(item, local_hit, rounding_step))
            matched_count += 1
            continue

        candidates = dav_connector.lookup_candidates_for_item(
            product_name=product_query,
            active_ingredient=item.medcomm.hoat_chat_chinh,
            manufacturer=item.medcomm.hang_san_xuat,
            sdk=item.medcomm.so_dang_ky,
        )
        if candidates:
            db.upsert_dav_catalog_entries(conn, candidates)
            best = pick_best_dav_candidate(
                candidates=candidates,
                so_dang_ky=item.medcomm.so_dang_ky,
                product_name=product_query,
                active_ingredient=item.medcomm.hoat_chat_chinh,
                strength=item.medcomm.ham_luong_nong_do,
                manufacturer=item.medcomm.hang_san_xuat,
                min_score=55,
            )
            if best is not None:
                updated_items.append(_apply_dav_and_reprice(item, best, rounding_step))
                matched_count += 1
                continue

        updated_items.append(item)

    return updated_items, matched_count
