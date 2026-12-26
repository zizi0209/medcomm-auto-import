"""End-to-end integration tests using real SQLite, Pillow, openpyxl, and FastAPI TestClient."""

from io import BytesIO
from pathlib import Path
import shutil
from fastapi.testclient import TestClient
import openpyxl
from PIL import Image, ImageDraw, ImageFont
from app import db
from app.main import create_app
from app.models import SettingsData, VisionExtractedItem, VisionInvoiceExtraction
from app.services.enrichment import enrich_extracted_invoice
from app.services.image_processing import rotate_stored_image, save_and_normalize_uploaded_image
from app.services.pricing import (
    audit_line_math,
    calculate_cost_per_smallest_unit,
    calculate_suggested_sale_price,
    compute_conversion_prices,
)


def _setup_workspace(tmp_path: Path) -> Path:
    repo_root = Path(__file__).resolve().parent.parent
    (tmp_path / "templates").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        repo_root / "templates" / "MauNhapDanhMucSanPham.xlsx",
        tmp_path / "templates" / "MauNhapDanhMucSanPham.xlsx",
    )
    shutil.copytree(repo_root / "static", tmp_path / "static")
    return tmp_path


def _make_sample_dav_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(
        [
            "Số đăng ký",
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
    ws.append(
        [
            "VD-22222-21",
            "DQG00001234",
            "Amoxicillin 500mg",
            "Amoxicillin",
            "500mg",
            "Viên nang cứng",
            "Hộp 10 vỉ x 10 viên",
            "DHG Pharma",
            "Việt Nam",
            "Viên",
            1200,
        ]
    )
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_jpeg_bytes(width: int, height: int) -> bytes:
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def test_pricing_and_audit_calculations() -> None:
    computed, mismatch = audit_line_math(10.0, 50000.0, 5.0, 525000.0)
    assert computed == 525000.0
    assert mismatch is False

    _, bad_mismatch = audit_line_math(10.0, 50000.0, 5.0, 600000.0)
    assert bad_mismatch is True

    cost = calculate_cost_per_smallest_unit(525000.0, 10.0, 100.0)
    assert cost == 525.0
    suggested = calculate_suggested_sale_price(cost, 25.0, 500)
    assert suggested == 500.0
    high_suggested = calculate_suggested_sale_price(650.0, 30.0, 500)
    assert high_suggested == 1000.0
    assert compute_conversion_prices(1000.0, "10 - 100") == "10000-100000"


def test_full_api_dav_enrichment_edit_profit_and_excel_export(tmp_path: Path) -> None:
    workspace = _setup_workspace(tmp_path)
    app = create_app(workspace)
    client = TestClient(app)

    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 200

    # 1. Configure settings and API key lifecycle
    settings_res = client.put(
        "/api/settings",
        json={
            "default_profit_percent": 30.0,
            "price_rounding_step": 500,
            "default_dosage_rule": "HDSD",
            "registration_price_source": "invoice_unit_price",
            "gemini_model": "gemini-2.5-flash",
            "groq_model": "meta-llama/llama-4-scout-17b-16e-instruct",
            "openrouter_model": "google/gemini-2.0-flash-exp:free",
        },
    )
    assert settings_res.status_code == 200
    assert settings_res.json()["registration_price_source"] == "invoice_unit_price"

    key_res = client.post(
        "/api/keys",
        json={"provider": "gemini", "label": "Gemini Test", "api_key": "AIzaSyDummyTestKey123456"},
    )
    assert key_res.status_code == 200
    key_id = key_res.json()["id"]
    assert "AIzaSy..." in key_res.json()["api_key_masked"]
    assert client.post(f"/api/keys/{key_id}/toggle", json={"is_active": False}).status_code == 200
    assert client.post(f"/api/keys/{key_id}/reset").status_code == 200

    # 2. Import DAV catalog into SQLite
    dav_res = client.post(
        "/api/catalog/dav/import",
        files={
            "file": (
                "dav_sample.xlsx",
                _make_sample_dav_xlsx_bytes(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert dav_res.status_code == 200
    assert dav_res.json()["imported_count"] == 1

    # 3. Save/rotate image & run 3-tier enrichment into DB
    conn = app.state.db_conn
    uploads_dir = app.state.paths.uploads_dir
    stored_img = save_and_normalize_uploaded_image(_make_jpeg_bytes(400, 200), "inv.jpg", uploads_dir)
    rotate_stored_image(uploads_dir / stored_img, 90)
    with Image.open(uploads_dir / stored_img) as rotated:
        assert rotated.size == (200, 400)

    extraction = VisionInvoiceExtraction(
        supplier_name="Công ty Dược Test",
        invoice_number="HD001",
        invoice_date="25/12/2026",
        invoice_total_after_vat=625000.0,
        items=[
            VisionExtractedItem(
                ten_hang_hoa_don="Amox 500mg H/100",
                so_lo="LOT123",
                han_dung="12/2028",
                don_vi_hoa_don="Hộp",
                so_luong=5.0,
                don_gia=100000.0,
                vat_percent=5.0,
                thanh_tien_sau_vat=525000.0,
                loai_hang="Dược phẩm",
                ten_san_pham_chuan="Amoxicillin 500mg",
                ten_viet_tat="Amox",
                so_dang_ky_goi_y="",
                don_vi_tinh_nho_nhat="Viên",
                so_luong_dvt_nho_nhat_trong_1_dvt_hd=100.0,
                don_vi_chuyen_doi="Vỉ - Hộp",
                so_luong_chuyen_doi="10 - 100",
                nuoc_san_xuat="Việt Nam",
                hang_san_xuat="",
                lieu_dung="",
                hoat_chat_chinh="Amoxicillin",
                ham_luong="500mg",
                duong_dung="Uống",
                dang_dong_goi="Hộp 10 vỉ x 10 viên",
                dang_bao_che="Viên nang cứng",
            ),
            VisionExtractedItem(
                ten_hang_hoa_don="Bơm tiêm 5ml Vinahankook",
                so_lo="BT01",
                han_dung="10/2029",
                don_vi_hoa_don="Cái",
                so_luong=50.0,
                don_gia=2000.0,
                vat_percent=0.0,
                thanh_tien_sau_vat=100000.0,
                loai_hang="Vật tư y tế",
                ten_san_pham_chuan="Bơm tiêm 5ml",
                ten_viet_tat="",
                so_dang_ky_goi_y="",
                don_vi_tinh_nho_nhat="Cái",
                so_luong_dvt_nho_nhat_trong_1_dvt_hd=1.0,
                don_vi_chuyen_doi="",
                so_luong_chuyen_doi="",
                nuoc_san_xuat="Việt Nam",
                hang_san_xuat="Vinahankook",
                lieu_dung="",
                hoat_chat_chinh="",
                ham_luong="",
                duong_dung="",
                dang_dong_goi="",
                dang_bao_che="",
            ),
        ],
    )
    settings = SettingsData.model_validate(settings_res.json())
    enriched_items, computed_total, total_mismatch = enrich_extracted_invoice(conn, extraction, settings)
    assert total_mismatch is False
    assert computed_total == 625000.0
    assert enriched_items[0].match_tier == "tier2_dav"
    assert enriched_items[0].medcomm.ma_duoc_quoc_gia == "DQG00001234"
    assert enriched_items[0].medcomm.gia_dang_ky == 100000.0
    assert enriched_items[1].medcomm.gia_dang_ky == 2000.0
    assert enriched_items[0].medcomm.lieu_dung == "HDSD"
    assert enriched_items[0].row_color == "yellow"
    assert enriched_items[1].row_color == "yellow"

    inv = db.insert_invoice_with_items(
        conn=conn,
        batch_id="batch1",
        supplier_name=extraction.supplier_name,
        invoice_number=extraction.invoice_number,
        invoice_date=extraction.invoice_date,
        image_filename=stored_img,
        image_rotation=90,
        ocr_subtotal=0.0,
        ocr_vat_amount=0.0,
        ocr_total_amount=extraction.invoice_total_after_vat,
        computed_total_amount=computed_total,
        total_mismatch=total_mismatch,
        provider_used="gemini",
        api_key_label="Gemini Test",
        raw_ocr_json="{}",
        items=enriched_items,
    )

    # 4. Apply batch profit & export Medcomm Excel
    profit_res = client.post(
        "/api/invoices/apply-profit",
        json={"invoice_ids": [inv.id], "profit_percent": 40.0},
    )
    assert profit_res.status_code == 200
    assert profit_res.json()[0]["items"][0]["medcomm"]["gia_ban"] == 1500.0
    assert profit_res.json()[0]["items"][0]["medcomm"]["don_gia_quy_doi"] == "15000-150000"

    export_res = client.post(
        "/api/invoices/export",
        json={"invoice_ids": [inv.id], "save_to_cache": True},
    )
    assert export_res.status_code == 200

    wb = openpyxl.load_workbook(BytesIO(export_res.content))
    assert len(wb.sheetnames) == 2
    assert wb.sheetnames[0] == "Sheet dữ liệu sản phẩm"
    assert wb.sheetnames[1] == "Sheet ghi chú"
    ws = wb.worksheets[0]
    assert ws.cell(2, 1).value == "Dược phẩm"
    assert ws.cell(2, 2).value == "DQG00001234"
    assert ws.cell(2, 10).value == 100000.0
    assert ws.cell(2, 11).value == 1500.0
    assert ws.cell(2, 14).value == "15000-150000"
    assert ws.cell(3, 1).value == "Vật tư y tế"
    assert ws.cell(3, 5).value == "Bơm tiêm 5ml"
    assert ws.cell(3, 9).value == "Cái"
    assert ws.cell(3, 10).value == 2000.0
    assert ws.cell(4, 1).value is None  # Template sample row 4 was cleared

    # 5. Subsequent scan of same item hits Tier-1 cache (green)
    second_items, _, _ = enrich_extracted_invoice(conn, extraction, settings)
    assert second_items[0].match_tier == "tier1_cache"
    assert second_items[0].row_color == "green"
    assert second_items[1].match_tier == "tier1_cache"
    assert second_items[1].row_color == "green"

    # 6. History & image serving endpoints work
    hist_res = client.get("/api/invoices?limit=10")
    assert hist_res.status_code == 200
    assert hist_res.json()[0]["status"] == "exported"
    assert client.get(f"/api/invoices/{inv.id}/image").status_code == 200
    assert (uploads_dir / stored_img).exists()

    # 7. Editing an item clears or triggers Medcomm validation appropriately
    first_item = inv.items[0]
    bad_medcomm = first_item.medcomm.model_dump()
    bad_medcomm["ma_duoc_quoc_gia"] = ""
    bad_medcomm["so_dang_ky"] = ""
    edit_res = client.put(
        f"/api/invoice-items/{first_item.id}",
        json={
            "invoice_name": first_item.invoice_name,
            "lot_number": first_item.lot_number,
            "expiry_date": first_item.expiry_date,
            "invoice_unit": first_item.invoice_unit,
            "quantity": first_item.quantity,
            "unit_price": first_item.unit_price,
            "pre_tax_amount": first_item.pre_tax_amount,
            "vat_percent": first_item.vat_percent,
            "vat_amount": first_item.vat_amount,
            "line_total": first_item.line_total,
            "units_per_invoice_unit": first_item.units_per_invoice_unit,
            "profit_percent": first_item.profit_percent,
            "recalculate_price": False,
            "medcomm": bad_medcomm,
        },
    )
    assert edit_res.status_code == 200
    assert edit_res.json()["row_color"] == "red"
    assert any("Số đăng ký" in err for err in edit_res.json()["validation_errors"])

    # Exporting with missing required fields still succeeds and highlights missing cells in red
    partial_export = client.post(
        "/api/invoices/export",
        json={"invoice_ids": [inv.id], "save_to_cache": False},
    )
    assert partial_export.status_code == 200
    assert int(partial_export.headers["X-Missing-Cells"]) >= 1
    partial_wb = openpyxl.load_workbook(BytesIO(partial_export.content))
    partial_ws = partial_wb.worksheets[0]
    # Col 7 (Số đăng ký (*)) is empty and highlighted red; Col 5 (Tên sản phẩm (*)) is filled and unhighlighted
    sdk_cell = partial_ws.cell(2, 7)
    name_cell = partial_ws.cell(2, 5)
    assert sdk_cell.value is None
    assert sdk_cell.fill.fill_type == "solid"
    assert sdk_cell.fill.start_color.rgb in ("00FF9999", "FFFF9999")
    assert name_cell.fill.fill_type is None
    # A high-priority Conditional Formatting rule must also target G2 so it beats template yellow fills in Excel
    g2_cf_rules = [
        rule
        for cf in partial_ws.conditional_formatting
        if "G2" in str(cf.sqref)
        for rule in cf.rules
    ]
    assert len(g2_cf_rules) == 1
    assert g2_cf_rules[0].stopIfTrue is True
    assert g2_cf_rules[0].priority == 1

    # Apply DAV entry back onto the item -> fixes SĐK/DQG and clears red status
    dav_search = client.get("/api/catalog/dav/search?q=Amoxicillin").json()
    assert len(dav_search) == 1
    apply_dav = client.post(f"/api/invoice-items/{first_item.id}/apply-dav/{dav_search[0]['id']}")
    assert apply_dav.status_code == 200
    assert apply_dav.json()["row_color"] == "yellow"
    assert apply_dav.json()["validation_errors"] == []

    # Deleting invoice removes both DB record and unreferenced upload image
    del_inv = client.delete(f"/api/invoices/{inv.id}")
    assert del_inv.status_code == 200
    assert client.get(f"/api/invoices/{inv.id}").status_code == 404
    assert not (uploads_dir / stored_img).exists()


def test_keyless_invoice_scan_uses_local_windows_ocr_and_displays_table(tmp_path: Path) -> None:
    workspace = _setup_workspace(tmp_path)
    app = create_app(workspace)
    client = TestClient(app)

    # Import DAV catalog first, with zero API keys configured
    dav_res = client.post(
        "/api/catalog/dav/import",
        files={
            "file": (
                "dav_sample.xlsx",
                _make_sample_dav_xlsx_bytes(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert dav_res.status_code == 200
    assert client.get("/api/keys").json() == []

    # Render a realistic invoice image on disk and upload it via /api/invoices/scan
    img = Image.new("RGB", (1200, 420), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 24)
    draw.text((40, 30), "CONG TY DUOC PHAM TEST", fill="black", font=font)
    draw.text((40, 85), "STT  Ten hang hoa              Lo       HD       DVT   SL    Don gia    Thanh tien", fill="black", font=font)
    draw.text((40, 140), "1    Amoxicillin 500mg         LOT123   12/2028  Hop   5     100000     500000", fill="black", font=font)
    draw.text((40, 210), "Tong cong: 500000", fill="black", font=font)
    buf = BytesIO()
    img.save(buf, format="JPEG")

    scan_res = client.post(
        "/api/invoices/scan",
        files={"files": ("invoice_keyless.jpg", buf.getvalue(), "image/jpeg")},
    )
    assert scan_res.status_code == 200
    invoices = scan_res.json()["invoices"]
    assert len(invoices) == 1
    inv = invoices[0]
    assert inv["provider_used"] == "local_ocr"
    assert len(inv["items"]) >= 1
    assert any("Amoxicillin" in item["invoice_name"] for item in inv["items"])
    assert inv["items"][0]["medcomm"]["ma_duoc_quoc_gia"] == "DQG00001234"
    assert inv["items"][0]["medcomm"]["don_vi_tinh_nho_nhat"] == "Viên"
    assert inv["items"][0]["medcomm"]["don_vi_chuyen_doi"] == "Hộp"

    # When manufacturer/country cannot be read from invoice, default to "NULL"
    no_mfg = client.post(
        "/api/invoices/scan",
        files={
            "files": (
                "no_mfg.jpg",
                buf.getvalue(),
                "image/jpeg",
            )
        },
    )
    assert no_mfg.status_code == 200
    assert no_mfg.json()["invoices"][0]["items"][0]["medcomm"]["hang_san_xuat"] in ("DHG Pharma", "NULL")

    # Manual add & delete row endpoints
    added = client.post(f"/api/invoices/{inv['id']}/items")
    assert added.status_code == 200
    assert len(added.json()["items"]) == len(inv["items"]) + 1
    new_item_id = added.json()["items"][-1]["id"]

    deleted = client.delete(f"/api/invoice-items/{new_item_id}")
    assert deleted.status_code == 200
    assert len(deleted.json()["items"]) == len(inv["items"])

    clear_res = client.delete("/api/invoices")
    assert clear_res.status_code == 200
    assert clear_res.json()["deleted_count"] == 2
    assert client.get("/api/invoices?limit=10").json() == []
    assert list(app.state.paths.uploads_dir.glob("*")) == []


def test_keyless_online_dav_sync_export_and_enrich(tmp_path: Path) -> None:
    workspace = _setup_workspace(tmp_path)
    app = create_app(workspace)
    client = TestClient(app)

    # 1. Sync a single known registration from public dichvucong.dav.gov.vn without any API key
    sync_res = client.post(
        "/api/catalog/dav/sync",
        json={"queries": ["VD-27288-17"], "max_pages_per_query": 1},
    )
    assert sync_res.status_code == 200
    sync_data = sync_res.json()
    assert sync_data["fetched_count"] >= 1
    assert sync_data["total_catalog_count"] >= 1

    # 2. Export synced DAV catalog as .xlsx and verify re-import compatibility
    export_dav = client.get("/api/catalog/dav/export")
    assert export_dav.status_code == 200
    reimport = client.post(
        "/api/catalog/dav/import",
        files={
            "file": (
                "DanhMucThuoc_DAV.xlsx",
                export_dav.content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert reimport.status_code == 200
    assert reimport.json()["imported_count"] >= 1

    # 3. Search by old registration number returns the synced record
    search_res = client.get("/api/catalog/dav/search?sdk=VD-27288-17")
    assert search_res.status_code == 200
    assert len(search_res.json()) >= 1
    assert "Novomycine" in search_res.json()[0]["ten_thuoc"]

    # 4. Create an un-enriched Tier-3 item (no SĐK) and auto-fill from DAV without API key
    conn = app.state.db_conn
    settings = db.get_settings(conn)
    extraction = VisionInvoiceExtraction(
        supplier_name="Nhà thuốc Test",
        invoice_number="HD-DAV-01",
        invoice_date="25/12/2026",
        invoice_total_after_vat=100000.0,
        items=[
            VisionExtractedItem(
                ten_hang_hoa_don="DOXY 100 V/10 1--1/100 (XNISO)",
                so_lo="L01",
                han_dung="12/2028",
                don_vi_hoa_don="Hộp",
                so_luong=1.0,
                don_gia=100000.0,
                vat_percent=0.0,
                thanh_tien_sau_vat=100000.0,
                loai_hang="Dược phẩm",
                ten_san_pham_chuan="DOXY 100 V/10 1--1/100 (XNISO)",
                ten_viet_tat="DOXY 100",
                so_dang_ky_goi_y="",
                don_vi_tinh_nho_nhat="Viên",
                so_luong_dvt_nho_nhat_trong_1_dvt_hd=100.0,
                don_vi_chuyen_doi="Hộp",
                so_luong_chuyen_doi="100",
                nuoc_san_xuat="",
                hang_san_xuat="",
                lieu_dung="HDSD",
                hoat_chat_chinh="",
                ham_luong="",
                duong_dung="",
                dang_dong_goi="",
                dang_bao_che="",
            )
        ],
    )
    enriched_items, computed_total, total_mismatch = enrich_extracted_invoice(conn, extraction, settings)
    inv = db.insert_invoice_with_items(
        conn=conn,
        batch_id="batch_dav",
        supplier_name=extraction.supplier_name,
        invoice_number=extraction.invoice_number,
        invoice_date=extraction.invoice_date,
        image_filename="dummy.jpg",
        image_rotation=0,
        ocr_subtotal=0.0,
        ocr_vat_amount=0.0,
        ocr_total_amount=extraction.invoice_total_after_vat,
        computed_total_amount=computed_total,
        total_mismatch=total_mismatch,
        provider_used="local_ocr",
        api_key_label="Windows OCR (Offline)",
        raw_ocr_json="{}",
        items=enriched_items,
    )
    assert inv.items[0].medcomm.so_dang_ky == ""

    enrich_res = client.post(f"/api/invoices/{inv.id}/enrich-dav")
    assert enrich_res.status_code == 200
    enrich_payload = enrich_res.json()
    assert enrich_payload["matched_count"] == 1
    enriched_row = enrich_payload["invoice"]["items"][0]
    assert enriched_row["medcomm"]["so_dang_ky"] != ""
    assert enriched_row["medcomm"]["hoat_chat_chinh"] != ""
    assert enriched_row["medcomm"]["hang_san_xuat"] != "NULL"
    assert enriched_row["validation_errors"] == []

    # 5. Clearing DAV catalog removes all entries and compacts SQLite cleanly
    clear_dav = client.delete("/api/catalog/dav")
    assert clear_dav.status_code == 200
    assert clear_dav.json()["deleted_count"] >= 1
    meta_after = client.get("/api/meta").json()
    assert meta_after["stats"]["dav_catalog_count"] == 0


def test_product_name_short_name_and_strict_dav_matching(tmp_path: Path) -> None:
    from app.models import DavCatalogEntry
    from app.services.invoice_inference import (
        clean_ocr_invoice_product_text,
        infer_medcomm_fields_from_invoice_name,
    )

    workspace = _setup_workspace(tmp_path)
    app = create_app(workspace)
    conn = app.state.db_conn
    settings = db.get_settings(conn)

    # Seed DAV entries that previously caused false matches (Gasmezol, Nigaz 500, Gacopen 300, Suritil 5mg, Uramin)
    decoy_entries = [
        DavCatalogEntry(
            id=0,
            so_dang_ky="893110102525",
            so_dang_ky_cu="",
            ma_duoc_quoc_gia="",
            ten_thuoc="Gasmezol",
            ten_thuoc_norm="gasmezol",
            hoat_chat="Esomeprazol (dưới dạng hạt Esomeprazol magnesi bao tan trong ruột 22,5% w/w)",
            ham_luong="40mg",
            dang_bao_che="Viên nang cứng",
            quy_cach_dong_goi="Hộp 3 vỉ x 10 viên",
            hang_san_xuat="Công ty TNHH Traphaco Hưng Yên",
            nuoc_san_xuat="Việt Nam",
            don_vi_tinh="Viên",
            gia_ke_khai=None,
            source_file="test",
            updated_at="2026-12-26T00:00:00+00:00",
        ),
        DavCatalogEntry(
            id=0,
            so_dang_ky="893110270423",
            so_dang_ky_cu="",
            ma_duoc_quoc_gia="",
            ten_thuoc="Nigaz 500",
            ten_thuoc_norm="nigaz 500",
            hoat_chat="Nabumeton",
            ham_luong="500mg",
            dang_bao_che="Viên nén bao phim",
            quy_cach_dong_goi="Hộp 10 vỉ x 10 viên",
            hang_san_xuat="Công Ty Cổ Phần Dược Hậu Giang",
            nuoc_san_xuat="Việt Nam",
            don_vi_tinh="Viên",
            gia_ke_khai=None,
            source_file="test",
            updated_at="2026-12-26T00:00:00+00:00",
        ),
        DavCatalogEntry(
            id=0,
            so_dang_ky="893110211823",
            so_dang_ky_cu="",
            ma_duoc_quoc_gia="",
            ten_thuoc="Gacopen 300",
            ten_thuoc_norm="gacopen 300",
            hoat_chat="Gabapentin 300mg",
            ham_luong="300mg",
            dang_bao_che="Viên nang cứng",
            quy_cach_dong_goi="Hộp 3 vỉ x 10 viên",
            hang_san_xuat="Công ty cổ phần dược Hậu Giang",
            nuoc_san_xuat="Việt Nam",
            don_vi_tinh="Viên",
            gia_ke_khai=None,
            source_file="test",
            updated_at="2026-12-26T00:00:00+00:00",
        ),
        DavCatalogEntry(
            id=0,
            so_dang_ky="893110246900",
            so_dang_ky_cu="",
            ma_duoc_quoc_gia="",
            ten_thuoc="Suritil 5mg",
            ten_thuoc_norm="suritil 5mg",
            hoat_chat="Ramipril",
            ham_luong="5mg",
            dang_bao_che="Viên nén",
            quy_cach_dong_goi="Hộp 3 vỉ x 10 viên",
            hang_san_xuat="Công ty cổ phần xuất nhập khẩu y tế Domesco",
            nuoc_san_xuat="Việt Nam",
            don_vi_tinh="Viên",
            gia_ke_khai=None,
            source_file="test",
            updated_at="2026-12-26T00:00:00+00:00",
        ),
        DavCatalogEntry(
            id=0,
            so_dang_ky="VN-11740-11",
            so_dang_ky_cu="",
            ma_duoc_quoc_gia="",
            ten_thuoc="Uramin Soln. 250ml; 500ml",
            ten_thuoc_norm="uramin soln 250ml 500ml",
            hoat_chat="Hỗn hợp amino acid",
            ham_luong="--",
            dang_bao_che="Dung dịch tiêm truyền",
            quy_cach_dong_goi="Chai thuỷ tinh 500ml hoặc 250ml",
            hang_san_xuat="Boryung Pharmaceutical Co., Ltd.",
            nuoc_san_xuat="Hàn Quốc",
            don_vi_tinh="Chai",
            gia_ke_khai=None,
            source_file="test",
            updated_at="2026-12-26T00:00:00+00:00",
        ),
        DavCatalogEntry(
            id=0,
            so_dang_ky="893100928124",
            so_dang_ky_cu="",
            ma_duoc_quoc_gia="",
            ten_thuoc="Dung dịch Milian",
            ten_thuoc_norm="dung dich milian",
            hoat_chat="Mỗi 10ml chứa: Xanh methylen 200mg; Tím tinh thể 25mg",
            ham_luong="",
            dang_bao_che="Dung dịch dùng ngoài",
            quy_cach_dong_goi="Hộp 1 lọ x 20ml",
            hang_san_xuat="Công ty cổ phần Hóa Dược Việt Nam",
            nuoc_san_xuat="Việt Nam",
            don_vi_tinh="Lọ",
            gia_ke_khai=None,
            source_file="test",
            updated_at="2026-12-26T00:00:00+00:00",
        ),
    ]
    db.upsert_dav_catalog_entries(conn, decoy_entries)

    assert clean_ocr_invoice_product_text("AMOX.SOO vno WI CO (MEKOPHAR)") == "AMOX 500 V/10 H/100 (MEKOPHAR)"
    assert clean_ocr_invoice_product_text("MILIAN GQCLIÉN)") == "MILIAN (NGỌC LIÊN)"
    assert clean_ocr_invoice_product_text("NM TOBCOL DEX C/5ML 0/2)") == "NM TOBCOL DEX C/5ML (3/2)"

    amox_meta = infer_medcomm_fields_from_invoice_name("AMOX.SOO vno WI CO (MEKOPHAR)", "Hộp", "HDSD")
    assert amox_meta.ten_san_pham_chuan == "Amoxicillin 500mg"
    assert amox_meta.ten_viet_tat == "Amox 500"

    def _make_item(raw_name: str, unit: str, qty: float, price: float) -> VisionExtractedItem:
        cleaned = clean_ocr_invoice_product_text(raw_name)
        meta = infer_medcomm_fields_from_invoice_name(cleaned, unit, "HDSD")
        return VisionExtractedItem(
            ten_hang_hoa_don=cleaned,
            so_lo="L01",
            han_dung="12/2028",
            don_vi_hoa_don=unit,
            so_luong=qty,
            don_gia=price,
            vat_percent=0.0,
            thanh_tien_sau_vat=qty * price,
            loai_hang=meta.loai_hang,
            ten_san_pham_chuan=meta.ten_san_pham_chuan,
            ten_viet_tat=meta.ten_viet_tat,
            so_dang_ky_goi_y="",
            don_vi_tinh_nho_nhat="Cái" if meta.loai_hang == "Vật tư y tế" else "Viên",
            so_luong_dvt_nho_nhat_trong_1_dvt_hd=1.0,
            don_vi_chuyen_doi=unit if unit != "Viên" else "",
            so_luong_chuyen_doi="",
            nuoc_san_xuat=meta.nuoc_san_xuat,
            hang_san_xuat=meta.hang_san_xuat,
            lieu_dung=meta.lieu_dung,
            hoat_chat_chinh=meta.hoat_chat_chinh,
            ham_luong=meta.ham_luong_nong_do,
            duong_dung=meta.duong_dung,
            dang_dong_goi=meta.dang_dong_goi,
            dang_bao_che=meta.dang_bao_che,
        )

    extraction = VisionInvoiceExtraction(
        supplier_name="Dược phẩm Mỹ Anh",
        invoice_number="HD-TEST-02",
        invoice_date="26/12/2026",
        invoice_total_after_vat=500000.0,
        items=[
            _make_item("W30 (MERCK) tan", "Hộp", 1.0, 100000.0),
            _make_item("GANG TAY ROI H/50 (SIZE S VGLOVER)", "Hộp", 1.0, 100000.0),
            _make_item("GAC SMALL (DTHA)", "Bịch", 1.0, 50000.0),
            _make_item("PREDNISOLON SMG V/10 (DOMESCO)", "Vỉ", 1.0, 50000.0),
            _make_item("CON 90 XIT C/500ML (V.PHUC)", "Chai", 1.0, 100000.0),
            _make_item("MILIAN GQCLIÉN)", "Chai", 1.0, 100000.0),
        ],
    )
    enriched, _, _ = enrich_extracted_invoice(conn, extraction, settings)

    # 1. Garbled 'W30 (MERCK) tan' must NOT falsely match Gasmezol or leak 'W30 (MERCK) tan' into ten_viet_tat
    assert enriched[0].match_tier == "tier3_ai"
    assert enriched[0].medcomm.ten_san_pham != "Gasmezol"
    assert enriched[0].medcomm.ten_viet_tat == ""

    # 2. Medical supplies must NEVER match DAV drugs (Nigaz 500 / Gacopen 300)
    assert enriched[1].medcomm.loai_hang == "Vật tư y tế"
    assert enriched[1].match_tier == "tier3_ai"
    assert enriched[1].medcomm.ten_san_pham == "Găng tay rời (Size S)"
    assert enriched[1].medcomm.ten_viet_tat == ""

    assert enriched[2].medcomm.loai_hang == "Vật tư y tế"
    assert enriched[2].match_tier == "tier3_ai"
    assert enriched[2].medcomm.ten_san_pham == "Gạc y tế Small"
    assert enriched[2].medcomm.ten_viet_tat == ""

    # 3. Prednisolon 5mg (Domesco) must NOT match Suritil (Ramipril)
    assert enriched[3].match_tier == "tier3_ai"
    assert enriched[3].medcomm.ten_san_pham == "Prednisolon 5mg"
    assert enriched[3].medcomm.ten_viet_tat == ""

    # 4. Con 90 xit must NOT match Uramin Soln.
    assert enriched[4].match_tier == "tier3_ai"
    assert enriched[4].medcomm.ten_san_pham == "Cồn 90° xịt"
    assert enriched[4].medcomm.ten_viet_tat == ""

    # 5. Milian (Ngọc Liên) SHOULD match Dung dịch Milian cleanly with empty short name
    assert enriched[5].match_tier == "tier2_dav"
    assert enriched[5].medcomm.ten_san_pham == "Dung dịch Milian"
    assert enriched[5].medcomm.so_dang_ky == "893100928124"
    assert enriched[5].medcomm.ten_viet_tat == ""
    assert enriched[5].medcomm.gia_dang_ky == 100000.0

    # Verify the three registration_price_source modes deterministically
    from app.services.enrichment import resolve_registration_price

    assert resolve_registration_price("invoice_unit_price", 65714.0, 690.0, 1200.0) == 65714.0
    assert resolve_registration_price("cost_per_unit", 65714.0, 690.0, 1200.0) == 690.0
    assert resolve_registration_price("dav_or_zero", 65714.0, 690.0, 1200.0) == 1200.0
    assert resolve_registration_price("dav_or_zero", 65714.0, 690.0, None) == 0.0


def test_truncated_image_returns_400_and_tall_invoice_scans_cleanly(tmp_path: Path) -> None:
    workspace = _setup_workspace(tmp_path)
    app = create_app(workspace)
    client = TestClient(app)

    # 1. Truncated JPEG must fail cleanly with HTTP 400 (never unhandled 500)
    valid_jpeg = _make_jpeg_bytes(400, 300)
    truncated_jpeg = valid_jpeg[: len(valid_jpeg) // 2]
    bad_res = client.post(
        "/api/invoices/scan",
        files={"files": ("broken_zalo.jpg", truncated_jpeg, "image/jpeg")},
    )
    assert bad_res.status_code == 400
    assert "broken_zalo.jpg" in bad_res.json()["detail"]

    # 2. Tall portrait invoice (>2400px, >20 rows) must stay within OCR dimension limits and scan cleanly
    tall_img = Image.new("RGB", (1600, 2600), "white")
    draw = ImageDraw.Draw(tall_img)
    font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 22)
    draw.text((40, 30), "CONG TY DUOC PHAM TEST", fill="black", font=font)
    draw.text((40, 80), "STT  Ten hang hoa              Lo       HD       DVT   SL    Don gia    Thanh tien", fill="black", font=font)
    for idx in range(1, 23):
        y = 130 + idx * 95
        draw.text((40, y), f"{idx}    AMOX 500 V/10 H/100      LOT{idx}    12/2028  Hop   2     50000      100000", fill="black", font=font)
    buf = BytesIO()
    tall_img.save(buf, format="JPEG")
    tall_res = client.post(
        "/api/invoices/scan",
        files={"files": ("tall_invoice.jpg", buf.getvalue(), "image/jpeg")},
    )
    assert tall_res.status_code == 200
    scanned_items = tall_res.json()["invoices"][0]["items"]
    assert len(scanned_items) >= 20
    assert scanned_items[0]["medcomm"]["gia_dang_ky"] == 50000.0

    # 3. Skew detection handles tilted horizontal table lines cleanly across OpenCV HoughLinesP shapes
    import numpy as np
    from app.services.local_ocr import _detect_table_skew_angle

    tilted = Image.new("RGB", (1000, 500), "white")
    tdraw = ImageDraw.Draw(tilted)
    tdraw.line((60, 140, 940, 158), fill="black", width=4)
    tdraw.line((60, 280, 940, 298), fill="black", width=4)
    gray_tilted = np.array(tilted.convert("L"))
    angle = _detect_table_skew_angle(gray_tilted)
    assert 0.8 <= angle <= 2.5


def test_rotated_invoices_auto_orient_and_extract_on_first_scan(tmp_path: Path) -> None:
    workspace = _setup_workspace(tmp_path)
    app = create_app(workspace)
    client = TestClient(app)

    upright = Image.new("RGB", (1200, 420), "white")
    draw = ImageDraw.Draw(upright)
    font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 24)
    draw.text((40, 30), "CONG TY DUOC PHAM TEST", fill="black", font=font)
    draw.text((40, 85), "STT  Ten hang hoa              Lo       HD       DVT   SL    Don gia    Thanh tien", fill="black", font=font)
    draw.text((40, 140), "1    Amoxicillin 500mg         LOT123   12/2028  Hop   5     100000     500000", fill="black", font=font)
    draw.text((40, 210), "Tong cong: 500000", fill="black", font=font)

    # Rotate upright image by 180 (upside down), 90 CCW (needs 90 CW), and 270 CCW (needs 270 CW).
    cases = [
        ("upside_down.jpg", 180, 180),
        ("sideways_ccw90.jpg", 90, 90),
        ("sideways_cw90.jpg", -90, 270),
    ]
    for filename, pil_ccw_angle, expected_cw_fix in cases:
        rotated_input = upright.rotate(pil_ccw_angle, expand=True)
        buf = BytesIO()
        rotated_input.save(buf, format="JPEG", quality=92)

        res = client.post(
            "/api/invoices/scan",
            files={"files": (filename, buf.getvalue(), "image/jpeg")},
        )
        assert res.status_code == 200
        inv = res.json()["invoices"][0]
        assert inv["image_rotation"] == expected_cw_fix
        assert inv["ocr_total_amount"] == 500000.0
        assert any("Amoxicillin" in item["invoice_name"] for item in inv["items"])

        # Stored image returned to the UI must now be physically upright (landscape 1200x420).
        img_res = client.get(f"/api/invoices/{inv['id']}/image")
        assert img_res.status_code == 200
        with Image.open(BytesIO(img_res.content)) as saved_img:
            assert saved_img.size == (1200, 420)
