"""SQLite persistence layer for settings, API keys, catalogs, and invoice history."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from app.models import (
    ApiKeyPublic,
    ApiKeyRecord,
    ApprovedProductRecord,
    DavCatalogEntry,
    InvoiceItemRecord,
    InvoiceRecord,
    InvoiceSummaryRecord,
    KeyStatus,
    MatchTier,
    MedcommExportRow,
    ProviderName,
    RegistrationPriceSource,
    RowColor,
    SettingsData,
)
from app.services.medcomm_rules import (
    DEFAULT_PRODUCT_GROUP,
    canonicalize_product_group,
    generate_unique_product_code,
    normalize_fuzzy_key,
    validate_medcomm_row,
)
from app.services.dav_matching import (
    extract_meaningful_tokens,
    pick_best_dav_candidate,
    score_dav_candidate,
)


DEFAULT_SETTINGS: dict[str, str] = {
    "default_profit_percent": "25.0",
    "price_rounding_step": "500",
    "default_dosage_rule": "HDSD",
    "registration_price_source": "invoice_unit_price",
    "gemini_model": "gemini-2.5-flash",
    "groq_model": "meta-llama/llama-4-scout-17b-16e-instruct",
    "openrouter_model": "google/gemini-2.0-flash-exp:free",
}


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def open_db_connection(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection configured with row factory, foreign keys, and tuned WAL settings."""
    conn = sqlite3.connect(str(db_path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA cache_size = -16000")
    return conn


def compact_database(conn: sqlite3.Connection) -> None:
    """Checkpoint WAL and VACUUM SQLite file to reclaim disk space after bulk deletes."""
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.execute("VACUUM")
    conn.execute("PRAGMA optimize")


def init_database(conn: sqlite3.Connection) -> None:
    """Create tables and seed default settings when absent."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS api_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            label TEXT NOT NULL,
            api_key TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'active',
            last_error TEXT NOT NULL DEFAULT '',
            cooldown_until TEXT NOT NULL DEFAULT '',
            success_count INTEGER NOT NULL DEFAULT 0,
            error_count INTEGER NOT NULL DEFAULT 0,
            last_used_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS approved_products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            invoice_name_norm TEXT NOT NULL UNIQUE,
            invoice_name_raw TEXT NOT NULL,
            default_invoice_unit TEXT NOT NULL,
            units_per_invoice_unit REAL NOT NULL,
            medcomm_json TEXT NOT NULL,
            approved_count INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS dav_catalog (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            so_dang_ky TEXT NOT NULL DEFAULT '',
            so_dang_ky_cu TEXT NOT NULL DEFAULT '',
            ma_duoc_quoc_gia TEXT NOT NULL DEFAULT '',
            ten_thuoc TEXT NOT NULL,
            ten_thuoc_norm TEXT NOT NULL,
            hoat_chat TEXT NOT NULL DEFAULT '',
            ham_luong TEXT NOT NULL DEFAULT '',
            dang_bao_che TEXT NOT NULL DEFAULT '',
            quy_cach_dong_goi TEXT NOT NULL DEFAULT '',
            hang_san_xuat TEXT NOT NULL DEFAULT '',
            nuoc_san_xuat TEXT NOT NULL DEFAULT '',
            don_vi_tinh TEXT NOT NULL DEFAULT '',
            gia_ke_khai REAL,
            source_file TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_dav_sdk ON dav_catalog (so_dang_ky);
        CREATE INDEX IF NOT EXISTS idx_dav_mdqg ON dav_catalog (ma_duoc_quoc_gia);
        CREATE INDEX IF NOT EXISTS idx_dav_ten_norm ON dav_catalog (ten_thuoc_norm);

        CREATE TABLE IF NOT EXISTS invoices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL,
            supplier_name TEXT NOT NULL DEFAULT '',
            invoice_number TEXT NOT NULL DEFAULT '',
            invoice_date TEXT NOT NULL DEFAULT '',
            image_filename TEXT NOT NULL,
            image_rotation INTEGER NOT NULL DEFAULT 0,
            ocr_subtotal REAL NOT NULL DEFAULT 0,
            ocr_vat_amount REAL NOT NULL DEFAULT 0,
            ocr_total_amount REAL NOT NULL DEFAULT 0,
            computed_total_amount REAL NOT NULL DEFAULT 0,
            total_mismatch INTEGER NOT NULL DEFAULT 0,
            provider_used TEXT NOT NULL DEFAULT '',
            api_key_label TEXT NOT NULL DEFAULT '',
            raw_ocr_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'draft',
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_invoices_batch ON invoices (batch_id);

        CREATE TABLE IF NOT EXISTS invoice_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
            line_no INTEGER NOT NULL,
            invoice_name TEXT NOT NULL,
            lot_number TEXT NOT NULL DEFAULT '',
            expiry_date TEXT NOT NULL DEFAULT '',
            invoice_unit TEXT NOT NULL DEFAULT '',
            quantity REAL NOT NULL DEFAULT 0,
            unit_price REAL NOT NULL DEFAULT 0,
            pre_tax_amount REAL NOT NULL DEFAULT 0,
            vat_percent REAL NOT NULL DEFAULT 0,
            vat_amount REAL NOT NULL DEFAULT 0,
            line_total REAL NOT NULL DEFAULT 0,
            computed_line_total REAL NOT NULL DEFAULT 0,
            math_mismatch INTEGER NOT NULL DEFAULT 0,
            units_per_invoice_unit REAL NOT NULL DEFAULT 1,
            cost_per_smallest_unit REAL NOT NULL DEFAULT 0,
            profit_percent REAL NOT NULL DEFAULT 25,
            match_tier TEXT NOT NULL DEFAULT 'tier3_ai',
            row_color TEXT NOT NULL DEFAULT 'yellow',
            validation_errors_json TEXT NOT NULL DEFAULT '[]',
            medcomm_json TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_invoice_items_invoice_id ON invoice_items (invoice_id);
        """
    )
    for key, value in DEFAULT_SETTINGS.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (key, value),
        )
    existing_cols = {
        str(col_row["name"])
        for col_row in conn.execute("PRAGMA table_info(invoice_items)").fetchall()
    }
    if "pre_tax_amount" not in existing_cols:
        conn.execute("ALTER TABLE invoice_items ADD COLUMN pre_tax_amount REAL NOT NULL DEFAULT 0")
    if "vat_amount" not in existing_cols:
        conn.execute("ALTER TABLE invoice_items ADD COLUMN vat_amount REAL NOT NULL DEFAULT 0")
    dav_cols = {
        str(col_row["name"])
        for col_row in conn.execute("PRAGMA table_info(dav_catalog)").fetchall()
    }
    if "so_dang_ky_cu" not in dav_cols:
        conn.execute("ALTER TABLE dav_catalog ADD COLUMN so_dang_ky_cu TEXT NOT NULL DEFAULT ''")
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_dav_sdk_cu ON dav_catalog (so_dang_ky_cu);
        CREATE INDEX IF NOT EXISTS idx_dav_sdk_upper ON dav_catalog (UPPER(so_dang_ky));
        CREATE INDEX IF NOT EXISTS idx_dav_sdk_cu_upper ON dav_catalog (UPPER(so_dang_ky_cu));
        CREATE INDEX IF NOT EXISTS idx_dav_hang_lower ON dav_catalog (LOWER(hang_san_xuat));
        CREATE INDEX IF NOT EXISTS idx_dav_source ON dav_catalog (source_file);
        PRAGMA optimize;
        """
    )
    _backfill_medcomm_defaults(conn)
    conn.commit()


def _backfill_medcomm_defaults(conn: sqlite3.Connection) -> None:
    """Ensure legacy DB rows have unique ma_san_pham, default product group, and gia_dang_ky >= 0."""
    item_rows = conn.execute("SELECT id, medcomm_json FROM invoice_items").fetchall()
    used_codes: set[str] = set()
    for row in item_rows:
        medcomm = MedcommExportRow.model_validate_json(row["medcomm_json"])
        code = medcomm.ma_san_pham.strip().upper()
        if code:
            used_codes.add(code)

    for row in item_rows:
        medcomm = MedcommExportRow.model_validate_json(row["medcomm_json"])
        changed = False
        if not medcomm.ma_san_pham.strip():
            medcomm.ma_san_pham = generate_unique_product_code(used_codes)
            changed = True
        norm_group = canonicalize_product_group(medcomm.ten_nhom_san_pham)
        if medcomm.ten_nhom_san_pham != norm_group:
            medcomm.ten_nhom_san_pham = norm_group
            changed = True
        if medcomm.gia_dang_ky is None:
            medcomm.gia_dang_ky = 0.0
            changed = True
        if changed:
            errors = validate_medcomm_row(medcomm)
            conn.execute(
                "UPDATE invoice_items SET medcomm_json = ?, validation_errors_json = ? WHERE id = ?",
                (medcomm.model_dump_json(), json.dumps(errors, ensure_ascii=False), int(row["id"])),
            )

    cached_rows = conn.execute("SELECT id, medcomm_json FROM approved_products").fetchall()
    for row in cached_rows:
        medcomm = MedcommExportRow.model_validate_json(row["medcomm_json"])
        changed = False
        if not medcomm.ma_san_pham.strip():
            medcomm.ma_san_pham = generate_unique_product_code(used_codes)
            changed = True
        norm_group = canonicalize_product_group(medcomm.ten_nhom_san_pham)
        if medcomm.ten_nhom_san_pham != norm_group:
            medcomm.ten_nhom_san_pham = norm_group
            changed = True
        if medcomm.gia_dang_ky is None:
            medcomm.gia_dang_ky = 0.0
            changed = True
        if changed:
            conn.execute(
                "UPDATE approved_products SET medcomm_json = ? WHERE id = ?",
                (medcomm.model_dump_json(), int(row["id"])),
            )


def get_settings(conn: sqlite3.Connection) -> SettingsData:
    """Load persisted settings merged with defaults for missing keys."""
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    mapping: dict[str, str] = dict(DEFAULT_SETTINGS)
    for row in rows:
        mapping[str(row["key"])] = str(row["value"])
    raw_source = mapping["registration_price_source"]
    reg_source: RegistrationPriceSource = (
        raw_source
        if raw_source in ("invoice_unit_price", "cost_per_unit", "dav_or_zero")
        else "invoice_unit_price"
    )
    return SettingsData(
        default_profit_percent=float(mapping["default_profit_percent"]),
        price_rounding_step=int(mapping["price_rounding_step"]),
        default_dosage_rule=mapping["default_dosage_rule"],
        registration_price_source=reg_source,
        gemini_model=mapping["gemini_model"],
        groq_model=mapping["groq_model"],
        openrouter_model=mapping["openrouter_model"],
    )


def save_settings(conn: sqlite3.Connection, payload: SettingsData) -> SettingsData:
    """Persist settings values and return the stored SettingsData."""
    entries: list[tuple[str, str]] = [
        ("default_profit_percent", str(payload.default_profit_percent)),
        ("price_rounding_step", str(payload.price_rounding_step)),
        ("default_dosage_rule", payload.default_dosage_rule.strip()),
        ("registration_price_source", payload.registration_price_source),
        ("gemini_model", payload.gemini_model.strip()),
        ("groq_model", payload.groq_model.strip()),
        ("openrouter_model", payload.openrouter_model.strip()),
    ]
    conn.executemany(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        entries,
    )
    conn.commit()
    return get_settings(conn)


def mask_api_key(raw_key: str) -> str:
    """Mask an API key for safe display in the UI."""
    stripped = raw_key.strip()
    if len(stripped) <= 10:
        return "*" * len(stripped)
    return f"{stripped[:6]}...{stripped[-4:]}"


def _row_to_api_key_record(row: sqlite3.Row) -> ApiKeyRecord:
    provider_val: ProviderName = row["provider"]
    status_val: KeyStatus = row["status"]
    return ApiKeyRecord(
        id=int(row["id"]),
        provider=provider_val,
        label=str(row["label"]),
        api_key=str(row["api_key"]),
        is_active=bool(row["is_active"]),
        status=status_val,
        last_error=str(row["last_error"]),
        cooldown_until=str(row["cooldown_until"]),
        success_count=int(row["success_count"]),
        error_count=int(row["error_count"]),
        last_used_at=str(row["last_used_at"]),
        created_at=str(row["created_at"]),
    )


def to_public_api_key(record: ApiKeyRecord) -> ApiKeyPublic:
    """Convert an internal ApiKeyRecord to a masked ApiKeyPublic."""
    return ApiKeyPublic(
        id=record.id,
        provider=record.provider,
        label=record.label,
        api_key_masked=mask_api_key(record.api_key),
        is_active=record.is_active,
        status=record.status,
        last_error=record.last_error,
        cooldown_until=record.cooldown_until,
        success_count=record.success_count,
        error_count=record.error_count,
        last_used_at=record.last_used_at,
        created_at=record.created_at,
    )


def list_api_keys(conn: sqlite3.Connection) -> list[ApiKeyRecord]:
    """Return all configured API keys ordered by provider and creation id."""
    rows = conn.execute(
        "SELECT * FROM api_keys ORDER BY CASE provider "
        "WHEN 'gemini' THEN 1 WHEN 'groq' THEN 2 WHEN 'openrouter' THEN 3 ELSE 4 END, id ASC"
    ).fetchall()
    return [_row_to_api_key_record(row) for row in rows]


def add_api_key(
    conn: sqlite3.Connection,
    provider: ProviderName,
    label: str,
    api_key: str,
) -> ApiKeyRecord:
    """Insert a new API key record and return it."""
    now = utc_now_iso()
    cursor = conn.execute(
        """
        INSERT INTO api_keys (provider, label, api_key, is_active, status, created_at)
        VALUES (?, ?, ?, 1, 'active', ?)
        """,
        (provider, label.strip(), api_key.strip(), now),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM api_keys WHERE id = ?", (cursor.lastrowid,)).fetchone()
    if row is None:
        raise RuntimeError("Failed to load newly inserted API key record.")
    return _row_to_api_key_record(row)


def update_api_key_active(
    conn: sqlite3.Connection,
    key_id: int,
    is_active: bool,
) -> ApiKeyRecord:
    """Toggle active flag of an API key and reset cooldown when re-enabled."""
    status_clause = "active" if is_active else "invalid"
    existing = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()
    if existing is None:
        raise KeyError(f"API key with id={key_id} does not exist.")
    new_status = "active" if is_active else str(existing["status"])
    new_cooldown = "" if is_active else str(existing["cooldown_until"])
    conn.execute(
        "UPDATE api_keys SET is_active = ?, status = ?, cooldown_until = ?, last_error = ? WHERE id = ?",
        (1 if is_active else 0, new_status, new_cooldown, "" if is_active else str(existing["last_error"]), key_id),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()
    if updated is None:
        raise RuntimeError(f"API key with id={key_id} disappeared after update.")
    _ = status_clause
    return _row_to_api_key_record(updated)


def reset_api_key_status(conn: sqlite3.Connection, key_id: int) -> ApiKeyRecord:
    """Reset status and cooldown of an API key back to active."""
    row = conn.execute("SELECT id FROM api_keys WHERE id = ?", (key_id,)).fetchone()
    if row is None:
        raise KeyError(f"API key with id={key_id} does not exist.")
    conn.execute(
        "UPDATE api_keys SET status = 'active', cooldown_until = '', last_error = '', is_active = 1 WHERE id = ?",
        (key_id,),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()
    if updated is None:
        raise RuntimeError(f"API key with id={key_id} disappeared after reset.")
    return _row_to_api_key_record(updated)


def delete_api_key(conn: sqlite3.Connection, key_id: int) -> None:
    """Delete an API key by id."""
    cursor = conn.execute("DELETE FROM api_keys WHERE id = ?", (key_id,))
    conn.commit()
    if cursor.rowcount == 0:
        raise KeyError(f"API key with id={key_id} does not exist.")


def record_api_key_success(conn: sqlite3.Connection, key_id: int) -> None:
    """Update usage counters and active status after a successful Vision API call."""
    now = utc_now_iso()
    conn.execute(
        """
        UPDATE api_keys
        SET status = 'active',
            cooldown_until = '',
            last_error = '',
            success_count = success_count + 1,
            last_used_at = ?
        WHERE id = ?
        """,
        (now, key_id),
    )
    conn.commit()


def record_api_key_failure(
    conn: sqlite3.Connection,
    key_id: int,
    status: KeyStatus,
    error_message: str,
    cooldown_until: str,
) -> None:
    """Update key failure state, error message, and optional cooldown."""
    now = utc_now_iso()
    conn.execute(
        """
        UPDATE api_keys
        SET status = ?,
            last_error = ?,
            cooldown_until = ?,
            error_count = error_count + 1,
            last_used_at = ?
        WHERE id = ?
        """,
        (status, error_message[:500], cooldown_until, now, key_id),
    )
    conn.commit()


def find_approved_product(
    conn: sqlite3.Connection,
    invoice_name_norm: str,
) -> ApprovedProductRecord | None:
    """Look up a previously approved product in the Tier-1 cache by normalized name."""
    row = conn.execute(
        "SELECT * FROM approved_products WHERE invoice_name_norm = ?",
        (invoice_name_norm,),
    ).fetchone()
    if row is None:
        return None
    return ApprovedProductRecord(
        id=int(row["id"]),
        invoice_name_norm=str(row["invoice_name_norm"]),
        invoice_name_raw=str(row["invoice_name_raw"]),
        default_invoice_unit=str(row["default_invoice_unit"]),
        units_per_invoice_unit=float(row["units_per_invoice_unit"]),
        medcomm=MedcommExportRow.model_validate_json(str(row["medcomm_json"])),
        approved_count=int(row["approved_count"]),
        updated_at=str(row["updated_at"]),
    )


def upsert_approved_product(
    conn: sqlite3.Connection,
    invoice_name_norm: str,
    invoice_name_raw: str,
    default_invoice_unit: str,
    units_per_invoice_unit: float,
    medcomm: MedcommExportRow,
) -> None:
    """Insert or update a Tier-1 cached product after user approval/export."""
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO approved_products (
            invoice_name_norm, invoice_name_raw, default_invoice_unit,
            units_per_invoice_unit, medcomm_json, approved_count, updated_at
        )
        VALUES (?, ?, ?, ?, ?, 1, ?)
        ON CONFLICT(invoice_name_norm) DO UPDATE SET
            invoice_name_raw = excluded.invoice_name_raw,
            default_invoice_unit = excluded.default_invoice_unit,
            units_per_invoice_unit = excluded.units_per_invoice_unit,
            medcomm_json = excluded.medcomm_json,
            approved_count = approved_products.approved_count + 1,
            updated_at = excluded.updated_at
        """,
        (
            invoice_name_norm,
            invoice_name_raw,
            default_invoice_unit,
            units_per_invoice_unit,
            medcomm.model_dump_json(),
            now,
        ),
    )
    conn.commit()


