"use strict";

const state = {
  categories: ["Dược phẩm", "Vật tư y tế", "Sản phẩm khác"],
  productGroups: ["Nhóm sản phẩm mặc định", "Kiểm soát đặc biệt"],
  units: [],
  queuedFiles: [],
  invoices: [],
  activeInvoiceId: null,
  rightMode: "invoice",
  filterColor: "all",
  zoomPercent: 100,
  imageCacheBust: Date.now(),
  davModalItemId: null,
  detailModalItemId: null,
};

function $(id) {
  return document.getElementById(id);
}

function showToast(message, variant = "info") {
  const container = $("toast-container");
  const el = document.createElement("div");
  const cls =
    variant === "error"
      ? "toast-error"
      : variant === "warn"
      ? "toast-warn"
      : variant === "success"
      ? "toast-success"
      : "";
  el.className = `toast ${cls}`.trim();
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 5000);
}

function formatMoney(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "0";
  return Math.round(Number(val)).toLocaleString("vi-VN");
}

function escapeHtml(text) {
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function apiFetch(url, options = {}) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const rawText = await response.text();
    let detail = rawText || `HTTP ${response.status}`;
    try {
      const errJson = JSON.parse(rawText);
      detail = errJson.detail || JSON.stringify(errJson);
    } catch {
      // Response body is plain text or HTML; keep rawText as detail.
    }
    throw new Error(detail);
  }
  return response;
}

async function loadMetaAndStats() {
  const res = await apiFetch("/api/meta");
  const data = await res.json();
  state.categories = data.categories || state.categories;
  state.productGroups = data.product_groups || state.productGroups;
  state.units = data.units || [];
  const davCount = data.stats.dav_catalog_count || 0;
  $("dav-count-label").textContent = davCount > 0 ? `(Hiện có ${davCount.toLocaleString("vi-VN")} thuốc trong máy)` : "";

  const datalist = $("medcomm-units-datalist");
  datalist.innerHTML = state.units.map((u) => `<option value="${escapeHtml(u)}"></option>`).join("");
}

async function loadKeys() {
  const res = await apiFetch("/api/keys");
  const keys = await res.json();
  const activeCount = keys.filter((k) => k.is_active && k.status !== "invalid").length;
  $("keys-summary-label").textContent = keys.length > 0 ? `${activeCount}/${keys.length} key đang bật` : "Chưa cài (dùng OCR nội bộ)";
  renderKeysTable(keys);
}

function updateSettingsPreview() {
  const profit = Number($("set-profit").value);
  const step = Math.max(1, parseInt($("set-rounding").value, 10) || 500);
  const regSource = $("set-reg-price-source").value || "invoice_unit_price";
  const dosage = $("set-dosage").value.trim();

  document.querySelectorAll(".preset-chip").forEach((btn) => {
    const targetId = btn.dataset.presetTarget;
    const val = btn.dataset.presetVal;
    const cur = $(targetId) ? String($(targetId).value).trim() : "";
    const isMatch =
      targetId === "set-dosage" ? cur === val : Number.isFinite(Number(cur)) && Number(cur) === Number(val);
    btn.classList.toggle("active", isMatch);
  });

  const regLine = $("formula-reg-price-line");
  if (regSource === "invoice_unit_price") {
    regLine.innerHTML = "<strong>Giá đăng ký</strong> = Cột Đơn giá (Unit price) trên hóa đơn";
  } else if (regSource === "cost_per_unit") {
    regLine.innerHTML = "<strong>Giá đăng ký</strong> = Giá vốn 1 ĐVT nhỏ nhất (đã chia quy đổi + VAT)";
  } else {
    regLine.innerHTML = "<strong>Giá đăng ký</strong> = Giá kê khai trong danh mục Bộ Y tế (không có để 0)";
  }

  // Realistic worked example: 1 box (100 pills), unit_price = 65,714, VAT 5% -> line_total = 69,000
  const exUnitPrice = 65714;
  const exCost = 690;
  const safeProfit = Number.isFinite(profit) && profit >= 0 ? profit : 0;
  const rawSale = exCost * (1 + safeProfit / 100);
  const roundedSale = Math.max(step, Math.floor((rawSale + step / 2) / step) * step);
  const exRegPrice =
    regSource === "invoice_unit_price" ? exUnitPrice : regSource === "cost_per_unit" ? exCost : 0;

  $("pricing-preview-box").innerHTML = `
    <div><strong>Ví dụ tính thử:</strong> Nhập 1 Hộp (100 viên), Đơn giá <code>65.714 đ</code>, VAT <code>5%</code> (Thành tiền <code>69.000 đ</code>):</div>
    <div>
      &bull; Giá vốn 1 viên: <strong>${formatMoney(exCost)} đ</strong>
      &nbsp;|&nbsp; Giá đăng ký: <strong>${formatMoney(exRegPrice)} đ</strong>
      &nbsp;|&nbsp; Giá bán (*) gợi ý: <strong>${formatMoney(roundedSale)} đ/viên</strong>
      &nbsp;|&nbsp; Đơn giá quy đổi (Vỉ 10 - Hộp 100): <strong>${formatMoney(roundedSale * 10)} - ${formatMoney(roundedSale * 100)} đ</strong>
    </div>
    ${dosage ? `<div>&bull; Liều dùng điền sẵn: <strong>${escapeHtml(dosage)}</strong></div>` : ""}
  `;
}

async function loadSettings() {
  const res = await apiFetch("/api/settings");
  const s = await res.json();
  $("set-profit").value = s.default_profit_percent;
  $("set-rounding").value = s.price_rounding_step;
  $("set-reg-price-source").value = s.registration_price_source || "invoice_unit_price";
  $("set-dosage").value = s.default_dosage_rule;
  $("set-gemini-model").value = s.gemini_model;
  $("set-groq-model").value = s.groq_model;
  $("set-openrouter-model").value = s.openrouter_model;
  updateSettingsPreview();
}

function switchTab(tabName) {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `tab-${tabName}`);
  });
  if (tabName === "history") {
    loadHistory();
  } else if (tabName === "settings") {
    loadKeys();
    loadSettings();
    loadMetaAndStats();
  }
}

function renderQueuedFiles() {
  const list = $("queued-files-list");
  list.innerHTML = "";
  state.queuedFiles.forEach((file, idx) => {
    const chip = document.createElement("span");
    chip.className = "queue-chip";
    chip.innerHTML = `${escapeHtml(file.name)} <button type="button" title="Bỏ ảnh">&times;</button>`;
    chip.querySelector("button").addEventListener("click", () => {
      state.queuedFiles.splice(idx, 1);
      renderQueuedFiles();
    });
    list.appendChild(chip);
  });
  const hasQueue = state.queuedFiles.length > 0;
  $("queue-bar").classList.toggle("hidden", !hasQueue);
  $("btn-scan-batch").disabled = !hasQueue;
}

function enqueueFiles(fileList) {
  let added = 0;
  for (const file of fileList) {
    if (file.type.startsWith("image/") || /\.(png|jpe?g|webp|bmp)$/i.test(file.name)) {
      state.queuedFiles.push(file);
      added += 1;
    }
  }
  if (added > 0) {
    renderQueuedFiles();
  }
}

