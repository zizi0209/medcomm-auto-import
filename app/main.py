"""FastAPI application entrypoint and REST API routes for MedcommAutoImport."""

from io import BytesIO
import logging
from pathlib import Path
import sqlite3
import uuid
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from app import db
from app.config import AppPaths, ensure_runtime_directories, resolve_app_paths
from app.models import (
    ApiKeyCreateRequest,
    ApiKeyPublic,
    ApiKeyToggleRequest,
    BatchExportRequest,
    BatchProfitApplyRequest,
    BatchUploadResponse,
    CatalogStatsResponse,
    DavCatalogEntry,
    DavEnrichResponse,
    DavImportResult,
    DavSyncRequest,
    DavSyncResult,
    InvoiceItemRecord,
    InvoiceItemUpdateRequest,
    InvoiceRecord,
    InvoiceSummaryRecord,
    SettingsData,
)
from app.services.dav_importer import parse_dav_catalog_file
from app.services.dav_online import (
    DAV_SOURCE_LABEL,
    DavLookupError,
    DavPublicConnector,
    export_dav_entries_to_xlsx,
)
from app.services.enrichment import (
    apply_dav_candidate_to_item,
    compute_row_color,
    enrich_extracted_invoice,
    enrich_invoice_items_with_online_dav,
    recalculate_item_from_edit,
)
from app.services.excel_exporter import export_invoices_to_medcomm_excel
from app.services.image_processing import (
    encode_image_for_vision,
    rotate_stored_image,
    save_and_normalize_uploaded_image,
)
from app.services.local_ocr import auto_orient_and_ocr, extract_invoice_with_local_ocr
from app.services.medcomm_rules import (
    ALLOWED_CATEGORIES,
    ALLOWED_PRODUCT_GROUPS,
    ALLOWED_UNITS,
    MEDCOMM_HEADERS,
    normalize_fuzzy_key,
    validate_medcomm_row,
)
from app.services.pricing import calculate_suggested_sale_price, compute_conversion_prices
from app.services.vision_ai import (
    extract_invoice_with_rotation,
    select_candidate_keys,
    verify_single_api_key,
)


def _process_stored_image(
    conn: sqlite3.Connection,
    paths: AppPaths,
    batch_id: str,
    stored_filename: str,
    image_rotation: int,
    dav_connector: DavPublicConnector,
) -> InvoiceRecord:
    settings = db.get_settings(conn)
    image_path = paths.uploads_dir / stored_filename
    active_keys = select_candidate_keys(db.list_api_keys(conn), db.utc_now_iso())

    if active_keys:
        _, _, rotated_deg = auto_orient_and_ocr(image_path)
        image_b64, mime_type = encode_image_for_vision(image_path, max_dimension=2200)
        vision_result = extract_invoice_with_rotation(conn, image_b64, mime_type, settings)
        extraction = vision_result.extraction
        provider_used = vision_result.provider_used
        api_key_label = vision_result.api_key_label
        raw_json = vision_result.raw_json
        final_rotation = (image_rotation + rotated_deg) % 360
    else:
        extraction, raw_json, rotated_deg = extract_invoice_with_local_ocr(image_path)
        provider_used = "local_ocr"
        api_key_label = "Windows OCR (Offline)"
        final_rotation = (image_rotation + rotated_deg) % 360

    enriched_items, computed_total, total_mismatch = enrich_extracted_invoice(
        conn,
        extraction,
        settings,
    )
    enriched_items, _ = enrich_invoice_items_with_online_dav(
        conn=conn,
        items=enriched_items,
        dav_connector=dav_connector,
        rounding_step=settings.price_rounding_step,
    )
    return db.insert_invoice_with_items(
        conn=conn,
        batch_id=batch_id,
        supplier_name=extraction.supplier_name.strip(),
        invoice_number=extraction.invoice_number.strip(),
        invoice_date=extraction.invoice_date.strip(),
        image_filename=stored_filename,
        image_rotation=final_rotation,
        ocr_subtotal=0.0,
        ocr_vat_amount=0.0,
        ocr_total_amount=extraction.invoice_total_after_vat,
        computed_total_amount=computed_total,
        total_mismatch=total_mismatch,
        provider_used=provider_used,
        api_key_label=api_key_label,
        raw_ocr_json=raw_json,
        items=enriched_items,
    )