def _row_to_dav_entry(row: sqlite3.Row) -> DavCatalogEntry:
    return DavCatalogEntry(
        id=int(row["id"]),
        so_dang_ky=str(row["so_dang_ky"]),
        so_dang_ky_cu=str(row["so_dang_ky_cu"]),
        ma_duoc_quoc_gia=str(row["ma_duoc_quoc_gia"]),
        ten_thuoc=str(row["ten_thuoc"]),
        ten_thuoc_norm=str(row["ten_thuoc_norm"]),
        hoat_chat=str(row["hoat_chat"]),
        ham_luong=str(row["ham_luong"]),
        dang_bao_che=str(row["dang_bao_che"]),
        quy_cach_dong_goi=str(row["quy_cach_dong_goi"]),
        hang_san_xuat=str(row["hang_san_xuat"]),
        nuoc_san_xuat=str(row["nuoc_san_xuat"]),
        don_vi_tinh=str(row["don_vi_tinh"]),
        gia_ke_khai=float(row["gia_ke_khai"]) if row["gia_ke_khai"] is not None else None,
        source_file=str(row["source_file"]),
        updated_at=str(row["updated_at"]),
    )


def get_dav_entry_by_id(conn: sqlite3.Connection, dav_id: int) -> DavCatalogEntry:
    """Load a single DAV catalog record by id."""
    row = conn.execute("SELECT * FROM dav_catalog WHERE id = ?", (dav_id,)).fetchone()
    if row is None:
        raise KeyError(f"DAV entry id={dav_id} not found.")
    return _row_to_dav_entry(row)