async function scanQueuedBatch() {
  if (state.queuedFiles.length === 0) return;
  const btn = $("btn-scan-batch");
  btn.disabled = true;
  btn.textContent = "Đang đọc ảnh...";
  try {
    const form = new FormData();
    state.queuedFiles.forEach((f) => form.append("files", f, f.name || "pasted_invoice.png"));
    const res = await apiFetch("/api/invoices/scan", { method: "POST", body: form });
    const data = await res.json();
    state.invoices = data.invoices;
    state.activeInvoiceId = state.invoices.length > 0 ? state.invoices[0].id : null;
    state.queuedFiles = [];
    state.zoomPercent = 100;
    state.imageCacheBust = Date.now();
    renderQueuedFiles();
    renderWorkspace();
    loadMetaAndStats();
    const autoRotatedCount = state.invoices.filter((inv) => inv.image_rotation && inv.image_rotation % 360 !== 0).length;
    const rotateNote = autoRotatedCount > 0 ? ` (đã tự xoay thẳng ${autoRotatedCount} ảnh)` : "";
    showToast(`Đã đọc ${state.invoices.length} hóa đơn${rotateNote}.`, "success");
  } catch (err) {
    showToast(`Lỗi đọc hóa đơn: ${err.message}`, "error");
  } finally {
    btn.disabled = state.queuedFiles.length === 0;
    btn.textContent = "Đọc hóa đơn";
  }
}

function getMedcommStatusColor(item) {
  if (item.validation_errors && item.validation_errors.length > 0) return "red";
  if (item.match_tier === "tier1_cache" || item.match_tier === "manual") return "green";
  return "yellow";
}

function getVisibleItems() {
  const active = state.invoices.find((i) => i.id === state.activeInvoiceId);
  if (!active) return [];
  const rows = [];
  for (const item of active.items) {
    if (
      state.rightMode === "medcomm" &&
      state.filterColor !== "all" &&
      getMedcommStatusColor(item) !== state.filterColor
    ) {
      continue;
    }
    rows.push({ invoice: active, item });
  }
  return rows;
}

function updateBatchCounters() {
  let all = 0;
  let green = 0;
  let yellow = 0;
  let red = 0;
  const active = state.invoices.find((i) => i.id === state.activeInvoiceId);
  if (active) {
    for (const item of active.items) {
      all += 1;
      const color = getMedcommStatusColor(item);
      if (color === "green") green += 1;
      else if (color === "yellow") yellow += 1;
      else red += 1;
    }
  }
  $("cnt-all").textContent = all;
  $("cnt-green").textContent = green;
  $("cnt-yellow").textContent = yellow;
  $("cnt-red").textContent = red;
}

function renderWorkspace() {
  const hasInvoices = state.invoices.length > 0;
  $("workspace-empty").classList.toggle("hidden", hasInvoices);
  $("split-pane").classList.toggle("hidden", !hasInvoices);
  if (!hasInvoices) return;

  if (!state.invoices.some((i) => i.id === state.activeInvoiceId)) {
    state.activeInvoiceId = state.invoices[0].id;
  }

  $("mode-invoice").classList.toggle("active", state.rightMode === "invoice");
  $("mode-medcomm").classList.toggle("active", state.rightMode === "medcomm");
  $("medcomm-batch-controls").classList.toggle("hidden", state.rightMode !== "medcomm");
  $("medcomm-filter-bar").classList.toggle("hidden", state.rightMode !== "medcomm");

  updateBatchCounters();
  renderInvoiceTabs();
  renderLeftViewer();
  renderReviewGrid();
}

function renderInvoiceTabs() {
  const container = $("invoice-tabs");
  container.innerHTML = "";
  if (state.invoices.length <= 1) return;
  state.invoices.forEach((inv, idx) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `invoice-tab-btn ${inv.id === state.activeInvoiceId ? "active" : ""}`;
    btn.textContent = inv.invoice_number ? `HĐ ${inv.invoice_number}` : `Ảnh ${idx + 1}`;
    btn.addEventListener("click", () => {
      state.activeInvoiceId = inv.id;
      state.zoomPercent = 100;
      renderWorkspace();
    });
    container.appendChild(btn);
  });
}

function renderLeftViewer() {
  const active = state.invoices.find((i) => i.id === state.activeInvoiceId);
  if (!active) return;

  const img = $("invoice-preview-img");
  img.src = `/api/invoices/${active.id}/image?t=${state.imageCacheBust}`;
  img.style.transform = `scale(${state.zoomPercent / 100})`;
  $("zoom-label").textContent = `${state.zoomPercent}%`;

  const auditBox = $("invoice-audit-box");
  auditBox.className = `audit-footer ${active.total_mismatch ? "audit-error" : ""}`;
  const diffBadge = active.total_mismatch
    ? `<span class="status-badge badge-red">Lệch tổng</span>`
    : `<span class="status-badge badge-green">Khớp tổng</span>`;
  auditBox.innerHTML = `
    <div class="audit-row">
      <span><strong>Đơn vị:</strong> ${escapeHtml(active.supplier_name || "Chưa rõ")}</span>
      ${diffBadge}
    </div>
    <div class="audit-row">
      <span><strong>Tổng trên ảnh:</strong> ${formatMoney(active.ocr_total_amount)} đ</span>
      <span><strong>Tổng bảng:</strong> ${formatMoney(active.computed_total_amount)} đ</span>
    </div>
  `;
}

function findItemById(itemId) {
  for (const inv of state.invoices) {
    const found = inv.items.find((x) => x.id === itemId);
    if (found) return { invoice: inv, item: found };
  }
  return null;
}

function replaceUpdatedItem(updatedItem) {
  for (const inv of state.invoices) {
    const idx = inv.items.findIndex((x) => x.id === updatedItem.id);
    if (idx !== -1) {
      inv.items[idx] = updatedItem;
      const sumTotal = inv.items.reduce((acc, row) => acc + Number(row.line_total || 0), 0);
      inv.computed_total_amount = Math.round(sumTotal);
      const tol = Math.max(500, inv.ocr_total_amount * 0.01);
      inv.total_mismatch = inv.ocr_total_amount > 0 && Math.abs(inv.computed_total_amount - inv.ocr_total_amount) > tol;
      break;
    }
  }
}

