"""Strict Pydantic data models for MedcommAutoImport."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


ProductCategory = Literal["Dược phẩm", "Vật tư y tế", "Sản phẩm khác"]
ProviderName = Literal["gemini", "groq", "openrouter"]
KeyStatus = Literal["active", "rate_limited", "exhausted", "invalid"]
MatchTier = Literal["tier1_cache", "tier2_dav", "tier3_ai", "manual"]
RowColor = Literal["green", "yellow", "red"]
InvoiceStatus = Literal["draft", "exported"]
RegistrationPriceSource = Literal["invoice_unit_price", "cost_per_unit", "dav_or_zero"]


class SettingsData(BaseModel):
    """Persisted application settings editable from the Settings screen."""

    model_config = ConfigDict(extra="ignore")

    default_profit_percent: float = Field(ge=0.0, le=500.0)
    price_rounding_step: int = Field(ge=1, le=100000)
    default_dosage_rule: str = Field(min_length=1)
    registration_price_source: RegistrationPriceSource = "invoice_unit_price"
    gemini_model: str = Field(min_length=1)
    groq_model: str = Field(min_length=1)
    openrouter_model: str = Field(min_length=1)


class ApiKeyCreateRequest(BaseModel):
    """Request payload for adding an API key."""

    model_config = ConfigDict(extra="ignore")

    provider: ProviderName
    label: str = Field(min_length=1, max_length=80)
    api_key: str = Field(min_length=8, max_length=512)


class ApiKeyRecord(BaseModel):
    """Internal API key record including secret value for connector calls."""

    model_config = ConfigDict(extra="ignore")

    id: int
    provider: ProviderName
    label: str
    api_key: str
    is_active: bool
    status: KeyStatus
    last_error: str
    cooldown_until: str
    success_count: int
    error_count: int
    last_used_at: str
    created_at: str


class ApiKeyPublic(BaseModel):
    """Masked API key record safe to expose to the Web UI."""

    model_config = ConfigDict(extra="ignore")

    id: int
    provider: ProviderName
    label: str
    api_key_masked: str
    is_active: bool
    status: KeyStatus
    last_error: str
    cooldown_until: str
    success_count: int
    error_count: int
    last_used_at: str
    created_at: str


class ApiKeyToggleRequest(BaseModel):
    """Request payload to enable or disable an API key."""

    model_config = ConfigDict(extra="ignore")

    is_active: bool


class VisionExtractedItem(BaseModel):
    """Single invoice line item returned by a Vision AI provider."""

    model_config = ConfigDict(extra="ignore")

    ten_hang_hoa_don: str
    so_lo: str
    han_dung: str
    don_vi_hoa_don: str
    so_luong: float
    don_gia: float
    thanh_tien_truoc_thue: float = 0.0
    vat_percent: float
    tien_thue: float = 0.0
    thanh_tien_sau_vat: float
    loai_hang: str
    ten_san_pham_chuan: str
    ten_viet_tat: str
    so_dang_ky_goi_y: str
    don_vi_tinh_nho_nhat: str
    so_luong_dvt_nho_nhat_trong_1_dvt_hd: float
    don_vi_chuyen_doi: str
    so_luong_chuyen_doi: str
    nuoc_san_xuat: str
    hang_san_xuat: str
    lieu_dung: str
    hoat_chat_chinh: str
    ham_luong: str
    duong_dung: str
    dang_dong_goi: str
    dang_bao_che: str


class VisionInvoiceExtraction(BaseModel):
    """Structured invoice payload returned by Vision AI."""

    model_config = ConfigDict(extra="ignore")

    supplier_name: str
    invoice_number: str
    invoice_date: str
    invoice_total_after_vat: float
    items: list[VisionExtractedItem]


class MedcommExportRow(BaseModel):
    """All 23 columns of MauNhapDanhMucSanPham.xlsx Sheet 1."""

    model_config = ConfigDict(extra="ignore")

    loai_hang: str
    ma_duoc_quoc_gia: str
    ma_san_pham: str
    ma_barcode: str
    ten_san_pham: str
    ten_viet_tat: str
    so_dang_ky: str
    ten_nhom_san_pham: str
    don_vi_tinh_nho_nhat: str
    gia_dang_ky: float | None
    gia_ban: float | None
    don_vi_chuyen_doi: str
    so_luong_chuyen_doi_tuong_duong: str
    don_gia_quy_doi: str
    nuoc_san_xuat: str
    hang_san_xuat: str
    lieu_dung: str
    hoat_chat_chinh: str
    ham_luong_nong_do: str
    duong_dung: str
    dang_dong_goi: str
    dang_bao_che: str
    mo_ta: str


class DavCatalogEntry(BaseModel):
    """Drug reference record imported from DAV or Medcomm catalog."""

    model_config = ConfigDict(extra="ignore")

    id: int
    so_dang_ky: str
    so_dang_ky_cu: str = ""
    ma_duoc_quoc_gia: str
    ten_thuoc: str
    ten_thuoc_norm: str
    hoat_chat: str
    ham_luong: str
    dang_bao_che: str
    quy_cach_dong_goi: str
    hang_san_xuat: str
    nuoc_san_xuat: str
    don_vi_tinh: str
    gia_ke_khai: float | None
    source_file: str
    updated_at: str


class DavImportResult(BaseModel):
    """Summary returned after importing a DAV or Medcomm catalog file."""

    model_config = ConfigDict(extra="ignore")

    imported_count: int
    skipped_count: int
    source_file: str


class DavSyncRequest(BaseModel):
    """Request payload for syncing drug records from dichvucong.dav.gov.vn."""

    model_config = ConfigDict(extra="ignore")

    queries: list[str]
    max_pages_per_query: int = Field(ge=1, le=20)


class DavSyncResult(BaseModel):
    """Summary returned after syncing drug records from dichvucong.dav.gov.vn."""

    model_config = ConfigDict(extra="ignore")

    fetched_count: int
    upserted_count: int
    total_catalog_count: int
    queries_run: list[str]


class ApprovedProductRecord(BaseModel):
    """Tier-1 approved product cached in SQLite."""

    model_config = ConfigDict(extra="ignore")

    id: int
    invoice_name_norm: str
    invoice_name_raw: str
    default_invoice_unit: str
    units_per_invoice_unit: float
    medcomm: MedcommExportRow
    approved_count: int
    updated_at: str


class InvoiceItemRecord(BaseModel):
    """Persisted invoice line item combining invoice audit fields and Medcomm fields."""

    model_config = ConfigDict(extra="ignore")

    id: int
    invoice_id: int
    line_no: int
    invoice_name: str
    lot_number: str
    expiry_date: str
    invoice_unit: str
    quantity: float
    unit_price: float
    pre_tax_amount: float
    vat_percent: float
    vat_amount: float
    line_total: float
    computed_line_total: float
    math_mismatch: bool
    units_per_invoice_unit: float
    cost_per_smallest_unit: float
    profit_percent: float
    match_tier: MatchTier
    row_color: RowColor
    validation_errors: list[str]
    medcomm: MedcommExportRow


class InvoiceItemUpdateRequest(BaseModel):
    """Editable fields sent from the review grid when the user modifies a row."""

    model_config = ConfigDict(extra="ignore")

    invoice_name: str
    lot_number: str
    expiry_date: str
    invoice_unit: str
    quantity: float
    unit_price: float
    pre_tax_amount: float
    vat_percent: float
    vat_amount: float
    line_total: float
    units_per_invoice_unit: float
    profit_percent: float
    recalculate_price: bool
    medcomm: MedcommExportRow


class InvoiceRecord(BaseModel):
    """Persisted invoice header plus all its line items."""

    model_config = ConfigDict(extra="ignore")

    id: int
    batch_id: str
    supplier_name: str
    invoice_number: str
    invoice_date: str
    image_filename: str
    image_rotation: int
    ocr_subtotal: float
    ocr_vat_amount: float
    ocr_total_amount: float
    computed_total_amount: float
    total_mismatch: bool
    provider_used: str
    api_key_label: str
    status: InvoiceStatus
    created_at: str
    items: list[InvoiceItemRecord]


class DavEnrichResponse(BaseModel):
    """Response returned after auto-filling DAV registration fields on an invoice."""

    model_config = ConfigDict(extra="ignore")

    matched_count: int
    invoice: InvoiceRecord


class InvoiceSummaryRecord(BaseModel):
    """Lightweight invoice summary for the History view."""

    model_config = ConfigDict(extra="ignore")

    id: int
    batch_id: str
    supplier_name: str
    invoice_number: str
    invoice_date: str
    image_filename: str
    ocr_total_amount: float
    computed_total_amount: float
    total_mismatch: bool
    provider_used: str
    api_key_label: str
    status: InvoiceStatus
    item_count: int
    created_at: str


class BatchExportRequest(BaseModel):
    """Request to export selected invoices or a whole batch into Medcomm Excel."""

    model_config = ConfigDict(extra="ignore")

    invoice_ids: list[int]
    save_to_cache: bool


class BatchProfitApplyRequest(BaseModel):
    """Request to recalculate suggested prices across all items in an invoice list."""

    model_config = ConfigDict(extra="ignore")

    invoice_ids: list[int]
    profit_percent: float = Field(ge=0.0, le=500.0)


class BatchUploadResponse(BaseModel):
    """Response returned after scanning one or more invoice images."""

    model_config = ConfigDict(extra="ignore")

    batch_id: str
    invoices: list[InvoiceRecord]


class CatalogStatsResponse(BaseModel):
    """Counts of cached Tier-1 products, Tier-2 DAV rows, and stored invoices."""

    model_config = ConfigDict(extra="ignore")

    approved_products_count: int
    dav_catalog_count: int
    invoices_count: int
    invoice_items_count: int