def list_dav_catalog_entries(conn: sqlite3.Connection, limit: int) -> list[DavCatalogEntry]:
    """List persisted DAV catalog entries ordered by id ascending."""
    rows = conn.execute("SELECT * FROM dav_catalog ORDER BY id ASC LIMIT ?", (limit,)).fetchall()
    return [_row_to_dav_entry(row) for row in rows]


def replace_dav_catalog_for_source(
    conn: sqlite3.Connection,
    entries: list[DavCatalogEntry],
    source_file: str,
) -> int:
    """Replace existing catalog rows from the same source file and bulk insert new ones."""
    conn.execute("DELETE FROM dav_catalog WHERE source_file = ?", (source_file,))
    rows = [
        (
            item.so_dang_ky,
            item.so_dang_ky_cu,
            item.ma_duoc_quoc_gia,
            item.ten_thuoc,
            item.ten_thuoc_norm,
            item.hoat_chat,
            item.ham_luong,
            item.dang_bao_che,
            item.quy_cach_dong_goi,
            item.hang_san_xuat,
            item.nuoc_san_xuat,
            item.don_vi_tinh,
            item.gia_ke_khai,
            item.source_file,
            item.updated_at,
        )
        for item in entries
    ]
    conn.executemany(
        """
        INSERT INTO dav_catalog (
            so_dang_ky, so_dang_ky_cu, ma_duoc_quoc_gia, ten_thuoc, ten_thuoc_norm,
            hoat_chat, ham_luong, dang_bao_che, quy_cach_dong_goi,
            hang_san_xuat, nuoc_san_xuat, don_vi_tinh, gia_ke_khai,
            source_file, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.execute("PRAGMA optimize")
    return len(rows)


def clear_dav_catalog(conn: sqlite3.Connection) -> int:
    """Delete all records from dav_catalog and compact the SQLite database."""
    count_row = conn.execute("SELECT COUNT(*) FROM dav_catalog").fetchone()
    deleted_count = int(count_row[0]) if count_row is not None else 0
    conn.execute("DELETE FROM dav_catalog")
    conn.commit()
    compact_database(conn)
    return deleted_count


def upsert_dav_catalog_entries(
    conn: sqlite3.Connection,
    entries: list[DavCatalogEntry],
) -> int:
    """Batch-upsert DAV catalog entries in one transaction without duplicating records."""
    if not entries:
        return 0

    existing_rows = conn.execute(
        "SELECT id, UPPER(so_dang_ky) AS sdk_u, ten_thuoc_norm, LOWER(hang_san_xuat) AS mfg_l FROM dav_catalog"
    ).fetchall()
    by_sdk_name: dict[tuple[str, str], int] = {}
    by_name_mfg: dict[tuple[str, str], int] = {}
    for row in existing_rows:
        row_id = int(row["id"])
        sdk_u = str(row["sdk_u"])
        name_norm = str(row["ten_thuoc_norm"])
        mfg_l = str(row["mfg_l"])
        if sdk_u and name_norm:
            by_sdk_name[(sdk_u, name_norm)] = row_id
        if name_norm:
            by_name_mfg[(name_norm, mfg_l)] = row_id

    updates: list[tuple[object, ...]] = []
    inserts: list[tuple[object, ...]] = []
    seen_batch: set[tuple[str, str, str]] = set()

    for item in entries:
        sdk_u = item.so_dang_ky.strip().upper()
        mfg_l = item.hang_san_xuat.strip().lower()
        batch_key = (sdk_u, item.ten_thuoc_norm, mfg_l)
        if batch_key in seen_batch:
            continue
        seen_batch.add(batch_key)

        existing_id = by_sdk_name.get((sdk_u, item.ten_thuoc_norm)) if sdk_u else None
        if existing_id is None and item.ten_thuoc_norm:
            existing_id = by_name_mfg.get((item.ten_thuoc_norm, mfg_l))

        if existing_id is not None:
            updates.append(
                (
                    item.so_dang_ky,
                    item.so_dang_ky,
                    item.so_dang_ky_cu,
                    item.so_dang_ky_cu,
                    item.ma_duoc_quoc_gia,
                    item.ma_duoc_quoc_gia,
                    item.hoat_chat,
                    item.hoat_chat,
                    item.ham_luong,
                    item.ham_luong,
                    item.dang_bao_che,
                    item.dang_bao_che,
                    item.quy_cach_dong_goi,
                    item.quy_cach_dong_goi,
                    item.hang_san_xuat,
                    item.hang_san_xuat,
                    item.nuoc_san_xuat,
                    item.nuoc_san_xuat,
                    item.source_file,
                    item.updated_at,
                    existing_id,
                )
            )
        else:
            inserts.append(
                (
                    item.so_dang_ky,
                    item.so_dang_ky_cu,
                    item.ma_duoc_quoc_gia,
                    item.ten_thuoc,
                    item.ten_thuoc_norm,
                    item.hoat_chat,
                    item.ham_luong,
                    item.dang_bao_che,
                    item.quy_cach_dong_goi,
                    item.hang_san_xuat,
                    item.nuoc_san_xuat,
                    item.don_vi_tinh,
                    item.gia_ke_khai,
                    item.source_file,
                    item.updated_at,
                )
            )

    if updates:
        conn.executemany(
            """
            UPDATE dav_catalog
            SET so_dang_ky = CASE WHEN ? != '' THEN ? ELSE so_dang_ky END,
                so_dang_ky_cu = CASE WHEN ? != '' THEN ? ELSE so_dang_ky_cu END,
                ma_duoc_quoc_gia = CASE WHEN ? != '' THEN ? ELSE ma_duoc_quoc_gia END,
                hoat_chat = CASE WHEN ? != '' THEN ? ELSE hoat_chat END,
                ham_luong = CASE WHEN ? != '' THEN ? ELSE ham_luong END,
                dang_bao_che = CASE WHEN ? != '' THEN ? ELSE dang_bao_che END,
                quy_cach_dong_goi = CASE WHEN ? != '' THEN ? ELSE quy_cach_dong_goi END,
                hang_san_xuat = CASE WHEN ? != '' THEN ? ELSE hang_san_xuat END,
                nuoc_san_xuat = CASE WHEN ? != '' THEN ? ELSE nuoc_san_xuat END,
                source_file = ?,
                updated_at = ?
            WHERE id = ?
            """,
            updates,
        )
    if inserts:
        conn.executemany(
            """
            INSERT INTO dav_catalog (
                so_dang_ky, so_dang_ky_cu, ma_duoc_quoc_gia, ten_thuoc, ten_thuoc_norm,
                hoat_chat, ham_luong, dang_bao_che, quy_cach_dong_goi,
                hang_san_xuat, nuoc_san_xuat, don_vi_tinh, gia_ke_khai,
                source_file, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            inserts,
        )
    conn.commit()
    conn.execute("PRAGMA optimize")
    return len(updates) + len(inserts)


def _query_local_dav_candidates(
    conn: sqlite3.Connection,
    so_dang_ky: str,
    query_text: str,
    limit: int,
    allow_raw_fallback: bool,
) -> list[DavCatalogEntry]:
    results: list[DavCatalogEntry] = []
    seen_ids: set[int] = set()

    clean_sdk = so_dang_ky.strip()
    if clean_sdk:
        sdk_rows = conn.execute(
            "SELECT * FROM dav_catalog WHERE UPPER(so_dang_ky) = UPPER(?) OR UPPER(so_dang_ky_cu) = UPPER(?) LIMIT ?",
            (clean_sdk, clean_sdk, limit),
        ).fetchall()
        for row in sdk_rows:
            entry = _row_to_dav_entry(row)
            if entry.id not in seen_ids:
                seen_ids.add(entry.id)
                results.append(entry)

    tokens = extract_meaningful_tokens(query_text)
    if not tokens and allow_raw_fallback:
        tokens = [tok for tok in normalize_fuzzy_key(query_text).split() if len(tok) >= 2]
    if tokens:
        clauses: list[str] = []
        params: list[object] = []
        for tok in tokens[:5]:
            clauses.append("(ten_thuoc_norm LIKE ? OR LOWER(hoat_chat) LIKE ?)")
            pattern = f"%{tok}%"
            params.extend([pattern, pattern])
        sql = f"SELECT * FROM dav_catalog WHERE {' OR '.join(clauses)} LIMIT 250"
        candidate_rows = conn.execute(sql, params).fetchall()
        for row in candidate_rows:
            entry = _row_to_dav_entry(row)
            if entry.id not in seen_ids:
                seen_ids.add(entry.id)
                results.append(entry)

    return results


def search_dav_catalog(
    conn: sqlite3.Connection,
    so_dang_ky: str,
    name_norm: str,
    limit: int,
) -> list[DavCatalogEntry]:
    """Search DAV/Medcomm catalog by registration number or normalized drug name."""
    candidates = _query_local_dav_candidates(
        conn=conn,
        so_dang_ky=so_dang_ky,
        query_text=name_norm,
        limit=limit,
        allow_raw_fallback=True,
    )
    if not candidates:
        return []
    scored = [
        (
            score_dav_candidate(
                entry=entry,
                so_dang_ky=so_dang_ky,
                product_name=name_norm,
                active_ingredient="",
                strength="",
                manufacturer="",
            ),
            entry,
        )
        for entry in candidates
    ]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [entry for _, entry in scored[:limit]]


def find_best_dav_match(
    conn: sqlite3.Connection,
    so_dang_ky: str,
    product_name: str,
    active_ingredient: str,
    strength: str,
    manufacturer: str,
) -> DavCatalogEntry | None:
    """Find the best matching local DAV catalog entry using drug name, active ingredient, strength, and maker."""
    candidates = _query_local_dav_candidates(
        conn=conn,
        so_dang_ky=so_dang_ky,
        query_text=f"{product_name} {active_ingredient}",
        limit=50,
        allow_raw_fallback=False,
    )
    if not candidates:
        return None
    return pick_best_dav_candidate(
        candidates=candidates,
        so_dang_ky=so_dang_ky,
        product_name=product_name,
        active_ingredient=active_ingredient,
        strength=strength,
        manufacturer=manufacturer,
        min_score=55,
    )


def _row_to_invoice_item(row: sqlite3.Row) -> InvoiceItemRecord:
    match_tier_val: MatchTier = row["match_tier"]
    row_color_val: RowColor = row["row_color"]
    validation_errors_raw = json.loads(str(row["validation_errors_json"]))
    validation_errors = [str(item) for item in validation_errors_raw]
    return InvoiceItemRecord(
        id=int(row["id"]),
        invoice_id=int(row["invoice_id"]),
        line_no=int(row["line_no"]),
        invoice_name=str(row["invoice_name"]),
        lot_number=str(row["lot_number"]),
        expiry_date=str(row["expiry_date"]),
        invoice_unit=str(row["invoice_unit"]),
        quantity=float(row["quantity"]),
        unit_price=float(row["unit_price"]),
        pre_tax_amount=float(row["pre_tax_amount"]),
        vat_percent=float(row["vat_percent"]),
        vat_amount=float(row["vat_amount"]),
        line_total=float(row["line_total"]),
        computed_line_total=float(row["computed_line_total"]),
        math_mismatch=bool(row["math_mismatch"]),
        units_per_invoice_unit=float(row["units_per_invoice_unit"]),
        cost_per_smallest_unit=float(row["cost_per_smallest_unit"]),
        profit_percent=float(row["profit_percent"]),
        match_tier=match_tier_val,
        row_color=row_color_val,
        validation_errors=validation_errors,
        medcomm=MedcommExportRow.model_validate_json(str(row["medcomm_json"])),
    )


def insert_invoice_with_items(
    conn: sqlite3.Connection,
    batch_id: str,
    supplier_name: str,
    invoice_number: str,
    invoice_date: str,
    image_filename: str,
    image_rotation: int,
    ocr_subtotal: float,
    ocr_vat_amount: float,
    ocr_total_amount: float,
    computed_total_amount: float,
    total_mismatch: bool,
    provider_used: str,
    api_key_label: str,
    raw_ocr_json: str,
    items: list[InvoiceItemRecord],
) -> InvoiceRecord:
    """Persist a scanned invoice and all of its enriched line items."""
    now = utc_now_iso()
    cursor = conn.execute(
        """
        INSERT INTO invoices (
            batch_id, supplier_name, invoice_number, invoice_date,
            image_filename, image_rotation, ocr_subtotal, ocr_vat_amount,
            ocr_total_amount, computed_total_amount, total_mismatch,
            provider_used, api_key_label, raw_ocr_json, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?)
        """,
        (
            batch_id,
            supplier_name,
            invoice_number,
            invoice_date,
            image_filename,
            image_rotation,
            ocr_subtotal,
            ocr_vat_amount,
            ocr_total_amount,
            computed_total_amount,
            1 if total_mismatch else 0,
            provider_used,
            api_key_label,
            raw_ocr_json,
            now,
        ),
    )
    invoice_id = int(cursor.lastrowid)
    for item in items:
        conn.execute(
            """
            INSERT INTO invoice_items (
                invoice_id, line_no, invoice_name, lot_number, expiry_date,
                invoice_unit, quantity, unit_price, pre_tax_amount, vat_percent,
                vat_amount, line_total, computed_line_total, math_mismatch,
                units_per_invoice_unit, cost_per_smallest_unit, profit_percent,
                match_tier, row_color, validation_errors_json, medcomm_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                invoice_id,
                item.line_no,
                item.invoice_name,
                item.lot_number,
                item.expiry_date,
                item.invoice_unit,
                item.quantity,
                item.unit_price,
                item.pre_tax_amount,
                item.vat_percent,
                item.vat_amount,
                item.line_total,
                item.computed_line_total,
                1 if item.math_mismatch else 0,
                item.units_per_invoice_unit,
                item.cost_per_smallest_unit,
                item.profit_percent,
                item.match_tier,
                item.row_color,
                json.dumps(item.validation_errors, ensure_ascii=False),
                item.medcomm.model_dump_json(),
            ),
        )
    conn.commit()
    return get_invoice_by_id(conn, invoice_id)


def get_invoice_by_id(conn: sqlite3.Connection, invoice_id: int) -> InvoiceRecord:
    """Load an invoice and its ordered line items by id."""
    row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if row is None:
        raise KeyError(f"Invoice with id={invoice_id} does not exist.")
    item_rows = conn.execute(
        "SELECT * FROM invoice_items WHERE invoice_id = ? ORDER BY line_no ASC, id ASC",
        (invoice_id,),
    ).fetchall()
    return InvoiceRecord(
        id=int(row["id"]),
        batch_id=str(row["batch_id"]),
        supplier_name=str(row["supplier_name"]),
        invoice_number=str(row["invoice_number"]),
        invoice_date=str(row["invoice_date"]),
        image_filename=str(row["image_filename"]),
        image_rotation=int(row["image_rotation"]),
        ocr_subtotal=float(row["ocr_subtotal"]),
        ocr_vat_amount=float(row["ocr_vat_amount"]),
        ocr_total_amount=float(row["ocr_total_amount"]),
        computed_total_amount=float(row["computed_total_amount"]),
        total_mismatch=bool(row["total_mismatch"]),
        provider_used=str(row["provider_used"]),
        api_key_label=str(row["api_key_label"]),
        status=row["status"],
        created_at=str(row["created_at"]),
        items=[_row_to_invoice_item(item_row) for item_row in item_rows],
    )


def get_invoices_by_ids(conn: sqlite3.Connection, invoice_ids: list[int]) -> list[InvoiceRecord]:
    """Load multiple invoices preserving the requested id order."""
    return [get_invoice_by_id(conn, inv_id) for inv_id in invoice_ids]


def list_invoice_summaries(conn: sqlite3.Connection, limit: int) -> list[InvoiceSummaryRecord]:
    """List recent invoices with item counts for the History view."""
    rows = conn.execute(
        """
        SELECT i.*, COUNT(ii.id) AS item_count
        FROM invoices i
        LEFT JOIN invoice_items ii ON ii.invoice_id = i.id
        GROUP BY i.id
        ORDER BY i.id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [
        InvoiceSummaryRecord(
            id=int(row["id"]),
            batch_id=str(row["batch_id"]),
            supplier_name=str(row["supplier_name"]),
            invoice_number=str(row["invoice_number"]),
            invoice_date=str(row["invoice_date"]),
            image_filename=str(row["image_filename"]),
            ocr_total_amount=float(row["ocr_total_amount"]),
            computed_total_amount=float(row["computed_total_amount"]),
            total_mismatch=bool(row["total_mismatch"]),
            provider_used=str(row["provider_used"]),
            api_key_label=str(row["api_key_label"]),
            status=row["status"],
            item_count=int(row["item_count"]),
            created_at=str(row["created_at"]),
        )
        for row in rows
    ]


def get_invoice_item_by_id(conn: sqlite3.Connection, item_id: int) -> InvoiceItemRecord:
    """Load a single invoice item by id."""
    row = conn.execute("SELECT * FROM invoice_items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise KeyError(f"Invoice item with id={item_id} does not exist.")
    return _row_to_invoice_item(row)


def update_invoice_item_record(conn: sqlite3.Connection, item: InvoiceItemRecord) -> InvoiceItemRecord:
    """Persist updated fields on an invoice item and recompute its parent invoice totals."""
    conn.execute(
        """
        UPDATE invoice_items
        SET invoice_name = ?,
            lot_number = ?,
            expiry_date = ?,
            invoice_unit = ?,
            quantity = ?,
            unit_price = ?,
            pre_tax_amount = ?,
            vat_percent = ?,
            vat_amount = ?,
            line_total = ?,
            computed_line_total = ?,
            math_mismatch = ?,
            units_per_invoice_unit = ?,
            cost_per_smallest_unit = ?,
            profit_percent = ?,
            match_tier = ?,
            row_color = ?,
            validation_errors_json = ?,
            medcomm_json = ?
        WHERE id = ?
        """,
        (
            item.invoice_name,
            item.lot_number,
            item.expiry_date,
            item.invoice_unit,
            item.quantity,
            item.unit_price,
            item.pre_tax_amount,
            item.vat_percent,
            item.vat_amount,
            item.line_total,
            item.computed_line_total,
            1 if item.math_mismatch else 0,
            item.units_per_invoice_unit,
            item.cost_per_smallest_unit,
            item.profit_percent,
            item.match_tier,
            item.row_color,
            json.dumps(item.validation_errors, ensure_ascii=False),
            item.medcomm.model_dump_json(),
            item.id,
        ),
    )
    sum_row = conn.execute(
        "SELECT COALESCE(SUM(line_total), 0) AS sum_total FROM invoice_items WHERE invoice_id = ?",
        (item.invoice_id,),
    ).fetchone()
    inv_row = conn.execute(
        "SELECT ocr_total_amount FROM invoices WHERE id = ?",
        (item.invoice_id,),
    ).fetchone()
    if sum_row is not None and inv_row is not None:
        computed_total = round(float(sum_row["sum_total"]), 2)
        ocr_total = float(inv_row["ocr_total_amount"])
        tolerance = max(500.0, ocr_total * 0.01)
        total_mismatch = ocr_total > 0 and abs(computed_total - ocr_total) > tolerance
        conn.execute(
            "UPDATE invoices SET computed_total_amount = ?, total_mismatch = ? WHERE id = ?",
            (computed_total, 1 if total_mismatch else 0, item.invoice_id),
        )
    conn.commit()
    return get_invoice_item_by_id(conn, item.id)


def insert_blank_invoice_item(
    conn: sqlite3.Connection,
    invoice_id: int,
    default_profit_percent: float,
    default_dosage_rule: str,
) -> InvoiceItemRecord:
    """Append a blank editable item row to an existing invoice."""
    inv_row = conn.execute("SELECT id FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if inv_row is None:
        raise KeyError(f"Invoice with id={invoice_id} does not exist.")
    max_line_row = conn.execute(
        "SELECT COALESCE(MAX(line_no), 0) AS max_line FROM invoice_items WHERE invoice_id = ?",
        (invoice_id,),
    ).fetchone()
    next_line = int(max_line_row["max_line"]) + 1 if max_line_row is not None else 1
    existing_rows = conn.execute(
        "SELECT medcomm_json FROM invoice_items WHERE invoice_id = ?",
        (invoice_id,),
    ).fetchall()
    used_codes = {
        str(json.loads(r["medcomm_json"]).get("ma_san_pham", "")).strip()
        for r in existing_rows
    }
    blank_medcomm = MedcommExportRow(
        loai_hang="Dược phẩm",
        ma_duoc_quoc_gia="",
        ma_san_pham=generate_unique_product_code(used_codes),
        ma_barcode="",
        ten_san_pham="",
        ten_viet_tat="",
        so_dang_ky="",
        ten_nhom_san_pham=DEFAULT_PRODUCT_GROUP,
        don_vi_tinh_nho_nhat="Viên",
        gia_dang_ky=0.0,
        gia_ban=None,
        don_vi_chuyen_doi="",
        so_luong_chuyen_doi_tuong_duong="",
        don_gia_quy_doi="",
        nuoc_san_xuat="",
        hang_san_xuat="",
        lieu_dung=default_dosage_rule,
        hoat_chat_chinh="",
        ham_luong_nong_do="",
        duong_dung="",
        dang_dong_goi="",
        dang_bao_che="",
        mo_ta="",
    )
    cursor = conn.execute(
        """
        INSERT INTO invoice_items (
            invoice_id, line_no, invoice_name, lot_number, expiry_date,
            invoice_unit, quantity, unit_price, vat_percent, line_total,
            computed_line_total, math_mismatch, units_per_invoice_unit,
            cost_per_smallest_unit, profit_percent, match_tier, row_color,
            validation_errors_json, medcomm_json
        ) VALUES (?, ?, '', '', '', 'Hộp', 1, 0, 0, 0, 0, 1, 1, 0, ?, 'manual', 'red', '["Thiếu Tên sản phẩm (*)."]', ?)
        """,
        (invoice_id, next_line, default_profit_percent, blank_medcomm.model_dump_json()),
    )
    conn.commit()
    return get_invoice_item_by_id(conn, int(cursor.lastrowid))


def delete_invoice_item_record(conn: sqlite3.Connection, item_id: int) -> int:
    """Delete an invoice item and recompute its parent invoice total."""
    row = conn.execute("SELECT invoice_id FROM invoice_items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise KeyError(f"Invoice item with id={item_id} does not exist.")
    invoice_id = int(row["invoice_id"])
    conn.execute("DELETE FROM invoice_items WHERE id = ?", (item_id,))
    sum_row = conn.execute(
        "SELECT COALESCE(SUM(line_total), 0) AS sum_total FROM invoice_items WHERE invoice_id = ?",
        (invoice_id,),
    ).fetchone()
    inv_row = conn.execute(
        "SELECT ocr_total_amount FROM invoices WHERE id = ?",
        (invoice_id,),
    ).fetchone()
    if sum_row is not None and inv_row is not None:
        computed_total = round(float(sum_row["sum_total"]), 2)
        ocr_total = float(inv_row["ocr_total_amount"])
        tolerance = max(500.0, ocr_total * 0.01)
        total_mismatch = ocr_total > 0 and abs(computed_total - ocr_total) > tolerance
        conn.execute(
            "UPDATE invoices SET computed_total_amount = ?, total_mismatch = ? WHERE id = ?",
            (computed_total, 1 if total_mismatch else 0, invoice_id),
        )
    conn.commit()
    return invoice_id


def update_invoice_rotation(conn: sqlite3.Connection, invoice_id: int, rotation_degrees: int) -> None:
    """Persist cumulative image rotation in degrees (0, 90, 180, 270)."""
    conn.execute(
        "UPDATE invoices SET image_rotation = ? WHERE id = ?",
        (rotation_degrees % 360, invoice_id),
    )
    conn.commit()


def mark_invoices_exported(conn: sqlite3.Connection, invoice_ids: list[int]) -> None:
    """Mark specified invoices as exported."""
    if not invoice_ids:
        return
    placeholders = ",".join("?" for _ in invoice_ids)
    conn.execute(
        f"UPDATE invoices SET status = 'exported' WHERE id IN ({placeholders})",
        invoice_ids,
    )
    conn.commit()


def delete_invoice_record(conn: sqlite3.Connection, invoice_id: int) -> str:
    """Delete an invoice (and cascaded items) and return its image filename if no longer referenced."""
    row = conn.execute("SELECT image_filename FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if row is None:
        raise KeyError(f"Invoice with id={invoice_id} does not exist.")
    image_filename = str(row["image_filename"])
    conn.execute("DELETE FROM invoices WHERE id = ?", (invoice_id,))
    conn.commit()
    if not image_filename:
        return ""
    still_used = conn.execute(
        "SELECT 1 FROM invoices WHERE image_filename = ? LIMIT 1",
        (image_filename,),
    ).fetchone()
    return "" if still_used is not None else image_filename


def delete_all_invoices(conn: sqlite3.Connection) -> tuple[int, list[str]]:
    """Delete all stored invoices, compact the database, and return deleted image filenames."""
    rows = conn.execute("SELECT DISTINCT image_filename FROM invoices WHERE image_filename != ''").fetchall()
    filenames = [str(row["image_filename"]) for row in rows]
    count_row = conn.execute("SELECT COUNT(*) FROM invoices").fetchone()
    deleted_count = int(count_row[0]) if count_row is not None else 0
    conn.execute("DELETE FROM invoices")
    conn.commit()
    compact_database(conn)
    return deleted_count, filenames


def get_catalog_stats(conn: sqlite3.Connection) -> tuple[int, int, int, int]:
    """Return counts of (approved_products, dav_catalog, invoices, invoice_items)."""
    approved_count = int(conn.execute("SELECT COUNT(*) FROM approved_products").fetchone()[0])
    dav_count = int(conn.execute("SELECT COUNT(*) FROM dav_catalog").fetchone()[0])
    inv_count = int(conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0])
    item_count = int(conn.execute("SELECT COUNT(*) FROM invoice_items").fetchone()[0])
    return approved_count, dav_count, inv_count, item_count