async function saveItemRowFromDom(itemId, tr, recalculatePrice) {
  const found = findItemById(itemId);
  if (!found) return;
  const { item } = found;

  const hasField = (field) => tr.querySelector(`[data-field="${field}"]`) !== null;
  const strVal = (field, fallback) =>
    hasField(field) ? tr.querySelector(`[data-field="${field}"]`).value : fallback;
  const numVal = (field, fallback) => {
    if (!hasField(field)) return fallback;
    const parsed = parseFloat(tr.querySelector(`[data-field="${field}"]`).value);
    return Number.isFinite(parsed) ? parsed : 0;
  };

  const optNumVal = (field, fallback) => {
    if (!hasField(field)) return fallback;
    const raw = tr.querySelector(`[data-field="${field}"]`).value.trim();
    if (!raw) return null;
    const parsed = parseFloat(raw);
    return Number.isFinite(parsed) ? parsed : null;
  };

  const payload = {
    invoice_name: strVal("invoice_name", item.invoice_name),
    lot_number: strVal("lot_number", item.lot_number),
    expiry_date: strVal("expiry_date", item.expiry_date),
    invoice_unit: strVal("invoice_unit", item.invoice_unit),
    quantity: numVal("quantity", item.quantity),
    unit_price: numVal("unit_price", item.unit_price),
    pre_tax_amount: numVal("pre_tax_amount", item.pre_tax_amount),
    vat_percent: numVal("vat_percent", item.vat_percent),
    vat_amount: numVal("vat_amount", item.vat_amount),
    line_total: numVal("line_total", item.line_total),
    units_per_invoice_unit: Math.max(0.01, numVal("units_per_invoice_unit", item.units_per_invoice_unit)),
    profit_percent: numVal("profit_percent", item.profit_percent),
    recalculate_price: recalculatePrice,
    medcomm: {
      loai_hang: strVal("loai_hang", item.medcomm.loai_hang),
      ma_duoc_quoc_gia: strVal("ma_duoc_quoc_gia", item.medcomm.ma_duoc_quoc_gia),
      ma_san_pham: strVal("ma_san_pham", item.medcomm.ma_san_pham),
      ma_barcode: strVal("ma_barcode", item.medcomm.ma_barcode),
      ten_san_pham: strVal("ten_san_pham", item.medcomm.ten_san_pham),
      ten_viet_tat: strVal("ten_viet_tat", item.medcomm.ten_viet_tat),
      so_dang_ky: strVal("so_dang_ky", item.medcomm.so_dang_ky),
      ten_nhom_san_pham: strVal("ten_nhom_san_pham", item.medcomm.ten_nhom_san_pham) || "Nhóm sản phẩm mặc định",
      don_vi_tinh_nho_nhat: strVal("don_vi_tinh_nho_nhat", item.medcomm.don_vi_tinh_nho_nhat),
      gia_dang_ky: optNumVal("gia_dang_ky", item.medcomm.gia_dang_ky),
      gia_ban: optNumVal("gia_ban", item.medcomm.gia_ban),
      don_vi_chuyen_doi: strVal("don_vi_chuyen_doi", item.medcomm.don_vi_chuyen_doi),
      so_luong_chuyen_doi_tuong_duong: strVal(
        "so_luong_chuyen_doi_tuong_duong",
        item.medcomm.so_luong_chuyen_doi_tuong_duong
      ),
      don_gia_quy_doi: strVal("don_gia_quy_doi", item.medcomm.don_gia_quy_doi),
      nuoc_san_xuat: strVal("nuoc_san_xuat", item.medcomm.nuoc_san_xuat),
      hang_san_xuat: strVal("hang_san_xuat", item.medcomm.hang_san_xuat),
      lieu_dung: strVal("lieu_dung", item.medcomm.lieu_dung),
      hoat_chat_chinh: strVal("hoat_chat_chinh", item.medcomm.hoat_chat_chinh),
      ham_luong_nong_do: strVal("ham_luong_nong_do", item.medcomm.ham_luong_nong_do),
      duong_dung: strVal("duong_dung", item.medcomm.duong_dung),
      dang_dong_goi: strVal("dang_dong_goi", item.medcomm.dang_dong_goi),
      dang_bao_che: strVal("dang_bao_che", item.medcomm.dang_bao_che),
      mo_ta: strVal("mo_ta", item.medcomm.mo_ta),
    },
  };

  try {
    const res = await apiFetch(`/api/invoice-items/${itemId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const updated = await res.json();
    replaceUpdatedItem(updated);
    renderWorkspace();
  } catch (err) {
    showToast(`Lỗi lưu dòng: ${err.message}`, "error");
  }
}

function renderReviewGrid() {
  const thead = $("review-thead");
  const tbody = $("review-tbody");
  tbody.innerHTML = "";
  const visible = getVisibleItems();

  if (state.rightMode === "invoice") {
    thead.innerHTML = `
      <tr>
        <th>STT</th>
        <th>Tên hàng hóa, dịch vụ</th>
        <th>Lô</th>
        <th>Hạn dùng</th>
        <th>ĐVT</th>
        <th class="num-col">SL</th>
        <th class="num-col">Đơn giá</th>
        <th class="num-col">Trước thuế</th>
        <th class="num-col">VAT%</th>
        <th class="num-col">Tiền thuế</th>
        <th class="num-col">Thành tiền</th>
        <th></th>
      </tr>
    `;

    visible.forEach(({ invoice, item }, idx) => {
      const tr = document.createElement("tr");
      if (item.math_mismatch) tr.className = "row-red";

      tr.innerHTML = `
        <td class="muted">${idx + 1}</td>
        <td><input class="cell-input name-col" data-field="invoice_name" value="${escapeHtml(item.invoice_name)}" /></td>
        <td><input class="cell-input md" data-field="lot_number" value="${escapeHtml(item.lot_number)}" /></td>
        <td><input class="cell-input md" data-field="expiry_date" value="${escapeHtml(item.expiry_date)}" /></td>
        <td><input class="cell-input" style="width:74px;" data-field="invoice_unit" value="${escapeHtml(item.invoice_unit)}" /></td>
        <td><input type="number" step="any" class="cell-input num-sm" data-field="quantity" value="${item.quantity}" /></td>
        <td><input type="number" step="any" class="cell-input num" data-field="unit_price" value="${item.unit_price}" /></td>
        <td><input type="number" step="any" class="cell-input num" data-field="pre_tax_amount" value="${item.pre_tax_amount}" /></td>
        <td><input type="number" step="any" class="cell-input num-sm" data-field="vat_percent" value="${item.vat_percent}" /></td>
        <td><input type="number" step="any" class="cell-input num" data-field="vat_amount" value="${item.vat_amount}" /></td>
        <td><input type="number" step="any" class="cell-input num ${item.math_mismatch ? "bad" : ""}" title="${item.math_mismatch ? `Tính ra ${formatMoney(item.computed_line_total)} đ` : "Khớp"}" data-field="line_total" value="${item.line_total}" /></td>
        <td><button type="button" class="btn btn-danger-ghost btn-delete-row" title="Xóa dòng">&times;</button></td>
      `;

      bindRowInteractions(tr, invoice, item, new Set(["quantity", "unit_price", "vat_percent", "line_total"]));
      tbody.appendChild(tr);
    });
    return;
  }

  // Mode 2: Full 23 Medcomm Template Columns in Exact Order
  thead.innerHTML = `
    <tr>
      <th>STT</th>
      <th class="num-col" title="Số lượng ĐVT nhỏ nhất trong 1 ĐVT hóa đơn (dùng để chia giá vốn)">Quy đổi nhập</th>
      <th>Loại hàng(*)</th>
      <th>Mã dược quốc gia</th>
      <th>Mã sản phẩm</th>
      <th>Mã barcode</th>
      <th>Tên sản phẩm (*)</th>
      <th>Tên viết tắt (nếu có)</th>
      <th>Số đăng ký (*)</th>
      <th>Tên nhóm sản phẩm</th>
      <th>Đơn vị tính nhỏ nhất (*)</th>
      <th class="num-col">Giá đăng ký</th>
      <th class="num-col">Giá bán (*)</th>
      <th>Đơn vị chuyển đổi</th>
      <th>Số lượng chuyển đổi tương đương</th>
      <th>Đơn giá quy đổi</th>
      <th>Nước sản xuất (*)</th>
      <th>Hãng sản xuất (*)</th>
      <th>Liều dùng (*)</th>
      <th>Hoạt chất chính (*)</th>
      <th>Hàm lượng/ Nồng độ (*)</th>
      <th>Đường dùng (*)</th>
      <th>Dạng đóng gói (*)</th>
      <th>Dạng bào chế</th>
      <th>Mô tả</th>
      <th></th>
    </tr>
  `;

  visible.forEach(({ invoice, item }, idx) => {
    const tr = document.createElement("tr");
    tr.className = `row-${getMedcommStatusColor(item)}`;
    tr.dataset.itemId = String(item.id);
    const m = item.medcomm;

    const tipText = [
      item.math_mismatch ? `Lệch tiền hóa đơn (tính ra ${formatMoney(item.computed_line_total)})` : "",
      ...item.validation_errors,
    ]
      .filter(Boolean)
      .join(" • ");

    const catOptions = state.categories
      .map(
        (c) =>
          `<option value="${escapeHtml(c)}" ${m.loai_hang === c ? "selected" : ""}>${escapeHtml(c)}</option>`
      )
      .join("");
    const currentGroup = (m.ten_nhom_san_pham || "").trim() || "Nhóm sản phẩm mặc định";
    const groupOptions = state.productGroups
      .map(
        (g) =>
          `<option value="${escapeHtml(g)}" ${currentGroup === g ? "selected" : ""}>${escapeHtml(g)}</option>`
      )
      .join("");

    const hasDqg = Boolean((m.ma_duoc_quoc_gia || "").trim());
    const isDrugNoDqg = m.loai_hang === "Dược phẩm" && !hasDqg;
    const isDrugWithDqg = m.loai_hang === "Dược phẩm" && hasDqg;
    const isSupply = m.loai_hang === "Vật tư y tế" || m.loai_hang === "Sản phẩm khác";
    const reqCls = (needed, val) => (needed && !String(val ?? "").trim() ? "missing-req" : "");
    const priceMissing = !m.gia_ban || Number(m.gia_ban) <= 0 ? "missing-req" : "";
    const sdkEmpty = !String(m.so_dang_ky || "").trim();

    tr.innerHTML = `
      <td class="muted" title="${escapeHtml(tipText || "Đạt chuẩn Medcomm")}">${idx + 1}</td>
      <td><input type="number" step="any" class="cell-input num-sm" data-field="units_per_invoice_unit" value="${item.units_per_invoice_unit}" title="Giá vốn: ${formatMoney(item.cost_per_smallest_unit)} đ" /></td>
      <td><select class="cell-select" style="min-width:135px;" data-field="loai_hang">${catOptions}</select></td>
      <td><input class="cell-input md" data-field="ma_duoc_quoc_gia" value="${escapeHtml(m.ma_duoc_quoc_gia)}" placeholder="DQG..." /></td>
      <td><input class="cell-input md ${reqCls(true, m.ma_san_pham)}" data-field="ma_san_pham" value="${escapeHtml(m.ma_san_pham)}" placeholder="Mã SP" /></td>
      <td><input class="cell-input md" data-field="ma_barcode" value="${escapeHtml(m.ma_barcode)}" /></td>
      <td><input class="cell-input name-col ${reqCls(isDrugNoDqg || isSupply, m.ten_san_pham)}" data-field="ten_san_pham" value="${escapeHtml(m.ten_san_pham)}" /></td>
      <td><input class="cell-input md" data-field="ten_viet_tat" value="${escapeHtml(m.ten_viet_tat)}" /></td>
      <td>
        <div class="sdk-cell-wrap">
          <input class="cell-input md ${reqCls(isDrugNoDqg, m.so_dang_ky)}" data-field="so_dang_ky" value="${escapeHtml(m.so_dang_ky)}" placeholder="Số ĐK" />
          ${sdkEmpty ? `<button type="button" class="btn btn-secondary btn-sm sdk-pick-btn btn-pick-sdk" title="Tra cứu SĐK từ Bộ Y tế">Tìm</button>` : ""}
        </div>
      </td>
      <td><select class="cell-select" style="min-width:190px;" data-field="ten_nhom_san_pham">${groupOptions}</select></td>
      <td><input class="cell-input ${reqCls(isDrugNoDqg || isSupply, m.don_vi_tinh_nho_nhat)}" style="width:96px;" list="medcomm-units-datalist" data-field="don_vi_tinh_nho_nhat" value="${escapeHtml(m.don_vi_tinh_nho_nhat)}" /></td>
      <td><input type="number" step="any" class="cell-input num" data-field="gia_dang_ky" value="${m.gia_dang_ky ?? ""}" /></td>
      <td><input type="number" step="500" class="cell-input num ${priceMissing}" data-field="gia_ban" value="${m.gia_ban ?? ""}" /></td>
      <td><input class="cell-input md" data-field="don_vi_chuyen_doi" value="${escapeHtml(m.don_vi_chuyen_doi)}" placeholder="Vỉ - Hộp" /></td>
      <td><input class="cell-input md" data-field="so_luong_chuyen_doi_tuong_duong" value="${escapeHtml(m.so_luong_chuyen_doi_tuong_duong)}" placeholder="10 - 100" /></td>
      <td><input class="cell-input md" data-field="don_gia_quy_doi" value="${escapeHtml(m.don_gia_quy_doi)}" readonly /></td>
      <td><input class="cell-input md ${reqCls(isDrugNoDqg, m.nuoc_san_xuat)}" data-field="nuoc_san_xuat" value="${escapeHtml(m.nuoc_san_xuat)}" /></td>
      <td><input class="cell-input name-col ${reqCls(isDrugNoDqg, m.hang_san_xuat)}" data-field="hang_san_xuat" value="${escapeHtml(m.hang_san_xuat)}" /></td>
      <td><input class="cell-input md ${reqCls(isDrugNoDqg || isDrugWithDqg, m.lieu_dung)}" data-field="lieu_dung" value="${escapeHtml(m.lieu_dung)}" /></td>
      <td><input class="cell-input name-col ${reqCls(isDrugNoDqg, m.hoat_chat_chinh)}" data-field="hoat_chat_chinh" value="${escapeHtml(m.hoat_chat_chinh)}" /></td>
      <td><input class="cell-input md ${reqCls(isDrugNoDqg, m.ham_luong_nong_do)}" data-field="ham_luong_nong_do" value="${escapeHtml(m.ham_luong_nong_do)}" /></td>
      <td><input class="cell-input md ${reqCls(isDrugNoDqg || isDrugWithDqg, m.duong_dung)}" data-field="duong_dung" value="${escapeHtml(m.duong_dung)}" /></td>
      <td><input class="cell-input name-col ${reqCls(isDrugNoDqg, m.dang_dong_goi)}" data-field="dang_dong_goi" value="${escapeHtml(m.dang_dong_goi)}" /></td>
      <td><input class="cell-input md" data-field="dang_bao_che" value="${escapeHtml(m.dang_bao_che)}" /></td>
      <td><input class="cell-input md" data-field="mo_ta" value="${escapeHtml(m.mo_ta)}" /></td>
      <td style="white-space:nowrap;">
        <button type="button" class="btn btn-secondary btn-sm btn-open-detail">Form</button>
        <button type="button" class="btn btn-danger-ghost btn-delete-row" title="Xóa dòng">&times;</button>
      </td>
    `;

    bindRowInteractions(tr, invoice, item, new Set(["units_per_invoice_unit"]));

    const pickSdkBtn = tr.querySelector(".btn-pick-sdk");
    if (pickSdkBtn) {
      pickSdkBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        openDavSearchModal(item);
      });
    }
    tr.querySelector(".btn-open-detail").addEventListener("click", (e) => {
      e.stopPropagation();
      openDetailModal(item);
    });
    tbody.appendChild(tr);
  });
}

function bindRowInteractions(tr, invoice, item, recalcFields) {
  tr.addEventListener("click", () => {
    if (state.activeInvoiceId !== invoice.id) {
      state.activeInvoiceId = invoice.id;
      renderInvoiceTabs();
      renderLeftViewer();
    }
  });

  tr.querySelectorAll("input, select").forEach((el) => {
    if (el.readOnly) return;
    el.addEventListener("change", () => {
      const field = el.dataset.field;
      saveItemRowFromDom(item.id, tr, recalcFields.has(field));
    });
  });

  const delBtn = tr.querySelector(".btn-delete-row");
  if (delBtn) {
    delBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        const res = await apiFetch(`/api/invoice-items/${item.id}`, { method: "DELETE" });
        const updatedInv = await res.json();
        const invIdx = state.invoices.findIndex((i) => i.id === updatedInv.id);
        if (invIdx !== -1) state.invoices[invIdx] = updatedInv;
        renderWorkspace();
      } catch (err) {
        showToast(`Lỗi xóa dòng: ${err.message}`, "error");
      }
    });
  }
}

async function openDavSearchModal(item) {
  state.davModalItemId = item.id;
  $("dav-search-name").value = item.medcomm.ten_san_pham || item.invoice_name;
  $("dav-search-sdk").value = item.medcomm.so_dang_ky || "";
  $("dav-modal").classList.remove("hidden");
  await runDavSearch();
}

async function runDavSearch() {
  const q = encodeURIComponent($("dav-search-name").value.trim());
  const sdk = encodeURIComponent($("dav-search-sdk").value.trim());
  const res = await apiFetch(`/api/catalog/dav/search?q=${q}&sdk=${sdk}&online=true`);
  const rows = await res.json();
  const tbody = $("dav-search-tbody");
  if (rows.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" class="muted">Không tìm thấy thuốc phù hợp trong danh mục đã nạp.</td></tr>`;
    return;
  }
  tbody.innerHTML = "";
  rows.forEach((entry) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><strong>${escapeHtml(entry.so_dang_ky)}</strong></td>
      <td>${escapeHtml(entry.ma_duoc_quoc_gia)}</td>
      <td>${escapeHtml(entry.ten_thuoc)}</td>
      <td>${escapeHtml(entry.hoat_chat)}</td>
      <td>${escapeHtml(entry.ham_luong)}</td>
      <td>${escapeHtml(entry.hang_san_xuat)} (${escapeHtml(entry.nuoc_san_xuat)})</td>
      <td><button type="button" class="btn btn-primary btn-sm">Chọn</button></td>
    `;
    tr.querySelector("button").addEventListener("click", async () => {
      try {
        const applyRes = await apiFetch(
          `/api/invoice-items/${state.davModalItemId}/apply-dav/${entry.id}`,
          { method: "POST" }
        );
        const updated = await applyRes.json();
        replaceUpdatedItem(updated);
        $("dav-modal").classList.add("hidden");
        renderWorkspace();
        showToast("Đã cập nhật thông tin thuốc từ danh mục.", "success");
      } catch (err) {
        showToast(`Lỗi chọn thuốc: ${err.message}`, "error");
      }
    });
    tbody.appendChild(tr);
  });
}

function openDetailModal(item) {
  state.detailModalItemId = item.id;
  const errBanner = $("detail-modal-errors");
  if (item.validation_errors.length > 0 || item.math_mismatch) {
    errBanner.classList.remove("hidden");
    errBanner.textContent = [
      item.math_mismatch ? "Thành tiền hóa đơn chưa khớp phép tính." : "",
      ...item.validation_errors,
    ]
      .filter(Boolean)
      .join(" | ");
  } else {
    errBanner.classList.add("hidden");
  }

  const m = item.medcomm;
  const fields = [
    ["loai_hang", "Loại hàng (*)", m.loai_hang],
    ["ma_duoc_quoc_gia", "Mã dược quốc gia", m.ma_duoc_quoc_gia],
    ["ma_san_pham", "Mã sản phẩm", m.ma_san_pham],
    ["ma_barcode", "Mã barcode", m.ma_barcode],
    ["ten_san_pham", "Tên sản phẩm (*)", m.ten_san_pham],
    ["ten_viet_tat", "Tên viết tắt", m.ten_viet_tat],
    ["so_dang_ky", "Số đăng ký (*)", m.so_dang_ky],
    ["ten_nhom_san_pham", "Tên nhóm sản phẩm", m.ten_nhom_san_pham],
    ["don_vi_tinh_nho_nhat", "Đơn vị tính nhỏ nhất (*)", m.don_vi_tinh_nho_nhat],
    ["gia_dang_ky", "Giá đăng ký", m.gia_dang_ky ?? ""],
    ["gia_ban", "Giá bán (*)", m.gia_ban ?? ""],
    ["don_vi_chuyen_doi", "Đơn vị chuyển đổi", m.don_vi_chuyen_doi],
    ["so_luong_chuyen_doi_tuong_duong", "SL chuyển đổi tương đương", m.so_luong_chuyen_doi_tuong_duong],
    ["don_gia_quy_doi", "Đơn giá quy đổi", m.don_gia_quy_doi],
    ["nuoc_san_xuat", "Nước sản xuất (*)", m.nuoc_san_xuat],
    ["hang_san_xuat", "Hãng sản xuất (*)", m.hang_san_xuat],
    ["lieu_dung", "Liều dùng (*)", m.lieu_dung],
    ["hoat_chat_chinh", "Hoạt chất chính (*)", m.hoat_chat_chinh],
    ["ham_luong_nong_do", "Hàm lượng/ Nồng độ (*)", m.ham_luong_nong_do],
    ["duong_dung", "Đường dùng (*)", m.duong_dung],
    ["dang_dong_goi", "Dạng đóng gói (*)", m.dang_dong_goi],
    ["dang_bao_che", "Dạng bào chế", m.dang_bao_che],
    ["mo_ta", "Mô tả", m.mo_ta],
  ];

  const form = $("form-detail-item");
  form.innerHTML = fields
    .map(([key, label, value]) => {
      if (key === "loai_hang") {
        const opts = state.categories
          .map((c) => `<option value="${escapeHtml(c)}" ${value === c ? "selected" : ""}>${escapeHtml(c)}</option>`)
          .join("");
        return `<label>${escapeHtml(label)}<select data-mfield="${key}">${opts}</select></label>`;
      }
      if (key === "ten_nhom_san_pham") {
        const selectedGroup = (value || "").trim() || "Nhóm sản phẩm mặc định";
        const opts = state.productGroups
          .map((g) => `<option value="${escapeHtml(g)}" ${selectedGroup === g ? "selected" : ""}>${escapeHtml(g)}</option>`)
          .join("");
        return `<label>${escapeHtml(label)}<select data-mfield="${key}">${opts}</select></label>`;
      }
      if (key === "don_vi_tinh_nho_nhat") {
        return `<label>${escapeHtml(label)}<input list="medcomm-units-datalist" data-mfield="${key}" value="${escapeHtml(value)}" /></label>`;
      }
      return `<label>${escapeHtml(label)}<input data-mfield="${key}" value="${escapeHtml(value)}" /></label>`;
    })
    .join("");

  $("detail-modal").classList.remove("hidden");
}

async function saveDetailModal() {
  const found = findItemById(state.detailModalItemId);
  if (!found) return;
  const { item } = found;
  const form = $("form-detail-item");
  const getVal = (k) => form.querySelector(`[data-mfield="${k}"]`).value.trim();
  const parseOptNum = (k) => {
    const raw = getVal(k);
    if (!raw) return null;
    const n = parseFloat(raw);
    return Number.isFinite(n) ? n : null;
  };

  const payload = {
    invoice_name: item.invoice_name,
    lot_number: item.lot_number,
    expiry_date: item.expiry_date,
    invoice_unit: item.invoice_unit,
    quantity: item.quantity,
    unit_price: item.unit_price,
    pre_tax_amount: item.pre_tax_amount,
    vat_percent: item.vat_percent,
    vat_amount: item.vat_amount,
    line_total: item.line_total,
    units_per_invoice_unit: item.units_per_invoice_unit,
    profit_percent: item.profit_percent,
    recalculate_price: false,
    medcomm: {
      loai_hang: getVal("loai_hang"),
      ma_duoc_quoc_gia: getVal("ma_duoc_quoc_gia"),
      ma_san_pham: getVal("ma_san_pham"),
      ma_barcode: getVal("ma_barcode"),
      ten_san_pham: getVal("ten_san_pham"),
      ten_viet_tat: getVal("ten_viet_tat"),
      so_dang_ky: getVal("so_dang_ky"),
      ten_nhom_san_pham: getVal("ten_nhom_san_pham"),
      don_vi_tinh_nho_nhat: getVal("don_vi_tinh_nho_nhat"),
      gia_dang_ky: parseOptNum("gia_dang_ky"),
      gia_ban: parseOptNum("gia_ban"),
      don_vi_chuyen_doi: getVal("don_vi_chuyen_doi"),
      so_luong_chuyen_doi_tuong_duong: getVal("so_luong_chuyen_doi_tuong_duong"),
      don_gia_quy_doi: getVal("don_gia_quy_doi"),
      nuoc_san_xuat: getVal("nuoc_san_xuat"),
      hang_san_xuat: getVal("hang_san_xuat"),
      lieu_dung: getVal("lieu_dung"),
      hoat_chat_chinh: getVal("hoat_chat_chinh"),
      ham_luong_nong_do: getVal("ham_luong_nong_do"),
      duong_dung: getVal("duong_dung"),
      dang_dong_goi: getVal("dang_dong_goi"),
      dang_bao_che: getVal("dang_bao_che"),
      mo_ta: getVal("mo_ta"),
    },
  };

  try {
    const res = await apiFetch(`/api/invoice-items/${item.id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const updated = await res.json();
    replaceUpdatedItem(updated);
    $("detail-modal").classList.add("hidden");
    renderWorkspace();
    showToast("Đã lưu thay đổi.", "success");
  } catch (err) {
    showToast(`Lỗi lưu: ${err.message}`, "error");
  }
}

function findAllMissingTargets(invoices) {
  const targets = [];
  for (const inv of invoices) {
    inv.items.forEach((item, idx) => {
      const m = item.medcomm;
      const rowNumber = idx + 1;
      const productName = (m.ten_san_pham || item.invoice_name || `Dòng ${rowNumber}`).trim();
      const hasDqg = Boolean((m.ma_duoc_quoc_gia || "").trim());
      const pushIfEmpty = (field, label, val) => {
        if (!String(val ?? "").trim()) {
          targets.push({ invoiceId: inv.id, itemId: item.id, rowNumber, productName, field, label });
        }
      };

      if (m.loai_hang === "Vật tư y tế" || m.loai_hang === "Sản phẩm khác") {
        pushIfEmpty("ten_san_pham", "Tên sản phẩm (*)", m.ten_san_pham);
        pushIfEmpty("don_vi_tinh_nho_nhat", "Đơn vị tính nhỏ nhất (*)", m.don_vi_tinh_nho_nhat);
      } else if (m.loai_hang === "Dược phẩm" && hasDqg) {
        pushIfEmpty("lieu_dung", "Liều dùng (*)", m.lieu_dung);
        pushIfEmpty("duong_dung", "Đường dùng (*)", m.duong_dung);
      } else {
        pushIfEmpty("ten_san_pham", "Tên sản phẩm (*)", m.ten_san_pham);
        pushIfEmpty("so_dang_ky", "Số đăng ký (*)", m.so_dang_ky);
        pushIfEmpty("don_vi_tinh_nho_nhat", "Đơn vị tính nhỏ nhất (*)", m.don_vi_tinh_nho_nhat);
        pushIfEmpty("nuoc_san_xuat", "Nước sản xuất (*)", m.nuoc_san_xuat);
        pushIfEmpty("hang_san_xuat", "Hãng sản xuất (*)", m.hang_san_xuat);
        pushIfEmpty("lieu_dung", "Liều dùng (*)", m.lieu_dung);
        pushIfEmpty("hoat_chat_chinh", "Hoạt chất chính (*)", m.hoat_chat_chinh);
        pushIfEmpty("ham_luong_nong_do", "Hàm lượng/ Nồng độ (*)", m.ham_luong_nong_do);
        pushIfEmpty("duong_dung", "Đường dùng (*)", m.duong_dung);
        pushIfEmpty("dang_dong_goi", "Dạng đóng gói (*)", m.dang_dong_goi);
      }

      if (m.gia_ban === null || m.gia_ban === undefined || Number(m.gia_ban) <= 0) {
        targets.push({ invoiceId: inv.id, itemId: item.id, rowNumber, productName, field: "gia_ban", label: "Giá bán (*)" });
      }
    });
  }
  return targets;
}

function focusMissingTarget(target, resetFilter) {
  state.activeInvoiceId = target.invoiceId;
  state.rightMode = "medcomm";
  if (resetFilter) {
    state.filterColor = "all";
    document.querySelectorAll(".filter-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.color === "all");
    });
  }
  renderWorkspace();
  requestAnimationFrame(() => {
    const row = document.querySelector(`#review-tbody tr[data-item-id="${target.itemId}"]`);
    const fieldEl = row ? row.querySelector(`[data-field="${target.field}"]`) : null;
    if (!fieldEl) return;
    fieldEl.scrollIntoView({ behavior: "smooth", block: "center", inline: "center" });
    fieldEl.focus({ preventScroll: true });
    if (typeof fieldEl.select === "function") {
      fieldEl.select();
    }
    fieldEl.classList.add("focus-missing-pulse");
    setTimeout(() => fieldEl.classList.remove("focus-missing-pulse"), 2200);
  });
}

async function exportMedcommExcel() {
  if (state.invoices.length === 0) return;
  const missing = findAllMissingTargets(state.invoices);

  const saveToCache = $("chk-save-cache").checked;
  try {
    const res = await apiFetch("/api/invoices/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        invoice_ids: state.invoices.map((i) => i.id),
        save_to_cache: saveToCache,
      }),
    });
    const blob = await res.blob();
    const filename = res.headers.get("X-Saved-File") || "MauNhapDanhMucSanPham_Medcomm.xlsx";
    const headerMissing = parseInt(res.headers.get("X-Missing-Cells") || "", 10);
    const missingCount = Number.isFinite(headerMissing) ? headerMissing : missing.length;
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    loadMetaAndStats();
    if (missingCount > 0) {
      showToast(
        `Đã xuất file ${filename} (tô đỏ ${missingCount} ô còn thiếu trong Excel để dễ chỉnh).`,
        "warn"
      );
    } else {
      showToast(`Xuất file thành công: ${filename}`, "success");
    }
  } catch (err) {
    showToast(`Không thể xuất Excel: ${err.message}`, "warn");
  }
}

