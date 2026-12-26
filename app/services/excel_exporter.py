"""Medcomm Excel exporter preserving the official 2-sheet template structure."""

from copy import copy
from datetime import datetime
from io import BytesIO
from pathlib import Path
import re
import warnings
import zipfile
import openpyxl
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet
from app.models import InvoiceRecord, MedcommExportRow
from app.services.medcomm_rules import (
    MEDCOMM_HEADERS,
    canonicalize_product_group,
    validate_medcomm_row,
)


_EMPTY_NUMERIC_CELL_RE = re.compile(r'(<c\b[^>]*?)\s+t="n"(></c>|/>)')


def _strip_empty_numeric_cell_types(xlsx_bytes: bytes) -> bytes:
    """Remove openpyxl's empty t='n' type attributes so Excel/JS parsers read blank cells as empty, not NaN."""
    src_buf = BytesIO(xlsx_bytes)
    dst_buf = BytesIO()
    with zipfile.ZipFile(src_buf, "r") as zin, zipfile.ZipFile(dst_buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            content = zin.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml":
                xml_text = content.decode("utf-8")
                xml_text = _EMPTY_NUMERIC_CELL_RE.sub(r"\1\2", xml_text)
                content = xml_text.encode("utf-8")
            zout.writestr(info, content)
    return dst_buf.getvalue()


def _cell_value_or_none(value: str) -> str | None:
    stripped = value.strip()
    return stripped if stripped else None


def _row_to_excel_values(row: MedcommExportRow) -> list[str | float | None]:
    return [
        _cell_value_or_none(row.loai_hang),
        _cell_value_or_none(row.ma_duoc_quoc_gia),
        _cell_value_or_none(row.ma_san_pham),
        _cell_value_or_none(row.ma_barcode),
        _cell_value_or_none(row.ten_san_pham),
        _cell_value_or_none(row.ten_viet_tat),
        _cell_value_or_none(row.so_dang_ky),
        canonicalize_product_group(row.ten_nhom_san_pham),
        _cell_value_or_none(row.don_vi_tinh_nho_nhat),
        row.gia_dang_ky if row.gia_dang_ky is not None else 0,
        row.gia_ban,
        _cell_value_or_none(row.don_vi_chuyen_doi),
        _cell_value_or_none(row.so_luong_chuyen_doi_tuong_duong),
        _cell_value_or_none(row.don_gia_quy_doi),
        _cell_value_or_none(row.nuoc_san_xuat),
        _cell_value_or_none(row.hang_san_xuat),
        _cell_value_or_none(row.lieu_dung),
        _cell_value_or_none(row.hoat_chat_chinh),
        _cell_value_or_none(row.ham_luong_nong_do),
        _cell_value_or_none(row.duong_dung),
        _cell_value_or_none(row.dang_dong_goi),
        _cell_value_or_none(row.dang_bao_che),
        _cell_value_or_none(row.mo_ta),
    ]


def _capture_sample_styles(ws: Worksheet, sample_row: int, col_count: int) -> list[tuple[object, object, str]]:
    styles: list[tuple[object, object, str]] = []
    for col_idx in range(1, col_count + 1):
        cell = ws.cell(row=sample_row, column=col_idx)
        styles.append((copy(cell.font), copy(cell.alignment), str(cell.number_format)))
    return styles


def export_invoices_to_medcomm_excel(
    invoices: list[InvoiceRecord],
    template_path: Path,
    output_dir: Path,
) -> tuple[Path, bytes]:
    """Validate all invoice items and generate a Medcomm-compliant .xlsx workbook."""
    if not template_path.exists():
        raise FileNotFoundError(f"Medcomm Excel template not found at '{template_path}'.")

    export_rows: list[MedcommExportRow] = []
    validation_failures: list[str] = []
    seen_product_codes: dict[str, int] = {}
    seen_barcodes: dict[str, int] = {}
    row_counter = 0

    for invoice in invoices:
        for item in invoice.items:
            row_counter += 1
            errors = validate_medcomm_row(item.medcomm)
            code_key = item.medcomm.ma_san_pham.strip().upper()
            if code_key:
                if code_key in seen_product_codes:
                    errors.append(
                        f"Mã sản phẩm '{item.medcomm.ma_san_pham.strip()}' bị trùng với dòng {seen_product_codes[code_key]}."
                    )
                else:
                    seen_product_codes[code_key] = row_counter
            barcode_key = item.medcomm.ma_barcode.strip().upper()
            if barcode_key:
                if barcode_key in seen_barcodes:
                    errors.append(
                        f"Mã barcode '{item.medcomm.ma_barcode.strip()}' bị trùng với dòng {seen_barcodes[barcode_key]}."
                    )
                else:
                    seen_barcodes[barcode_key] = row_counter
            if errors:
                label = item.medcomm.ten_san_pham or item.invoice_name or f"Dòng {row_counter}"
                validation_failures.append(f"Dòng {row_counter} ({label}): {'; '.join(errors)}")
            export_rows.append(item.medcomm)

    if not export_rows:
        raise ValueError("Không có mặt hàng nào để xuất file Excel.")

    if validation_failures:
        joined = "\n".join(validation_failures)
        raise ValueError(
            f"Dữ liệu chưa đạt chuẩn Medcomm tại {len(validation_failures)} dòng:\n{joined}"
        )

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Data Validation extension is not supported")
        wb = openpyxl.load_workbook(template_path)

    ws = wb.worksheets[0]
    col_count = len(MEDCOMM_HEADERS)
    sample_styles = _capture_sample_styles(ws, sample_row=2, col_count=col_count)

    # Remove template sample rows and stale row dimensions while keeping row 1 headers intact.
    if ws.max_row > 1:
        ws.delete_rows(2, ws.max_row - 1)
    for row_idx in [r for r in ws.row_dimensions if r >= 2]:
        del ws.row_dimensions[row_idx]

    for idx, medcomm_row in enumerate(export_rows):
        excel_row_idx = idx + 2
        values = _row_to_excel_values(medcomm_row)
        for col_idx, val in enumerate(values, start=1):
            if val is None:
                continue
            cell = ws.cell(row=excel_row_idx, column=col_idx, value=val)
            font_style, align_style, num_fmt = sample_styles[col_idx - 1]
            cell.font = copy(font_style)
            cell.alignment = copy(align_style)
            cell.number_format = num_fmt

    notes_sheet_name = wb.sheetnames[1]
    max_dv_row = max(200, len(export_rows) + 50)
    category_dv = DataValidation(
        type="list",
        formula1=f"'{notes_sheet_name}'!$C$4:$C$6",
        allow_blank=True,
    )
    unit_dv = DataValidation(
        type="list",
        formula1=f"'{notes_sheet_name}'!$G$6:$G$51",
        allow_blank=True,
    )
    ws.add_data_validation(category_dv)
    ws.add_data_validation(unit_dv)
    category_dv.add(f"A2:A{max_dv_row}")
    unit_dv.add(f"I2:I{max_dv_row}")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_filename = f"Medcomm_DanhMuc_{timestamp}.xlsx"
    output_path = output_dir / output_filename

    buffer = BytesIO()
    wb.save(buffer)
    wb.close()
    xlsx_bytes = _strip_empty_numeric_cell_types(buffer.getvalue())
    output_path.write_bytes(xlsx_bytes)
    return output_path, xlsx_bytes
