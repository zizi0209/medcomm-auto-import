"""Medcomm Excel exporter preserving the official 2-sheet template structure."""

from copy import copy
from datetime import datetime
from io import BytesIO
from pathlib import Path
import re
import warnings
import zipfile
import openpyxl
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Border, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet
from app.models import InvoiceRecord, MedcommExportRow
from app.services.medcomm_rules import (
    MEDCOMM_HEADERS,
    canonicalize_product_group,
    find_invalid_medcomm_columns,
)


_EMPTY_NUMERIC_CELL_RE = re.compile(r'(<c\b[^>]*?)\s+t="n"(></c>|/>)')
_MISSING_CELL_FILL = PatternFill(fill_type="solid", start_color="FFFF9999", end_color="FFFF9999")
_MISSING_CELL_BORDER = Border(
    left=Side(style="medium", color="FFDC2626"),
    right=Side(style="medium", color="FFDC2626"),
    top=Side(style="medium", color="FFDC2626"),
    bottom=Side(style="medium", color="FFDC2626"),
)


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


def _build_missing_cell_formula(coord: str, col_idx: int, val: str | float | None) -> str:
    if val is None:
        return f"LEN(TRIM({coord}))=0"
    if col_idx == 11:
        return f"OR(LEN(TRIM({coord}))=0,{coord}<=0)"
    if col_idx == 10:
        return f"{coord}<0"
    escaped = str(val).strip().replace('"', '""')
    return f'TRIM({coord})="{escaped}"'


def _shift_template_cf_priorities(ws: Worksheet, offset: int) -> None:
    """Shift template Conditional Formatting priorities down so missing-cell red rules win."""
    for cf in ws.conditional_formatting:
        for rule in cf.rules:
            if rule.priority is not None:
                rule.priority += offset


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
) -> tuple[Path, bytes, int]:
    """Generate a Medcomm .xlsx workbook, highlighting missing/invalid cells in red."""
    if not template_path.exists():
        raise FileNotFoundError(f"Medcomm Excel template not found at '{template_path}'.")

    export_rows: list[MedcommExportRow] = []
    invalid_cols_per_row: list[dict[int, str]] = []
    seen_product_codes: dict[str, int] = {}
    seen_barcodes: dict[str, int] = {}
    row_counter = 0

    for invoice in invoices:
        for item in invoice.items:
            row_counter += 1
            invalid_cols = find_invalid_medcomm_columns(item.medcomm)
            code_key = item.medcomm.ma_san_pham.strip().upper()
            if code_key:
                if code_key in seen_product_codes:
                    invalid_cols[3] = (
                        f"Mã sản phẩm '{item.medcomm.ma_san_pham.strip()}' bị trùng với dòng {seen_product_codes[code_key]}."
                    )
                else:
                    seen_product_codes[code_key] = row_counter
            barcode_key = item.medcomm.ma_barcode.strip().upper()
            if barcode_key:
                if barcode_key in seen_barcodes:
                    invalid_cols[4] = (
                        f"Mã barcode '{item.medcomm.ma_barcode.strip()}' bị trùng với dòng {seen_barcodes[barcode_key]}."
                    )
                else:
                    seen_barcodes[barcode_key] = row_counter
            export_rows.append(item.medcomm)
            invalid_cols_per_row.append(invalid_cols)

    if not export_rows:
        raise ValueError("Không có mặt hàng nào để xuất file Excel.")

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

    missing_cell_count = 0
    invalid_cf_targets: list[tuple[str, str]] = []
    for idx, (medcomm_row, invalid_cols) in enumerate(zip(export_rows, invalid_cols_per_row)):
        excel_row_idx = idx + 2
        values = _row_to_excel_values(medcomm_row)
        for col_idx, val in enumerate(values, start=1):
            is_invalid = col_idx in invalid_cols
            if val is None and not is_invalid:
                continue
            cell = ws.cell(row=excel_row_idx, column=col_idx)
            if val is not None:
                cell.value = val
            font_style, align_style, num_fmt = sample_styles[col_idx - 1]
            cell.font = copy(font_style)
            cell.alignment = copy(align_style)
            cell.number_format = num_fmt
            if is_invalid:
                cell.fill = copy(_MISSING_CELL_FILL)
                cell.border = copy(_MISSING_CELL_BORDER)
                coord = f"{get_column_letter(col_idx)}{excel_row_idx}"
                invalid_cf_targets.append((coord, _build_missing_cell_formula(coord, col_idx, val)))
                missing_cell_count += 1

    if invalid_cf_targets:
        # Template sheet has yellow Conditional Formatting over A/E/G/I/K/O:V;
        # add top-priority stopIfTrue red rules so missing cells stand out over yellow.
        _shift_template_cf_priorities(ws, offset=len(invalid_cf_targets) + 50)
        for cf_priority, (coord, formula) in enumerate(invalid_cf_targets, start=1):
            rule = FormulaRule(
                formula=[formula],
                stopIfTrue=True,
                fill=copy(_MISSING_CELL_FILL),
                border=copy(_MISSING_CELL_BORDER),
            )
            rule.priority = cf_priority
            ws.conditional_formatting.add(coord, rule)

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
    return output_path, xlsx_bytes, missing_cell_count