async function loadHistory() {
  const res = await apiFetch("/api/invoices?limit=100");
  const rows = await res.json();
  const tbody = $("history-tbody");
  tbody.innerHTML = "";
  if (rows.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" class="muted">Chưa có hóa đơn nào được lưu.</td></tr>`;
    return;
  }
  rows.forEach((inv) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${escapeHtml(inv.created_at.replace("T", " ").slice(0, 16))}</td>
      <td><strong>${escapeHtml(inv.supplier_name || "Chưa rõ")}</strong></td>
      <td>${escapeHtml(inv.invoice_number || "—")}</td>
      <td class="num-col">${inv.item_count}</td>
      <td class="num-col">${formatMoney(inv.computed_total_amount)} đ</td>
      <td><span class="status-badge ${inv.status === "exported" ? "badge-green" : "badge-yellow"}">${inv.status === "exported" ? "Đã xuất Excel" : "Bản nháp"}</span></td>
      <td style="white-space:nowrap;">
        <button type="button" class="btn btn-primary btn-sm btn-open-hist">Mở xem</button>
        <button type="button" class="btn btn-danger-ghost btn-sm btn-del-hist" title="Xóa hóa đơn và ảnh">Xóa</button>
      </td>
    `;
    tr.querySelector(".btn-open-hist").addEventListener("click", async () => {
      const invRes = await apiFetch(`/api/invoices/${inv.id}`);
      const fullInv = await invRes.json();
      state.invoices = [fullInv];
      state.activeInvoiceId = fullInv.id;
      state.imageCacheBust = Date.now();
      switchTab("workspace");
      renderWorkspace();
    });
    tr.querySelector(".btn-del-hist").addEventListener("click", async () => {
      if (!confirm(`Xóa hóa đơn "${inv.invoice_number || inv.supplier_name || inv.id}" và ảnh đã tải lên?`)) {
        return;
      }
      try {
        await apiFetch(`/api/invoices/${inv.id}`, { method: "DELETE" });
        state.invoices = state.invoices.filter((x) => x.id !== inv.id);
        if (state.activeInvoiceId === inv.id) {
          state.activeInvoiceId = state.invoices.length > 0 ? state.invoices[0].id : null;
        }
        renderWorkspace();
        await loadHistory();
        loadMetaAndStats();
        showToast("Đã xóa hóa đơn và ảnh.", "success");
      } catch (err) {
        showToast(`Lỗi xóa hóa đơn: ${err.message}`, "error");
      }
    });
    tbody.appendChild(tr);
  });
}

function renderKeysTable(keys) {
  const tbody = $("keys-tbody");
  tbody.innerHTML = "";
  if (keys.length === 0) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">Chưa có API Key nào.</td></tr>`;
    return;
  }
  keys.forEach((k) => {
    const tr = document.createElement("tr");
    const statusBadge =
      k.status === "active" && k.is_active
        ? `<span class="status-badge badge-green">Sẵn sàng</span>`
        : `<span class="status-badge badge-yellow">${escapeHtml(k.is_active ? k.status : "Đã tắt")}</span>`;

    tr.innerHTML = `
      <td><strong>${escapeHtml(k.provider.toUpperCase())}</strong></td>
      <td>${escapeHtml(k.label)}</td>
      <td><code>${escapeHtml(k.api_key_masked)}</code></td>
      <td>${statusBadge}</td>
      <td style="white-space:nowrap;">
        <button type="button" class="btn btn-secondary btn-sm btn-test">Kiểm tra</button>
        <button type="button" class="btn btn-secondary btn-sm btn-toggle">${k.is_active ? "Tắt" : "Bật"}</button>
        <button type="button" class="btn btn-danger-ghost btn-del" title="Xóa">&times;</button>
      </td>
    `;

    tr.querySelector(".btn-test").addEventListener("click", async () => {
      try {
        const res = await apiFetch(`/api/keys/${k.id}/test`, { method: "POST" });
        const data = await res.json();
        showToast(data.message, "success");
        loadKeys();
      } catch (err) {
        showToast(`Kiểm tra key thất bại: ${err.message}`, "error");
        loadKeys();
      }
    });

    tr.querySelector(".btn-toggle").addEventListener("click", async () => {
      await apiFetch(`/api/keys/${k.id}/toggle`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ is_active: !k.is_active }),
      });
      loadKeys();
    });

    tr.querySelector(".btn-del").addEventListener("click", async () => {
      await apiFetch(`/api/keys/${k.id}`, { method: "DELETE" });
      loadKeys();
    });

    tbody.appendChild(tr);
  });
}

