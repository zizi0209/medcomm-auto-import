"""Vision AI provider connectors and automatic API key / provider rotation."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
import re
import sqlite3
import httpx
from pydantic import ValidationError
from app import db
from app.models import ApiKeyRecord, ProviderName, SettingsData, VisionInvoiceExtraction
from app.services.medcomm_rules import ALLOWED_UNITS


logger = logging.getLogger(__name__)


INVOICE_EXTRACTION_PROMPT = (
    "Bạn là chuyên gia kiểm toán hóa đơn dược phẩm và chuẩn hóa danh mục nhập khẩu Medcomm tại Việt Nam.\n"
    "Hãy đọc kỹ ảnh hóa đơn đính kèm và trả về DUY NHẤT một đối tượng JSON hợp lệ (không thêm giải thích, không markdown) "
    "theo đúng cấu trúc sau:\n"
    "{\n"
    '  "supplier_name": "Tên nhà cung cấp / công ty dược phát hành hóa đơn",\n'
    '  "invoice_number": "Số hóa đơn",\n'
    '  "invoice_date": "Ngày hóa đơn (YYYY-MM-DD hoặc DD/MM/YYYY)",\n'
    '  "invoice_total_after_vat": 0,\n'
    '  "items": [\n'
    "    {\n"
    '      "ten_hang_hoa_don": "Tên hàng hóa nguyên văn trên hóa đơn",\n'
    '      "so_lo": "Số lô",\n'
    '      "han_dung": "Hạn dùng",\n'
    '      "don_vi_hoa_don": "Đơn vị tính trên dòng hóa đơn (vd: Hộp, Vỉ, Chai, Lọ, Viên)",\n'
    '      "so_luong": 1,\n'
    '      "don_gia": 0,\n'
    '      "thanh_tien_truoc_thue": 0,\n'
    '      "vat_percent": 5,\n'
    '      "tien_thue": 0,\n'
    '      "thanh_tien_sau_vat": 0,\n'
    '      "loai_hang": "Chỉ chọn 1 trong 3: Dược phẩm | Vật tư y tế | Sản phẩm khác",\n'
    '      "ten_san_pham_chuan": "Tên thương mại đầy đủ đã giải mã viết tắt (KHÔNG kèm quy cách V/10, H/100 hay tên hãng trong ngoặc)",\n'
    '      "ten_viet_tat": "Chỉ điền tên viết tắt ngắn gọn của thuốc nếu hóa đơn có dùng viết tắt (vd: Amox 500, Dexa, Lope; KHÔNG kèm H/30, V/10, tên hãng hay chữ thừa), không có hoặc trùng tên sản phẩm thì để rỗng",\n'
    '      "so_dang_ky_goi_y": "Số đăng ký thuốc tại Việt Nam nếu nhận diện được hoặc biết chắc (vd VD-12345-20, VN-..., GC-...), không chắc để rỗng",\n'
    f'      "don_vi_tinh_nho_nhat": "Mặc định là Viên (chỉ đổi nếu thực sự khác; thuộc 46 đơn vị Medcomm: {", ".join(ALLOWED_UNITS)})",\n'
    '      "so_luong_dvt_nho_nhat_trong_1_dvt_hd": 1,\n'
    '      "don_vi_chuyen_doi": "Lấy trực tiếp từ ĐVT trên hóa đơn (don_vi_hoa_don) nếu khác Viên",\n'
    '      "so_luong_chuyen_doi": "Ví dụ: 100 hoặc 10 - 100 (rỗng nếu không có)",\n'
    '      "nuoc_san_xuat": "Nước sản xuất (vd: Việt Nam, Pháp, Ấn Độ)",\n'
    '      "hang_san_xuat": "Tên hãng sản xuất",\n'
    '      "lieu_dung": "Ngắn gọn, mặc định HDSD",\n'
    '      "hoat_chat_chinh": "Hoạt chất chính (với Dược phẩm)",\n'
    '      "ham_luong": "Hàm lượng / nồng độ (vd: 500mg)",\n'
    '      "duong_dung": "Đường dùng (vd: Uống, Tiêm, Bôi ngoài da, Nhỏ mắt)",\n'
    '      "dang_dong_goi": "Quy cách đóng gói đầy đủ (vd: Hộp 10 vỉ x 10 viên)",\n'
    '      "dang_bao_che": "Dạng bào chế (vd: Viên nén, Viên nang cứng, Siro, Dung dịch)"\n'
    "    }\n"
    "  ]\n"
    "}\n"
    "Lưu ý quan trọng:\n"
    "- Nếu hóa đơn chỉ ghi Thành tiền trước thuế trên từng dòng nhưng có cột VAT%, hãy tính thanh_tien_sau_vat = don_gia * so_luong * (1 + vat_percent/100).\n"
    "- Nếu đơn giá đã bao gồm VAT và thành tiền bằng so_luong * don_gia, đặt vat_percent = 0 để phép nhân kiểm toán khớp.\n"
    "- Giải mã quy cách đóng gói trên tên hàng (vd V/10 H/100, H/30G, C/100ml) để điền chính xác so_luong_dvt_nho_nhat_trong_1_dvt_hd.\n"
    "- Tất cả các trường số phải là JSON number (không có dấu phẩy ngăn cách hàng nghìn)."
)


class VisionProviderError(Exception):
    """Structured error raised when a Vision API attempt fails."""

    def __init__(
        self,
        provider: ProviderName,
        key_label: str,
        status_code: int,
        message: str,
        is_rate_limit: bool,
        is_exhausted: bool,
        is_invalid_key: bool,
        is_retryable_server: bool,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.key_label = key_label
        self.status_code = status_code
        self.message = message
        self.is_rate_limit = is_rate_limit
        self.is_exhausted = is_exhausted
        self.is_invalid_key = is_invalid_key
        self.is_retryable_server = is_retryable_server


@dataclass(frozen=True)
class VisionExtractionResult:
    """Validated invoice extraction paired with provider and key audit metadata."""

    extraction: VisionInvoiceExtraction
    provider_used: ProviderName
    api_key_label: str
    raw_json: str


def _extract_json_text(raw_text: str) -> str:
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        return fence_match.group(1).strip()
    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        return cleaned[first_brace : last_brace + 1]
    return cleaned


def _classify_http_failure(
    provider: ProviderName,
    key_label: str,
    status_code: int,
    response_body: str,
) -> VisionProviderError:
    body_lower = response_body.lower()
    is_rate_limit = status_code == 429 or "rate limit" in body_lower or "resource_exhausted" in body_lower
    is_exhausted = "quota" in body_lower or "exceeded" in body_lower or "billing" in body_lower
    is_invalid_key = status_code in (401, 403) or "api key not valid" in body_lower or "invalid api key" in body_lower
    is_retryable_server = status_code in (408, 500, 502, 503, 504)
    snippet = response_body[:350].replace("\n", " ")
    message = f"Provider={provider} key={key_label} HTTP {status_code}: {snippet}"
    return VisionProviderError(
        provider=provider,
        key_label=key_label,
        status_code=status_code,
        message=message,
        is_rate_limit=is_rate_limit,
        is_exhausted=is_exhausted,
        is_invalid_key=is_invalid_key,
        is_retryable_server=is_retryable_server,
    )


class GeminiVisionConnector:
    """Connector for Google Gemini Vision generateContent REST API."""

    def __init__(self, model: str, timeout_seconds: float) -> None:
        self.model = model
        self.timeout_seconds = timeout_seconds

    def extract_invoice(
        self,
        api_key: str,
        key_label: str,
        image_b64: str,
        mime_type: str,
    ) -> str:
        """Send invoice image to Gemini Vision and return raw JSON text."""
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={api_key}"
        )
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": INVOICE_EXTRACTION_PROMPT},
                        {"inline_data": {"mime_type": mime_type, "data": image_b64}},
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise VisionProviderError(
                provider="gemini",
                key_label=key_label,
                status_code=0,
                message=f"Gemini network error for key={key_label}: {exc}",
                is_rate_limit=False,
                is_exhausted=False,
                is_invalid_key=False,
                is_retryable_server=True,
            ) from exc

        if response.status_code != 200:
            raise _classify_http_failure("gemini", key_label, response.status_code, response.text)

        data = response.json()
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise VisionProviderError(
                provider="gemini",
                key_label=key_label,
                status_code=200,
                message=f"Gemini returned empty candidates for key={key_label}: {response.text[:300]}",
                is_rate_limit=False,
                is_exhausted=False,
                is_invalid_key=False,
                is_retryable_server=False,
            )
        first_cand = candidates[0] if isinstance(candidates[0], dict) else {}
        content = first_cand.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list) or not parts or not isinstance(parts[0], dict) or not parts[0].get("text"):
            raise VisionProviderError(
                provider="gemini",
                key_label=key_label,
                status_code=200,
                message=f"Gemini response missing text part for key={key_label}: {response.text[:300]}",
                is_rate_limit=False,
                is_exhausted=False,
                is_invalid_key=False,
                is_retryable_server=False,
            )
        return str(parts[0]["text"])

    def verify_key(self, api_key: str, key_label: str) -> str:
        """Send a minimal text prompt to confirm the Gemini API key works."""
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={api_key}"
        )
        payload = {"contents": [{"parts": [{"text": "Reply with OK"}]}]}
        with httpx.Client(timeout=self.timeout_seconds) as client:
            response = client.post(url, json=payload)
        if response.status_code != 200:
            raise _classify_http_failure("gemini", key_label, response.status_code, response.text)
        return f"Gemini ({self.model}) OK"


class OpenAICompatibleVisionConnector:
    """Connector for Groq and OpenRouter chat-completions vision APIs."""

    def __init__(
        self,
        provider: ProviderName,
        endpoint_url: str,
        model: str,
        timeout_seconds: float,
    ) -> None:
        self.provider = provider
        self.endpoint_url = endpoint_url
        self.model = model
        self.timeout_seconds = timeout_seconds

    def extract_invoice(
        self,
        api_key: str,
        key_label: str,
        image_b64: str,
        mime_type: str,
    ) -> str:
        """Send invoice image to an OpenAI-compatible Vision endpoint and return JSON text."""
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        if self.provider == "openrouter":
            headers["HTTP-Referer"] = "http://localhost:8000"
            headers["X-Title"] = "MedcommAutoImport"

        payload = {
            "model": self.model,
            "temperature": 0.1,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": INVOICE_EXTRACTION_PROMPT},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{image_b64}"},
                        },
                    ],
                }
            ],
        }
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                response = client.post(self.endpoint_url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise VisionProviderError(
                provider=self.provider,
                key_label=key_label,
                status_code=0,
                message=f"{self.provider} network error for key={key_label}: {exc}",
                is_rate_limit=False,
                is_exhausted=False,
                is_invalid_key=False,
                is_retryable_server=True,
            ) from exc

        if response.status_code != 200:
            raise _classify_http_failure(
                self.provider, key_label, response.status_code, response.text
            )

        data = response.json()
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise VisionProviderError(
                provider=self.provider,
                key_label=key_label,
                status_code=200,
                message=f"{self.provider} returned empty choices for key={key_label}: {response.text[:300]}",
                is_rate_limit=False,
                is_exhausted=False,
                is_invalid_key=False,
                is_retryable_server=False,
            )
        first_choice = choices[0] if isinstance(choices[0], dict) else {}
        message_obj = first_choice.get("message")
        content = message_obj.get("content", "") if isinstance(message_obj, dict) else ""
        if not isinstance(content, str) or not content.strip():
            raise VisionProviderError(
                provider=self.provider,
                key_label=key_label,
                status_code=200,
                message=f"{self.provider} returned empty message content for key={key_label}.",
                is_rate_limit=False,
                is_exhausted=False,
                is_invalid_key=False,
                is_retryable_server=False,
            )
        return content

    def verify_key(self, api_key: str, key_label: str) -> str:
        """Send a minimal text completion to verify API key validity."""
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "max_tokens": 8,
            "messages": [{"role": "user", "content": "Reply with OK"}],
        }
        with httpx.Client(timeout=self.timeout_seconds) as client:
            response = client.post(self.endpoint_url, headers=headers, json=payload)
        if response.status_code != 200:
            raise _classify_http_failure(
                self.provider, key_label, response.status_code, response.text
            )
        return f"{self.provider} ({self.model}) OK"


def _build_connector(
    provider: ProviderName,
    settings: SettingsData,
) -> GeminiVisionConnector | OpenAICompatibleVisionConnector:
    if provider == "gemini":
        return GeminiVisionConnector(model=settings.gemini_model, timeout_seconds=90.0)
    if provider == "groq":
        return OpenAICompatibleVisionConnector(
            provider="groq",
            endpoint_url="https://api.groq.com/openai/v1/chat/completions",
            model=settings.groq_model,
            timeout_seconds=90.0,
        )
    if provider == "openrouter":
        return OpenAICompatibleVisionConnector(
            provider="openrouter",
            endpoint_url="https://openrouter.ai/api/v1/chat/completions",
            model=settings.openrouter_model,
            timeout_seconds=90.0,
        )
    raise ValueError(f"Unsupported vision provider '{provider}'.")


def select_candidate_keys(keys: list[ApiKeyRecord], now_iso: str) -> list[ApiKeyRecord]:
    """Order eligible active keys by provider tier (Gemini -> Groq -> OpenRouter) and LRU."""
    provider_rank: dict[ProviderName, int] = {
        "gemini": 1,
        "groq": 2,
        "openrouter": 3,
    }
    eligible: list[ApiKeyRecord] = []
    for key in keys:
        if not key.is_active:
            continue
        if key.status == "invalid":
            continue
        if key.cooldown_until and key.cooldown_until > now_iso:
            continue
        eligible.append(key)

    eligible.sort(key=lambda item: (provider_rank[item.provider], item.last_used_at, item.id))
    return eligible


def _cooldown_timestamp(seconds: int) -> str:
    return (
        datetime.now(timezone.utc) + timedelta(seconds=seconds)
    ).replace(microsecond=0).isoformat()


def extract_invoice_with_rotation(
    conn: sqlite3.Connection,
    image_b64: str,
    mime_type: str,
    settings: SettingsData,
) -> VisionExtractionResult:
    """Run Vision AI invoice extraction with automatic key and provider rotation on quota/429."""
    all_keys = db.list_api_keys(conn)
    if not all_keys:
        raise RuntimeError(
            "Chưa có API Key nào được cấu hình. Vui lòng vào màn hình Cài đặt để thêm ít nhất 1 key Gemini, Groq hoặc OpenRouter."
        )

    now_iso = db.utc_now_iso()
    candidates = select_candidate_keys(all_keys, now_iso)
    if not candidates:
        raise RuntimeError(
            "Tất cả API Key hiện đang tắt, không hợp lệ hoặc đang trong thời gian chờ hồi hạn mức (cooldown). "
            "Vui lòng kiểm tra lại trong màn hình Cài đặt."
        )

    attempt_errors: list[str] = []
    for key_record in candidates:
        connector = _build_connector(key_record.provider, settings)
        max_attempts = 2
        for attempt in range(1, max_attempts + 1):
            try:
                raw_text = connector.extract_invoice(
                    api_key=key_record.api_key,
                    key_label=key_record.label,
                    image_b64=image_b64,
                    mime_type=mime_type,
                )
                json_text = _extract_json_text(raw_text)
                parsed = VisionInvoiceExtraction.model_validate_json(json_text)
                db.record_api_key_success(conn, key_record.id)
                return VisionExtractionResult(
                    extraction=parsed,
                    provider_used=key_record.provider,
                    api_key_label=key_record.label,
                    raw_json=json_text,
                )
            except VisionProviderError as exc:
                if exc.is_retryable_server and attempt < max_attempts:
                    logger.warning(
                        "Transient error from vision provider, retrying",
                        extra={"provider": key_record.provider, "key_label": key_record.label, "error": exc.message},
                    )
                    continue
                if exc.is_invalid_key:
                    db.record_api_key_failure(
                        conn,
                        key_record.id,
                        "invalid",
                        exc.message,
                        "",
                    )
                elif exc.is_exhausted:
                    db.record_api_key_failure(
                        conn,
                        key_record.id,
                        "exhausted",
                        exc.message,
                        _cooldown_timestamp(3600),
                    )
                elif exc.is_rate_limit:
                    db.record_api_key_failure(
                        conn,
                        key_record.id,
                        "rate_limited",
                        exc.message,
                        _cooldown_timestamp(90),
                    )
                else:
                    db.record_api_key_failure(
                        conn,
                        key_record.id,
                        "active",
                        exc.message,
                        "",
                    )
                attempt_errors.append(exc.message)
                break
            except (ValidationError, json.JSONDecodeError) as exc:
                err_msg = (
                    f"Provider={key_record.provider} key={key_record.label} returned malformed JSON: {exc}"
                )
                db.record_api_key_failure(conn, key_record.id, "active", err_msg, "")
                attempt_errors.append(err_msg)
                break

    joined_errors = " | ".join(attempt_errors)
    raise RuntimeError(
        f"Không thể đọc hóa đơn sau khi xoay vòng {len(candidates)} API Key. Chi tiết: {joined_errors}"
    )


def verify_single_api_key(
    conn: sqlite3.Connection,
    key_record: ApiKeyRecord,
    settings: SettingsData,
) -> str:
    """Test connectivity for a specific configured API key and update its DB status."""
    connector = _build_connector(key_record.provider, settings)
    try:
        message = connector.verify_key(key_record.api_key, key_record.label)
        db.record_api_key_success(conn, key_record.id)
        return message
    except VisionProviderError as exc:
        status = "invalid" if exc.is_invalid_key else ("rate_limited" if exc.is_rate_limit else "active")
        cooldown = _cooldown_timestamp(90) if exc.is_rate_limit else ""
        db.record_api_key_failure(conn, key_record.id, status, exc.message, cooldown)
        raise RuntimeError(exc.message) from exc