def _configure_file_logger(data_dir: Path) -> logging.Logger:
    logger = logging.getLogger("medcomm.api")
    logger.setLevel(logging.INFO)
    log_path = (data_dir / "server.log").resolve()
    has_target_handler = any(
        isinstance(h, logging.FileHandler) and Path(h.baseFilename).resolve() == log_path
        for h in logger.handlers
    )
    if not has_target_handler:
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    return logger


def create_app(base_dir: Path) -> FastAPI:
    """Construct and configure the FastAPI application rooted at base_dir."""
    paths = resolve_app_paths(base_dir)
    ensure_runtime_directories(paths)
    logger = _configure_file_logger(paths.data_dir)
    conn = db.open_db_connection(paths.db_path)
    db.init_database(conn)

    dav_connector = DavPublicConnector(timeout_seconds=15.0, max_attempts=3)

    application = FastAPI(title="MedcommAutoImport", version="1.0.0")
    application.state.paths = paths
    application.state.db_conn = conn
    application.state.dav_connector = dav_connector

    if paths.static_dir.exists():
        application.mount("/static", StaticFiles(directory=str(paths.static_dir)), name="static")

    @application.get("/")
    def serve_index() -> FileResponse:
        index_path = paths.static_dir / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="UI index.html not found.")
        return FileResponse(str(index_path))

    @application.get("/api/health")
    def health_check() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/api/meta")
    def get_metadata() -> dict[str, object]:
        approved_cnt, dav_cnt, inv_cnt, item_cnt = db.get_catalog_stats(conn)
        return {
            "categories": list(ALLOWED_CATEGORIES),
            "product_groups": list(ALLOWED_PRODUCT_GROUPS),
            "units": list(ALLOWED_UNITS),
            "headers": list(MEDCOMM_HEADERS),
            "stats": CatalogStatsResponse(
                approved_products_count=approved_cnt,
                dav_catalog_count=dav_cnt,
                invoices_count=inv_cnt,
                invoice_items_count=item_cnt,
            ).model_dump(),
        }

    @application.get("/api/settings", response_model=SettingsData)
    def read_settings() -> SettingsData:
        return db.get_settings(conn)

    @application.put("/api/settings", response_model=SettingsData)
    def update_settings(payload: SettingsData) -> SettingsData:
        return db.save_settings(conn, payload)

    @application.get("/api/keys", response_model=list[ApiKeyPublic])
    def list_keys() -> list[ApiKeyPublic]:
        return [db.to_public_api_key(k) for k in db.list_api_keys(conn)]

    @application.post("/api/keys", response_model=ApiKeyPublic)
    def create_key(payload: ApiKeyCreateRequest) -> ApiKeyPublic:
        created = db.add_api_key(conn, payload.provider, payload.label, payload.api_key)
        return db.to_public_api_key(created)

    @application.post("/api/keys/{key_id}/toggle", response_model=ApiKeyPublic)
    def toggle_key(key_id: int, payload: ApiKeyToggleRequest) -> ApiKeyPublic:
        try:
            updated = db.update_api_key_active(conn, key_id, payload.is_active)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return db.to_public_api_key(updated)

    @application.post("/api/keys/{key_id}/reset", response_model=ApiKeyPublic)
    def reset_key(key_id: int) -> ApiKeyPublic:
        try:
            updated = db.reset_api_key_status(conn, key_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return db.to_public_api_key(updated)

    @application.post("/api/keys/{key_id}/test")
    def test_key(key_id: int) -> dict[str, str]:
        keys = [k for k in db.list_api_keys(conn) if k.id == key_id]
        if not keys:
            raise HTTPException(status_code=404, detail=f"API key id={key_id} not found.")
        settings = db.get_settings(conn)
        try:
            message = verify_single_api_key(conn, keys[0], settings)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"message": message}

    @application.delete("/api/keys/{key_id}")
    def remove_key(key_id: int) -> dict[str, str]:
        try:
            db.delete_api_key(conn, key_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"status": "deleted"}

    @application.post("/api/catalog/dav/import", response_model=DavImportResult)
    async def import_dav_catalog(file: UploadFile = File(...)) -> DavImportResult:
        raw_bytes = await file.read()
        filename = file.filename or "catalog.xlsx"
        try:
            entries, summary = parse_dav_catalog_file(raw_bytes, filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        db.replace_dav_catalog_for_source(conn, entries, filename)
        return summary

    @application.get("/api/catalog/dav/search", response_model=list[DavCatalogEntry])
    def search_dav(
        q: str = Query(default=""),
        sdk: str = Query(default=""),
        online: bool = Query(default=False),
    ) -> list[DavCatalogEntry]:
        local_hits = db.search_dav_catalog(
            conn=conn,
            so_dang_ky=sdk,
            name_norm=normalize_fuzzy_key(q),
            limit=20,
        )
        should_fetch_online = (online and len(local_hits) < 5) or (not online and not local_hits)
        if should_fetch_online and (q.strip() or sdk.strip()):
            try:
                online_entries = dav_connector.search_entries(query=q, sdk=sdk, limit=20)
            except DavLookupError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            if online_entries:
                db.upsert_dav_catalog_entries(conn, online_entries)
                return db.search_dav_catalog(
                    conn=conn,
                    so_dang_ky=sdk,
                    name_norm=normalize_fuzzy_key(q),
                    limit=20,
                )
        return local_hits

    @application.post("/api/catalog/dav/sync", response_model=DavSyncResult)
    def sync_dav_catalog(payload: DavSyncRequest) -> DavSyncResult:
        try:
            queries_run, entries = dav_connector.sync_catalog_by_queries(
                queries=payload.queries,
                max_pages_per_query=payload.max_pages_per_query,
            )
        except DavLookupError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        is_full_default_sync = not [q for q in payload.queries if q.strip()]
        if is_full_default_sync:
            upserted = db.replace_dav_catalog_for_source(conn, entries, DAV_SOURCE_LABEL)
        else:
            upserted = db.upsert_dav_catalog_entries(conn, entries)
        _, dav_cnt, _, _ = db.get_catalog_stats(conn)
        return DavSyncResult(
            fetched_count=len(entries),
            upserted_count=upserted,
            total_catalog_count=dav_cnt,
            queries_run=queries_run,
        )

    @application.delete("/api/catalog/dav")
    def clear_dav_catalog_route() -> dict[str, object]:
        deleted_count = db.clear_dav_catalog(conn)
        return {"status": "deleted", "deleted_count": deleted_count}

    @application.get("/api/catalog/dav/export")
    def export_dav_catalog_xlsx() -> StreamingResponse:
        entries = db.list_dav_catalog_entries(conn, limit=100000)
        if not entries:
            raise HTTPException(
                status_code=400,
                detail="Danh mục thuốc trong máy đang trống, hãy đồng bộ từ Bộ Y tế hoặc nạp file trước.",
            )
        xlsx_bytes = export_dav_entries_to_xlsx(entries)
        return StreamingResponse(
            BytesIO(xlsx_bytes),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="DanhMucThuoc_DAV.xlsx"'},
        )

    @application.post("/api/invoices/scan", response_model=BatchUploadResponse)
    async def scan_invoices(files: list[UploadFile] = File(...)) -> BatchUploadResponse:
        if not files:
            raise HTTPException(status_code=400, detail="Vui lòng chọn ít nhất 1 ảnh hóa đơn.")
        batch_id = uuid.uuid4().hex[:12]
        invoices: list[InvoiceRecord] = []

        for upload in files:
            raw_bytes = await upload.read()
            filename = upload.filename or "invoice.jpg"
            try:
                stored_name = save_and_normalize_uploaded_image(
                    raw_bytes=raw_bytes,
                    original_filename=filename,
                    uploads_dir=paths.uploads_dir,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            try:
                record = _process_stored_image(
                    conn=conn,
                    paths=paths,
                    batch_id=batch_id,
                    stored_filename=stored_name,
                    image_rotation=0,
                    dav_connector=dav_connector,
                )
            except (RuntimeError, DavLookupError) as exc:
                logger.exception("Scan upstream/OCR failure on '%s'", filename)
                saved_path = paths.uploads_dir / stored_name
                if saved_path.exists():
                    saved_path.unlink()
                raise HTTPException(
                    status_code=502,
                    detail=f"Không đọc được ảnh '{filename}': {exc}",
                ) from exc
            except Exception as exc:
                logger.exception("Unexpected error scanning '%s'", filename)
                saved_path = paths.uploads_dir / stored_name
                if saved_path.exists():
                    saved_path.unlink()
                raise HTTPException(
                    status_code=500,
                    detail=f"Lỗi xử lý ảnh '{filename}' ({type(exc).__name__}): {exc}",
                ) from exc
            invoices.append(record)

        return BatchUploadResponse(batch_id=batch_id, invoices=invoices)

    @application.get("/api/invoices", response_model=list[InvoiceSummaryRecord])
    def list_invoices(limit: int = Query(default=100, ge=1, le=500)) -> list[InvoiceSummaryRecord]:
        return db.list_invoice_summaries(conn, limit)

    @application.delete("/api/invoices")
    def clear_all_invoices() -> dict[str, object]:
        deleted_count, filenames = db.delete_all_invoices(conn)
        for name in filenames:
            safe_path = paths.uploads_dir / Path(name).name
            if safe_path.exists():
                safe_path.unlink()
        return {"status": "deleted", "deleted_count": deleted_count}

    @application.delete("/api/invoices/{invoice_id}")
    def remove_invoice(invoice_id: int) -> dict[str, object]:
        try:
            unreferenced_file = db.delete_invoice_record(conn, invoice_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if unreferenced_file:
            safe_path = paths.uploads_dir / Path(unreferenced_file).name
            if safe_path.exists():
                safe_path.unlink()
        return {"status": "deleted", "deleted_count": 1}

    @application.get("/api/invoices/{invoice_id}", response_model=InvoiceRecord)
    def get_invoice(invoice_id: int) -> InvoiceRecord:
        try:
            return db.get_invoice_by_id(conn, invoice_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @application.get("/api/invoices/{invoice_id}/image")
    def get_invoice_image(invoice_id: int) -> FileResponse:
        try:
            invoice = db.get_invoice_by_id(conn, invoice_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        image_path = paths.uploads_dir / invoice.image_filename
        if not image_path.exists():
            raise HTTPException(status_code=404, detail="Ảnh hóa đơn không còn tồn tại trên ổ đĩa.")
        return FileResponse(
            str(image_path),
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @application.post("/api/invoices/{invoice_id}/rotate", response_model=InvoiceRecord)
    def rotate_invoice_image(
        invoice_id: int,
        degrees: int = Query(default=90),
    ) -> InvoiceRecord:
        try:
            invoice = db.get_invoice_by_id(conn, invoice_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        image_path = paths.uploads_dir / invoice.image_filename
        try:
            rotate_stored_image(image_path, degrees)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        db.update_invoice_rotation(conn, invoice_id, invoice.image_rotation + degrees)
        return db.get_invoice_by_id(conn, invoice_id)

    @application.post("/api/invoices/{invoice_id}/rescan", response_model=InvoiceRecord)
    def rescan_invoice(invoice_id: int) -> InvoiceRecord:
        try:
            existing = db.get_invoice_by_id(conn, invoice_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        try:
            return _process_stored_image(
                conn=conn,
                paths=paths,
                batch_id=existing.batch_id,
                stored_filename=existing.image_filename,
                image_rotation=existing.image_rotation,
                dav_connector=dav_connector,
            )
        except (RuntimeError, DavLookupError) as exc:
            logger.exception("Rescan upstream/OCR failure on invoice id=%s", invoice_id)
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Unexpected error rescanning invoice id=%s", invoice_id)
            raise HTTPException(
                status_code=500,
                detail=f"Lỗi đọc lại hóa đơn ({type(exc).__name__}): {exc}",
            ) from exc

    @application.post("/api/invoices/{invoice_id}/enrich-dav", response_model=DavEnrichResponse)
    def enrich_invoice_from_dav(invoice_id: int) -> DavEnrichResponse:
        try:
            invoice = db.get_invoice_by_id(conn, invoice_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        settings = db.get_settings(conn)
        try:
            updated_items, matched_count = enrich_invoice_items_with_online_dav(
                conn=conn,
                items=invoice.items,
                dav_connector=dav_connector,
                rounding_step=settings.price_rounding_step,
            )
        except DavLookupError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        for item in updated_items:
            db.update_invoice_item_record(conn, item)
        return DavEnrichResponse(
            matched_count=matched_count,
            invoice=db.get_invoice_by_id(conn, invoice_id),
        )

    @application.put("/api/invoice-items/{item_id}", response_model=InvoiceItemRecord)
    def update_invoice_item(
        item_id: int,
        payload: InvoiceItemUpdateRequest,
    ) -> InvoiceItemRecord:
        try:
            existing = db.get_invoice_item_by_id(conn, item_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        settings = db.get_settings(conn)
        updated = recalculate_item_from_edit(
            existing,
            payload,
            settings.price_rounding_step,
            settings.registration_price_source,
        )
        return db.update_invoice_item_record(conn, updated)

    @application.post("/api/invoices/{invoice_id}/items", response_model=InvoiceRecord)
    def add_blank_item(invoice_id: int) -> InvoiceRecord:
        settings = db.get_settings(conn)
        try:
            db.insert_blank_invoice_item(
                conn,
                invoice_id,
                settings.default_profit_percent,
                settings.default_dosage_rule,
            )
            return db.get_invoice_by_id(conn, invoice_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @application.delete("/api/invoice-items/{item_id}", response_model=InvoiceRecord)
    def delete_item(item_id: int) -> InvoiceRecord:
        try:
            invoice_id = db.delete_invoice_item_record(conn, item_id)
            return db.get_invoice_by_id(conn, invoice_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @application.post("/api/invoice-items/{item_id}/apply-dav/{dav_id}", response_model=InvoiceItemRecord)
    def apply_dav_entry(item_id: int, dav_id: int) -> InvoiceItemRecord:
        try:
            existing = db.get_invoice_item_by_id(conn, item_id)
            dav_entry = db.get_dav_entry_by_id(conn, dav_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        updated = apply_dav_candidate_to_item(existing, dav_entry)
        return db.update_invoice_item_record(conn, updated)

    @application.post("/api/invoices/apply-profit", response_model=list[InvoiceRecord])
    def apply_profit_to_invoices(payload: BatchProfitApplyRequest) -> list[InvoiceRecord]:
        settings = db.get_settings(conn)
        try:
            invoices = db.get_invoices_by_ids(conn, payload.invoice_ids)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        for invoice in invoices:
            for item in invoice.items:
                if item.cost_per_smallest_unit > 0:
                    item.profit_percent = payload.profit_percent
                    item.medcomm.gia_ban = calculate_suggested_sale_price(
                        cost_per_smallest_unit=item.cost_per_smallest_unit,
                        profit_percent=payload.profit_percent,
                        rounding_step=settings.price_rounding_step,
                    )
                    item.medcomm.don_gia_quy_doi = compute_conversion_prices(
                        base_sale_price=item.medcomm.gia_ban,
                        conversion_quantities=item.medcomm.so_luong_chuyen_doi_tuong_duong,
                    )
                    item.validation_errors = validate_medcomm_row(item.medcomm)
                    item.row_color = compute_row_color(
                        item.match_tier,
                        item.math_mismatch,
                        item.validation_errors,
                    )
                    db.update_invoice_item_record(conn, item)

        return db.get_invoices_by_ids(conn, payload.invoice_ids)

    @application.post("/api/invoices/export")
    def export_excel(payload: BatchExportRequest) -> StreamingResponse:
        if not payload.invoice_ids:
            raise HTTPException(status_code=400, detail="Chưa chọn hóa đơn nào để xuất Excel.")
        try:
            invoices = db.get_invoices_by_ids(conn, payload.invoice_ids)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        try:
            output_path, xlsx_bytes, missing_cell_count = export_invoices_to_medcomm_excel(
                invoices=invoices,
                template_path=paths.template_path,
                output_dir=paths.output_excel_dir,
            )
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if payload.save_to_cache:
            for invoice in invoices:
                for item in invoice.items:
                    if item.validation_errors:
                        continue
                    db.upsert_approved_product(
                        conn=conn,
                        invoice_name_norm=normalize_fuzzy_key(item.invoice_name),
                        invoice_name_raw=item.invoice_name,
                        default_invoice_unit=item.invoice_unit,
                        units_per_invoice_unit=item.units_per_invoice_unit,
                        medcomm=item.medcomm,
                    )
        db.mark_invoices_exported(conn, payload.invoice_ids)

        headers = {
            "Content-Disposition": f'attachment; filename="{output_path.name}"',
            "X-Saved-File": output_path.name,
            "X-Missing-Cells": str(missing_cell_count),
        }
        return StreamingResponse(
            BytesIO(xlsx_bytes),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers=headers,
        )

    return application


app = create_app(Path(__file__).resolve().parent.parent)