function bindEvents() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.rightMode = btn.dataset.mode;
      renderWorkspace();
    });
  });

  $("btn-pick-files-hero").addEventListener("click", () => $("file-input").click());
  $("btn-pick-more").addEventListener("click", () => $("file-input").click());
  $("btn-pick-more-pane").addEventListener("click", () => $("file-input").click());

  $("file-input").addEventListener("change", (e) => {
    enqueueFiles(e.target.files);
    e.target.value = "";
  });

  const dropHero = $("drop-zone-empty");
  dropHero.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropHero.classList.add("drag-over");
  });
  dropHero.addEventListener("dragleave", () => dropHero.classList.remove("drag-over"));
  dropHero.addEventListener("drop", (e) => {
    e.preventDefault();
    dropHero.classList.remove("drag-over");
    enqueueFiles(e.dataTransfer.files);
  });

  document.addEventListener("paste", (e) => {
    if (!e.clipboardData || !e.clipboardData.items) return;
    const files = [];
    for (const item of e.clipboardData.items) {
      if (item.type.startsWith("image/")) {
        const blob = item.getAsFile();
        if (blob) {
          files.push(new File([blob], `zalo_paste_${Date.now()}.png`, { type: blob.type }));
        }
      }
    }
    if (files.length > 0) {
      switchTab("workspace");
      enqueueFiles(files);
    }
  });

  $("btn-clear-queue").addEventListener("click", () => {
    state.queuedFiles = [];
    renderQueuedFiles();
  });
  $("btn-scan-batch").addEventListener("click", scanQueuedBatch);

  document.querySelectorAll(".filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".filter-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.filterColor = btn.dataset.color;
      renderReviewGrid();
      if (state.filterColor === "red") {
        const missing = findAllMissingTargets(state.invoices);
        if (missing.length > 0) {
          focusMissingTarget(missing[0], false);
          showToast(`Dòng ${missing[0].rowNumber} (${missing[0].productName}) còn thiếu ${missing[0].label}.`, "warn");
        }
      }
    });
  });

  $("btn-export-excel").addEventListener("click", exportMedcommExcel);
  $("btn-add-row").addEventListener("click", async () => {
    if (!state.activeInvoiceId) return;
    try {
      const res = await apiFetch(`/api/invoices/${state.activeInvoiceId}/items`, { method: "POST" });
      const updatedInv = await res.json();
      const idx = state.invoices.findIndex((i) => i.id === updatedInv.id);
      if (idx !== -1) state.invoices[idx] = updatedInv;
      renderWorkspace();
    } catch (err) {
      showToast(`Lỗi thêm dòng: ${err.message}`, "error");
    }
  });

  $("btn-zoom-in").addEventListener("click", () => {
    state.zoomPercent = Math.min(250, state.zoomPercent + 20);
    renderLeftViewer();
  });
  $("btn-zoom-out").addEventListener("click", () => {
    state.zoomPercent = Math.max(50, state.zoomPercent - 20);
    renderLeftViewer();
  });

  $("btn-rotate-image").addEventListener("click", async () => {
    if (!state.activeInvoiceId) return;
    await apiFetch(`/api/invoices/${state.activeInvoiceId}/rotate?degrees=90`, { method: "POST" });
    state.imageCacheBust = Date.now();
    renderLeftViewer();
  });

  $("btn-rescan-image").addEventListener("click", async () => {
    if (!state.activeInvoiceId) return;
    const btn = $("btn-rescan-image");
    btn.disabled = true;
    btn.textContent = "Đang đọc...";
    try {
      const res = await apiFetch(`/api/invoices/${state.activeInvoiceId}/rescan`, { method: "POST" });
      const newInv = await res.json();
      const idx = state.invoices.findIndex((i) => i.id === state.activeInvoiceId);
      if (idx !== -1) state.invoices[idx] = newInv;
      state.activeInvoiceId = newInv.id;
      state.imageCacheBust = Date.now();
      renderWorkspace();
      showToast("Đã đọc lại hóa đơn.", "success");
    } catch (err) {
      showToast(`Lỗi đọc lại: ${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Đọc lại";
    }
  });

  $("btn-refresh-history").addEventListener("click", loadHistory);
  $("btn-clear-history").addEventListener("click", async () => {
    if (!confirm("Xóa toàn bộ lịch sử hóa đơn và ảnh trong thư mục uploads?")) {
      return;
    }
    try {
      const res = await apiFetch("/api/invoices", { method: "DELETE" });
      const data = await res.json();
      state.invoices = [];
      state.activeInvoiceId = null;
      renderWorkspace();
      await loadHistory();
      loadMetaAndStats();
      showToast(`Đã xóa ${data.deleted_count} hóa đơn.`, "success");
    } catch (err) {
      showToast(`Lỗi xóa lịch sử: ${err.message}`, "error");
    }
  });

  $("form-add-key").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/keys", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: $("key-provider").value,
          label: $("key-label").value.trim(),
          api_key: $("key-secret").value.trim(),
        }),
      });
      $("key-label").value = "";
      $("key-secret").value = "";
      loadKeys();
      showToast("Đã thêm API Key.", "success");
    } catch (err) {
      showToast(`Lỗi thêm key: ${err.message}`, "error");
    }
  });

  document.querySelectorAll(".preset-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = $(btn.dataset.presetTarget);
      if (!target) return;
      target.value = btn.dataset.presetVal;
      updateSettingsPreview();
    });
  });

  ["set-profit", "set-rounding", "set-reg-price-source", "set-dosage"].forEach((id) => {
    const el = $(id);
    if (el) {
      el.addEventListener("input", updateSettingsPreview);
      el.addEventListener("change", updateSettingsPreview);
    }
  });

  $("form-settings").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          default_profit_percent: parseFloat($("set-profit").value),
          price_rounding_step: parseInt($("set-rounding").value, 10),
          default_dosage_rule: $("set-dosage").value.trim(),
          registration_price_source: $("set-reg-price-source").value,
          gemini_model: $("set-gemini-model").value.trim(),
          groq_model: $("set-groq-model").value.trim(),
          openrouter_model: $("set-openrouter-model").value.trim(),
        }),
      });
      showToast("Đã lưu cài đặt.", "success");
      loadSettings();
    } catch (err) {
      showToast(`Lỗi lưu cài đặt: ${err.message}`, "error");
    }
  });

  $("form-import-dav").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fileInput = $("dav-file-input");
    if (!fileInput.files.length) return;
    try {
      if ($("chk-replace-dav-import").checked) {
        await apiFetch("/api/catalog/dav", { method: "DELETE" });
      }
      const form = new FormData();
      form.append("file", fileInput.files[0]);
      const res = await apiFetch("/api/catalog/dav/import", { method: "POST", body: form });
      const result = await res.json();
      $("dav-import-status").textContent = `Đã nạp ${result.imported_count.toLocaleString("vi-VN")} thuốc từ "${result.source_file}".`;
      loadMetaAndStats();
      showToast("Nạp danh mục thuốc thành công.", "success");
    } catch (err) {
      showToast(`Lỗi nạp danh mục: ${err.message}`, "error");
    }
  });

  $("btn-sync-dav").addEventListener("click", async () => {
    const btn = $("btn-sync-dav");
    const raw = $("dav-sync-queries").value.trim();
    const queries = raw
      ? raw.split(",").map((s) => s.trim()).filter(Boolean)
      : [];
    btn.disabled = true;
    btn.textContent = "Đang tải từ Bộ Y tế...";
    try {
      const res = await apiFetch("/api/catalog/dav/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ queries, max_pages_per_query: 2 }),
      });
      const result = await res.json();
      $("dav-import-status").textContent = `Đã đồng bộ ${result.upserted_count.toLocaleString("vi-VN")} thuốc từ dichvucong.dav.gov.vn (Tổng trong máy: ${result.total_catalog_count.toLocaleString("vi-VN")}).`;
      loadMetaAndStats();
      showToast("Đồng bộ danh mục Bộ Y tế thành công.", "success");
    } catch (err) {
      showToast(`Lỗi đồng bộ Bộ Y tế: ${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Tải & Nạp từ Bộ Y tế";
    }
  });

  $("btn-export-dav").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/catalog/dav/export");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "DanhMucThuoc_DAV.xlsx";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      showToast("Đã tải file Excel danh mục thuốc.", "success");
    } catch (err) {
      showToast(`Chưa thể tải file: ${err.message}`, "error");
    }
  });

  $("btn-clear-dav").addEventListener("click", async () => {
    if (!confirm("Xóa toàn bộ danh mục thuốc đã lưu trong máy và tối ưu CSDL?")) {
      return;
    }
    try {
      const res = await apiFetch("/api/catalog/dav", { method: "DELETE" });
      const data = await res.json();
      $("dav-import-status").textContent = `Đã xóa ${data.deleted_count.toLocaleString("vi-VN")} thuốc và thu gọn CSDL.`;
      loadMetaAndStats();
      showToast("Đã xóa danh mục thuốc cũ.", "success");
    } catch (err) {
      showToast(`Lỗi xóa danh mục: ${err.message}`, "error");
    }
  });

  $("btn-close-dav-modal").addEventListener("click", () => $("dav-modal").classList.add("hidden"));
  $("btn-run-dav-search").addEventListener("click", runDavSearch);
  $("dav-search-name").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      runDavSearch();
    }
  });
  $("dav-search-sdk").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      runDavSearch();
    }
  });

  $("btn-close-detail-modal").addEventListener("click", () => $("detail-modal").classList.add("hidden"));
  $("btn-save-detail").addEventListener("click", saveDetailModal);
}

async function bootstrap() {
  bindEvents();
  await Promise.all([loadMetaAndStats(), loadKeys(), loadSettings()]);
  renderWorkspace();
}

bootstrap().catch((err) => showToast(`Khởi tạo thất bại: ${err.message}`, "error"));
