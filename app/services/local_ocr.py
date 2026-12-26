"""Offline Windows WinRT OCR parser with CLAHE, table-line slicing, and arithmetic repair."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import cv2
import numpy as np
from PIL import Image
from app.models import VisionExtractedItem, VisionInvoiceExtraction
from app.services.image_processing import rotate_stored_image
from app.services.invoice_inference import (
    clean_ocr_invoice_product_text,
    infer_medcomm_fields_from_invoice_name,
)
from app.services.medcomm_rules import canonicalize_unit, normalize_fuzzy_key
from app.services.pricing import infer_conversion_from_shorthand


@dataclass(frozen=True)
class OcrWord:
    """Single word box returned by Windows.Media.Ocr."""

    text: str
    x: float
    y: float
    w: float
    h: float


_WINRT_OCR_SCRIPT = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ImagePath = $env:OCR_IMAGE_PATH
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImagePath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new("en-US"))
}
if ($null -eq $engine) {
    $avail = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
    if ($avail.Count -gt 0) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($avail[0])
    }
}
if ($null -eq $engine) {
    [Console]::Error.WriteLine("Windows OCR language pack is not installed on this PC.")
    exit 2
}
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$words = @()
foreach ($line in $result.Lines) {
    foreach ($word in $line.Words) {
        $words += @{
            text = $word.Text
            x = [double]$word.BoundingRect.X
            y = [double]$word.BoundingRect.Y
            w = [double]$word.BoundingRect.Width
            h = [double]$word.BoundingRect.Height
        }
    }
}
$words | ConvertTo-Json -Depth 3 -Compress
"""


def run_windows_ocr(image_path: Path) -> list[OcrWord]:
    """Extract positioned OCR words from an image using built-in Windows.Media.Ocr."""
    if not image_path.exists():
        raise FileNotFoundError(f"Invoice image not found at '{image_path}'.")

    env = dict(os.environ)
    env["OCR_IMAGE_PATH"] = str(image_path.resolve())
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", _WINRT_OCR_SCRIPT],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Windows OCR timed out after {exc.timeout}s on '{image_path.name}'.") from exc

    if proc.returncode != 0:
        raise RuntimeError(f"Windows OCR failed (exit {proc.returncode}): {proc.stderr.strip()}")

    raw_out = proc.stdout.strip()
    if not raw_out:
        return []

    try:
        parsed = json.loads(raw_out)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Windows OCR returned invalid JSON output: {raw_out[:200]}") from exc
    if parsed is None:
        return []
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list):
        raise RuntimeError(f"Windows OCR returned unexpected JSON type: {type(parsed).__name__}")
    return [
        OcrWord(
            text=str(item["text"]),
            x=float(item["x"]),
            y=float(item["y"]),
            w=float(item["w"]),
            h=float(item["h"]),
        )
        for item in parsed
        if isinstance(item, dict) and "text" in item
    ]


def _detect_table_skew_angle(gray_img: np.ndarray) -> float:
    """Estimate dominant horizontal table-line skew angle in degrees, or 0.0 if upright."""
    h, w = gray_img.shape
    if h < 120 or w < 240:
        return 0.0
    inv = 255 - gray_img
    thr = cv2.adaptiveThreshold(inv, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 15, -8)
    horiz_k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(80, w // 10), 1))
    horiz = cv2.morphologyEx(thr, cv2.MORPH_OPEN, horiz_k)
    lines = cv2.HoughLinesP(
        horiz,
        1,
        np.pi / 1800,
        threshold=150,
        minLineLength=max(120, w // 5),
        maxLineGap=20,
    )
    if lines is None or getattr(lines, "size", 0) == 0:
        return 0.0
    angles: list[float] = []
    for raw_x1, raw_y1, raw_x2, raw_y2 in np.asarray(lines).reshape(-1, 4):
        dx = int(raw_x2) - int(raw_x1)
        dy = int(raw_y2) - int(raw_y1)
        if abs(dx) > 80:
            ang = float(np.degrees(np.arctan2(dy, dx)))
            if -8.0 <= ang <= 8.0:
                angles.append(ang)
    if not angles:
        return 0.0
    median_ang = float(np.median(angles))
    return median_ang if abs(median_ang) >= 0.8 else 0.0


def _rotate_gray_small_angle(gray_img: np.ndarray, angle_deg: float) -> np.ndarray:
    if abs(angle_deg) < 0.8:
        return gray_img
    h, w = gray_img.shape
    matrix = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle_deg, 1.0)
    return cv2.warpAffine(
        gray_img,
        matrix,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )


def _prepare_ocr_gray(pil_img: Image.Image) -> np.ndarray:
    """Apply CLAHE contrast enhancement, upscale small text within Windows OCR limits, and deskew."""
    rgb = np.array(pil_img.convert("RGB"))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(gray)
    # Upscale 1.5x for 1800-2600px images, or 2x for smaller images, capped at 3840px for Windows 10 OcrEngine.
    h, w = clahe.shape
    raw_scale = 2.0 if w < 1800 else (1.5 if w < 3000 else 1.0)
    max_dim = max(h, w)
    scale = min(raw_scale, 3840.0 / max_dim) if max_dim > 0 else 1.0
    if scale > 1.05:
        clahe = cv2.resize(clahe, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    elif max_dim > 3840:
        down_scale = 3840.0 / max_dim
        clahe = cv2.resize(clahe, None, fx=down_scale, fy=down_scale, interpolation=cv2.INTER_AREA)
    skew_angle = _detect_table_skew_angle(clahe)
    return _rotate_gray_small_angle(clahe, skew_angle)


def _ocr_from_gray(gray_img: np.ndarray) -> list[OcrWord]:
    tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    try:
        Image.fromarray(gray_img).save(tmp_path, format="PNG")
        return run_windows_ocr(tmp_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


_ORIENTATION_PHRASES: tuple[str, ...] = (
    "hoa don",
    "ten hang",
    "don gia",
    "so luong",
    "thanh tien",
    "tong cong",
    "tong tien",
    "tien thue",
    "thue gtgt",
    "thanh toan",
    "bang chu",
    "nguoi mua",
    "nguoi ban",
    "cong ty",
    "nha thuoc",
    "quay thuoc",
    "ma so thue",
    "dia chi",
    "dien thoai",
    "han dung",
    "so lo",
    "tai khoan",
    "ngan hang",
    "truoc thue",
    "sau thue",
    "viet nam",
    "don vi",
    "unit price",
    "vat amount",
    "total payment",
    "total amount",
    "tax code",
    "amount in words",
)

_ORIENTATION_TOKENS: frozenset[str] = frozenset(
    {
        "stt",
        "dvt",
        "vat",
        "gtgt",
        "hsd",
        "hop",
        "vien",
        "chai",
        "tuyp",
        "bich",
        "goi",
        "ong",
        "unit",
        "quantity",
        "price",
        "amount",
        "total",
        "description",
        "customer",
        "seller",
        "address",
        "invoice",
        "company",
        "bank",
        "thuoc",
        "duoc",
        "khach",
        "ngay",
        "thang",
    }
)

_ORIENTATION_GARBAGE_RE = re.compile(r"[øØß€£¥¡¿•§µ~^*\\|`]|(?<=\w)[!?;](?=\w)")


@dataclass(frozen=True)
class _OrientationEvaluation:
    """Readability and invoice-structure metrics for a single image rotation."""

    degrees_cw: int
    words: list[OcrWord]
    gray: np.ndarray
    header_col_count: int
    keyword_hits: int
    clean_words: int
    garbage_words: int
    score: float


def _evaluate_orientation(
    degrees_cw: int,
    words: list[OcrWord],
    gray: np.ndarray,
) -> _OrientationEvaluation:
    """Score how likely an OCR pass is reading an upright Vietnamese/English invoice."""
    rows = group_words_into_rows(words)
    _, bounds = _detect_bilingual_header_columns(rows, gray)
    header_col_count = len(bounds)

    norm_text = normalize_fuzzy_key(" ".join(w.text for w in words))
    norm_tokens = set(norm_text.split())
    phrase_hits = sum(2 for phrase in _ORIENTATION_PHRASES if phrase in norm_text)
    token_hits = sum(1 for token in _ORIENTATION_TOKENS if token in norm_tokens)
    keyword_hits = phrase_hits + token_hits

    garbage_words = sum(1 for w in words if _ORIENTATION_GARBAGE_RE.search(w.text))
    clean_words = sum(
        1
        for w in words
        if not _ORIENTATION_GARBAGE_RE.search(w.text) and re.search(r"[A-Za-z0-9]", w.text)
    )
    score = (
        header_col_count * 40.0
        + keyword_hits * 25.0
        + clean_words * 2.0
        - garbage_words * 4.0
    )
    return _OrientationEvaluation(
        degrees_cw=degrees_cw,
        words=words,
        gray=gray,
        header_col_count=header_col_count,
        keyword_hits=keyword_hits,
        clean_words=clean_words,
        garbage_words=garbage_words,
        score=score,
    )


def _is_clearly_upright(evaluation: _OrientationEvaluation) -> bool:
    """Return True when OCR structure and invoice keywords unambiguously confirm upright text."""
    if evaluation.header_col_count >= 5 and evaluation.keyword_hits >= 3:
        return True
    total_words = len(evaluation.words)
    clean_ratio = (evaluation.clean_words / total_words) if total_words > 0 else 0.0
    return evaluation.keyword_hits >= 6 and total_words >= 12 and clean_ratio >= 0.70


def _is_better_orientation(
    candidate: _OrientationEvaluation,
    current_best: _OrientationEvaluation,
) -> bool:
    """Prefer rotated candidates only when they meaningfully improve readability over 0 degrees."""
    if current_best.degrees_cw == 0:
        if candidate.header_col_count >= 5 and current_best.header_col_count < 5:
            return True
        if candidate.keyword_hits >= current_best.keyword_hits + 2 and candidate.score > current_best.score:
            return True
        return candidate.score > max(current_best.score * 1.15, current_best.score + 20.0)
    return candidate.score > current_best.score


def auto_orient_and_ocr(image_path: Path) -> tuple[list[OcrWord], np.ndarray, int]:
    """Ensure image is upright (0/90/180/270) and return (words, preprocessed_gray, cw_degrees)."""
    with Image.open(image_path) as img:
        base = img.convert("RGB")
        gray_0 = _prepare_ocr_gray(base)
        words_0 = _ocr_from_gray(gray_0)
        best = _evaluate_orientation(0, words_0, gray_0)

        if not _is_clearly_upright(best):
            # Upside-down pages still yield many garbled horizontal tokens, so probe 180 deg first.
            candidate_angles = (180, 90, 270) if len(words_0) >= 15 else (90, 270, 180)
            for deg in candidate_angles:
                rotated = base.rotate(-deg, expand=True)
                cand_gray = _prepare_ocr_gray(rotated)
                cand_words = _ocr_from_gray(cand_gray)
                cand_eval = _evaluate_orientation(deg, cand_words, cand_gray)
                if _is_better_orientation(cand_eval, best):
                    best = cand_eval
                    if _is_clearly_upright(best):
                        break

    if best.degrees_cw != 0:
        rotate_stored_image(image_path, best.degrees_cw)
    return best.words, best.gray, best.degrees_cw


def group_words_into_rows(words: list[OcrWord]) -> list[list[OcrWord]]:
    """Cluster OCR word boxes into horizontal text rows ordered top-to-bottom, left-to-right."""
    if not words:
        return []
    sorted_words = sorted(words, key=lambda w: (w.y, w.x))
    rows: list[list[OcrWord]] = []
    row_centers: list[float] = []

    for word in sorted_words:
        center_y = word.y + word.h / 2.0
        tolerance = max(14.0, word.h * 0.65)
        matched_idx = -1
        for idx, prev_center in enumerate(row_centers):
            if abs(center_y - prev_center) <= tolerance:
                matched_idx = idx
                break
        if matched_idx == -1:
            rows.append([word])
            row_centers.append(center_y)
        else:
            rows[matched_idx].append(word)
            avg_y = sum(w.y + w.h / 2.0 for w in rows[matched_idx]) / len(rows[matched_idx])
            row_centers[matched_idx] = avg_y

    for row in rows:
        row.sort(key=lambda w: w.x)
    return rows


def _detect_vertical_gridlines(gray_img: np.ndarray, y_top: int, y_bottom: int) -> list[float]:
    """Detect x-positions of vertical table border lines within [y_top, y_bottom]."""
    h, w = gray_img.shape
    y1 = max(0, min(h - 1, y_top))
    y2 = max(y1 + 20, min(h, y_bottom))
    roi = gray_img[y1:y2, :]
    roi_h = roi.shape[0]
    if roi_h < 60:
        return []

    inv = 255 - roi
    thr = cv2.adaptiveThreshold(inv, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 15, -8)
    vert_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(30, roi_h // 6)))
    vert = cv2.morphologyEx(thr, cv2.MORPH_OPEN, vert_kernel)
    col_sums = vert.sum(axis=0) / 255.0
    xs = np.where(col_sums > roi_h * 0.35)[0]

    clusters: list[list[int]] = []
    for x_pos in xs:
        if not clusters or x_pos - clusters[-1][-1] > 18:
            clusters.append([int(x_pos)])
        else:
            clusters[-1].append(int(x_pos))
    return [float(np.mean(c)) for c in clusters]


def _parse_money_token(token: str) -> float | None:
    """Parse the rightmost clean numeric token in a cell without merging separate tokens."""
    parts = [part for part in token.strip().split() if re.search(r"\d", part)]
    if not parts:
        return None
    target = parts[-1]
    if re.search(r"[a-zA-Z&@()]", target) and not target.endswith("%"):
        return None
    clean = re.sub(r"[^\d.,]", "", target).strip(".,")
    if not clean or not re.search(r"\d", clean):
        return None
    if "." in clean and "," in clean:
        if clean.rfind(",") > clean.rfind("."):
            clean = clean.replace(".", "").replace(",", ".")
        else:
            clean = clean.replace(",", "")
    elif clean.count(".") >= 2 or (clean.count(".") == 1 and len(clean.split(".")[1]) in (3, 6, 9)):
        clean = clean.replace(".", "")
    elif clean.count(",") >= 2 or (clean.count(",") == 1 and len(clean.split(",")[1]) in (3, 6, 9)):
        clean = clean.replace(",", "")
    else:
        clean = clean.replace(",", ".")
    try:
        return float(clean)
    except ValueError:
        return None


def _snap_bounds_to_gridlines(
    ordered: list[tuple[str, float]],
    gridlines: list[float],
) -> dict[str, tuple[float, float]]:
    """Build exact column x-ranges by snapping boundaries to detected vertical table borders."""
    bounds: dict[str, tuple[float, float]] = {}
    for idx, (col_name, center) in enumerate(ordered):
        if idx == 0:
            left_b = 0.0
        else:
            prev_center = ordered[idx - 1][1]
            # Find a vertical border line strictly between previous column center and this center.
            candidates = [gx for gx in gridlines if prev_center + 10 < gx < center - 10]
            if candidates:
                # For wide 'ten' -> 'lo', prefer the rightmost border right before 'lo'.
                left_b = candidates[-1] if ordered[idx - 1][0] == "ten" else candidates[len(candidates) // 2]
            elif ordered[idx - 1][0] == "stt":
                left_b = prev_center + 40.0
            elif ordered[idx - 1][0] == "ten":
                left_b = max(prev_center + 120.0, center - 130.0)
            else:
                left_b = (prev_center + center) / 2.0

        if idx == len(ordered) - 1:
            right_b = 1e9
        else:
            next_center = ordered[idx + 1][1]
            candidates = [gx for gx in gridlines if center + 10 < gx < next_center - 10]
            if candidates:
                right_b = candidates[-1] if col_name == "ten" else candidates[len(candidates) // 2]
            elif col_name == "stt":
                right_b = center + 40.0
            elif col_name == "ten":
                right_b = max(center + 120.0, next_center - 130.0)
            else:
                right_b = (center + next_center) / 2.0
        bounds[col_name] = (left_b, right_b)
    return bounds


def _detect_bilingual_header_columns(
    rows: list[list[OcrWord]],
    gray_img: np.ndarray,
) -> tuple[int, dict[str, tuple[float, float]]]:
    """Locate multi-line Vietnamese/English invoice table header and map exact column x-ranges."""
    for start_idx in range(min(25, len(rows))):
        window_words: list[OcrWord] = []
        end_idx = min(start_idx + 3, len(rows))
        for r_idx in range(start_idx, end_idx):
            window_words.extend(rows[r_idx])

        window_norm = normalize_fuzzy_key(" ".join(w.text for w in window_words))
        if not (
            ("unit" in window_norm or "dvt" in window_norm)
            and ("quantity" in window_norm or "luong" in window_norm)
            and ("price" in window_norm or "gia" in window_norm or "amount" in window_norm)
        ):
            continue

        anchors: dict[str, float] = {}
        sorted_w = sorted(window_words, key=lambda w: w.x)
        for i, w in enumerate(sorted_w):
            tok = normalize_fuzzy_key(w.text)
            next_tok = normalize_fuzzy_key(sorted_w[i + 1].text) if i + 1 < len(sorted_w) else ""
            pair = f"{tok} {next_tok}".strip()
            cx = w.x + w.w / 2.0

            if tok in ("stt", "no") and "stt" not in anchors:
                anchors["stt"] = cx
            elif (tok in ("ten", "description") or "hang" in tok) and "ten" not in anchors:
                anchors["ten"] = cx
            elif tok == "lo" and "lo" not in anchors and cx > anchors.get("ten", 0.0):
                anchors["lo"] = cx
            elif tok in ("han", "hd", "hsd", "exp") and "hd" not in anchors and cx > anchors.get("ten", 0.0):
                anchors["hd"] = cx
            elif tok in ("dvt", "unit") and next_tok not in ("price", "pnce") and "dvt" not in anchors:
                anchors["dvt"] = cx
            elif tok in ("quantity", "luong", "itrqng", "sl") and "sl" not in anchors:
                anchors["sl"] = cx
            elif pair in ("unit price", "unit pnce", "don gia", "dcn gia") and "gia" not in anchors:
                anchors["gia"] = (cx + (sorted_w[i + 1].x + sorted_w[i + 1].w / 2.0)) / 2.0
            elif tok == "amount" and (i == 0 or normalize_fuzzy_key(sorted_w[i - 1].text) != "vat") and "truoc_thue" not in anchors:
                anchors["truoc_thue"] = cx
            elif tok == "vat" and next_tok != "amount" and "vat" not in anchors and cx > anchors.get("gia", 0.0):
                anchors["vat"] = cx
            elif pair == "vat amount" and "tien_thue" not in anchors:
                anchors["tien_thue"] = (cx + (sorted_w[i + 1].x + sorted_w[i + 1].w / 2.0)) / 2.0
            elif tok in ("total", "toul") and "tien" not in anchors:
                anchors["tien"] = cx

        col_num_map = {
            "1": "stt",
            "2": "ten",
            "3": "lo",
            "4": "hd",
            "5": "dvt",
            "6": "sl",
            "7": "gia",
            "8": "truoc_thue",
            "9": "vat",
            "10": "tien_thue",
            "11": "tien",
        }
        data_start_idx = end_idx
        for probe_idx in range(start_idx, min(start_idx + 6, len(rows))):
            probe_text = normalize_fuzzy_key(" ".join(w.text for w in rows[probe_idx]))
            if "8 6" in probe_text or "8 10" in probe_text or ("1" in probe_text and "2" in probe_text and "3" in probe_text and "6" in probe_text):
                data_start_idx = probe_idx + 1
                for pw in rows[probe_idx]:
                    pt = pw.text.strip().split("=")[0].strip()
                    if pt in col_num_map and col_num_map[pt] not in anchors:
                        anchors[col_num_map[pt]] = pw.x + pw.w / 2.0
                while data_start_idx < len(rows):
                    next_tokens = [w.text.strip() for w in rows[data_start_idx]]
                    next_norm = normalize_fuzzy_key(" ".join(next_tokens))
                    if next_tokens and (
                        all(tok in col_num_map for tok in next_tokens)
                        or _is_header_or_column_index_row(rows[data_start_idx], next_norm)
                    ):
                        for pw in rows[data_start_idx]:
                            pt = pw.text.strip()
                            if pt in col_num_map and col_num_map[pt] not in anchors:
                                anchors[col_num_map[pt]] = pw.x + pw.w / 2.0
                        data_start_idx += 1
                    else:
                        break
                break
        while data_start_idx < len(rows) and _is_header_or_column_index_row(
            rows[data_start_idx],
            normalize_fuzzy_key(" ".join(w.text for w in rows[data_start_idx])),
        ):
            data_start_idx += 1

        # If tien_thue exists and image has text further right that wasn't labeled 'tien', add rightmost anchor.
        if "tien_thue" in anchors and "tien" not in anchors:
            right_xs = [
                w.x + w.w / 2.0
                for r in rows[data_start_idx : min(data_start_idx + 8, len(rows))]
                for w in r
                if w.x > anchors["tien_thue"] + 150.0
            ]
            if right_xs:
                anchors["tien"] = float(np.median(right_xs))

        if len(anchors) >= 5:
            ordered = sorted(anchors.items(), key=lambda kv: kv[1])
            y_top = int(min(w.y for w in rows[start_idx]))
            y_bottom = int(max(w.y + w.h for r in rows[data_start_idx:] for w in r)) if data_start_idx < len(rows) else gray_img.shape[0]
            gridlines = _detect_vertical_gridlines(gray_img, y_top, y_bottom)
            bounds = _snap_bounds_to_gridlines(ordered, gridlines)
            return data_start_idx, bounds

    return -1, {}


def _is_header_or_column_index_row(row: list[OcrWord], text_norm: str) -> bool:
    """Detect bilingual header sub-rows like '(Description)' and column-number/formula rows like '1 2 3 4' or '8=6x7'."""
    if not text_norm:
        return False
    raw_joined = " ".join(w.text.strip() for w in row).lower()
    if "(description)" in raw_joined or "(no.)" in raw_joined or "(unit)" in raw_joined or "(quantity)" in raw_joined:
        return True
    if text_norm in ("description", "no", "ten hang hoa dich vu", "ten hang hoa"):
        return True

    header_tokens = ("description", "unit", "quantity", "price", "amount", "vat", "total", "don gia", "so luong", "thanh tien")
    if sum(1 for tok in header_tokens if tok in text_norm) >= 2:
        return True

    if re.search(r"\b(?:8\s*=?\s*6\s*[x*]?\s*7|10\s*=?\s*8\s*[x*]?\s*9|11\s*=?\s*8\s*\+\s*10)\b", raw_joined):
        return True

    tokens = [w.text.strip() for w in row if w.text.strip()]
    if len(tokens) >= 2:
        col_nums: list[int] = []
        non_col_tokens = 0
        for tok in tokens:
            if tok in ("=", "+", "x", "*"):
                continue
            if tok.isdigit() and 1 <= int(tok) <= 12:
                col_nums.append(int(tok))
            else:
                non_col_tokens += 1
        if non_col_tokens == 0 and len(col_nums) >= 2:
            # Sequential column index row (e.g. '1 2 3 4' or '5 6 7 9 11').
            if col_nums == sorted(col_nums) and len(set(col_nums)) == len(col_nums):
                return True
    return False


def _is_summary_row(text_norm: str, raw_text: str) -> bool:
    stop_phrases = (
        "tong cong",
        "cong tien",
        "thanh toan",
        "tien thue gtgt",
        "bang chu",
        "viet bang",
        "amount in words",
        "total amount",
        "total vat",
        "total payment",
        "nguoi mua",
        "nguoi ban",
        "ngtr i",
        "ngubi",
        "giam doc",
        "tong tien",
        "tong tibn",
        "tong tion",
    )
    if any(phrase in text_norm for phrase in stop_phrases):
        return True
    raw_lower = raw_text.lower()
    if "(total" in raw_lower or "(customer)" in raw_lower or "(seller)" in raw_lower:
        return True
    return False


def _bucket_row_words(
    row: list[OcrWord],
    bounds: dict[str, tuple[float, float]],
) -> dict[str, str]:
    buckets: dict[str, list[str]] = {k: [] for k in bounds}
    for word in row:
        cx = word.x + word.w / 2.0
        for col_name, (left_b, right_b) in bounds.items():
            if left_b <= cx < right_b:
                buckets[col_name].append(word.text)
                break
    return {k: " ".join(v).strip() for k, v in buckets.items()}


def _has_numeric_data(buckets: dict[str, str]) -> bool:
    for col in ("sl", "gia", "truoc_thue", "tien_thue", "tien"):
        if _parse_money_token(buckets.get(col, "")) is not None:
            return True
    return False


def _normalize_ocr_unit(raw_unit: str) -> str:
    clean = re.sub(r"[^A-Za-zÀ-ỹ0-9 ]", "", raw_unit).strip()
    if len(clean) >= 2 and clean[0] in ("L", "l", "I") and clean[1:].lower().startswith("hop"):
        clean = clean[1:]
    mapped = canonicalize_unit(clean)
    if mapped:
        return mapped
    fuzzy = normalize_fuzzy_key(clean)
    if fuzzy in ("hop", "hcp", "h6p", "h", "lhop", "lop"):
        return "Hộp"
    if fuzzy in ("vi", "vl", "v"):
        return "Vỉ"
    if fuzzy in ("vien", "vlen"):
        return "Viên"
    if fuzzy in ("chai", "chal"):
        return "Chai"
    if fuzzy in ("tuyp", "tuyP"):
        return "Tuýp"
    if fuzzy in ("bich", "blch"):
        return "Bịch"
    return clean


def _normalize_expiry(raw_hd: str) -> str:
    return re.sub(r"\s+", "", raw_hd.strip())


def _repair_invoice_row_numbers(
    sl_val: float,
    gia_val: float,
    truoc_thue_val: float,
    vat_val: float,
    tien_thue_val: float,
    tien_val: float,
) -> tuple[float, float, float, float, float, float]:
    """Repair OCR digit/symbol misreads using invoice column equations (6*7=8, 8*9=10, 8+10=11)."""
    # 1. Repair pre-tax amount when SL & unit price are valid and raw pre-tax failed/garbled.
    if sl_val > 0 and gia_val > 0:
        expected_pre = round(sl_val * gia_val)
        if truoc_thue_val <= 0 or (abs(truoc_thue_val - expected_pre) > max(100.0, expected_pre * 0.02)):
            # Verify via tax or total if available, or adopt expected_pre when raw OCR was smaller/garbled.
            if truoc_thue_val < expected_pre * 0.9 or truoc_thue_val == 0:
                truoc_thue_val = float(expected_pre)

    # 2. Recover missing SL when unit price & pre-tax amount divide cleanly into an integer.
    if sl_val <= 0 and gia_val > 0 and truoc_thue_val > 0:
        ratio = truoc_thue_val / gia_val
        nearest = round(ratio)
        if nearest >= 1 and abs(ratio - nearest) <= 0.02:
            sl_val = float(nearest)

    # 3. Normalize Vietnam VAT rate (0, 5, 8, 10) — fixes OCR reading '5%' as '500' or missing '%'.
    valid_vats = (0.0, 5.0, 8.0, 10.0)
    if vat_val not in valid_vats:
        if truoc_thue_val > 0 and tien_thue_val > 0:
            derived = round((tien_thue_val / truoc_thue_val) * 100.0)
            vat_val = float(min(valid_vats, key=lambda v: abs(v - derived)))
        elif vat_val == 500.0 or vat_val == 50.0:
            vat_val = 5.0
        elif vat_val == 800.0 or vat_val == 80.0:
            vat_val = 8.0
        elif vat_val == 100.0:
            vat_val = 10.0
    elif vat_val == 0.0 and truoc_thue_val > 0 and tien_thue_val > 0:
        derived = round((tien_thue_val / truoc_thue_val) * 100.0)
        if derived in (5, 8, 10):
            vat_val = float(derived)
        else:
            # Check if OCR clipped leading digit(s) of VAT amount (e.g. '6.048' read as '048' for 5% of 120.950).
            for cand_vat in (5, 8, 10):
                expected_vat_str = str(round(truoc_thue_val * cand_vat / 100.0))
                raw_vat_str = str(int(round(tien_thue_val)))
                if len(raw_vat_str) >= 2 and expected_vat_str.endswith(raw_vat_str):
                    vat_val = float(cand_vat)
                    break

    # 4. Repair truncated/garbled VAT amount when pre-tax and VAT% are known.
    if truoc_thue_val > 0 and vat_val > 0:
        expected_vat = round(truoc_thue_val * vat_val / 100.0)
        if tien_thue_val <= 0 or abs(tien_thue_val - expected_vat) > max(50.0, expected_vat * 0.05):
            tien_thue_val = float(expected_vat)

    # 5. Repair truncated/garbled line total (e.g. '34.97' < 33330, 'i 1.025', '9sso', '12&998').
    if truoc_thue_val > 0:
        expected_total = round(truoc_thue_val + tien_thue_val)
        if tien_val <= 0 or tien_val < truoc_thue_val or abs(tien_val - expected_total) > max(100.0, expected_total * 0.05):
            tien_val = float(expected_total)

    return sl_val, gia_val, truoc_thue_val, vat_val, tien_thue_val, tien_val


def _build_local_extracted_item(
    ten_hang: str,
    so_lo: str,
    han_dung: str,
    don_vi: str,
    so_luong: float,
    don_gia: float,
    truoc_thue: float,
    vat_percent: float,
    tien_thue: float,
    thanh_tien: float,
) -> VisionExtractedItem:
    cleaned_name = clean_ocr_invoice_product_text(ten_hang)
    clean_unit = _normalize_ocr_unit(don_vi)
    smallest_unit, conv_unit, conv_qty, pack_units = infer_conversion_from_shorthand(
        invoice_unit=clean_unit,
        product_text=cleaned_name,
    )
    if not clean_unit and conv_unit:
        clean_unit = "Vỉ" if normalize_fuzzy_key(conv_unit) == "vi" else "Hộp"

    inferred = infer_medcomm_fields_from_invoice_name(
        invoice_name=cleaned_name,
        invoice_unit=clean_unit,
        default_dosage_rule="HDSD",
    )

    return VisionExtractedItem(
        ten_hang_hoa_don=cleaned_name,
        so_lo=so_lo,
        han_dung=_normalize_expiry(han_dung),
        don_vi_hoa_don=clean_unit,
        so_luong=so_luong,
        don_gia=don_gia,
        thanh_tien_truoc_thue=truoc_thue,
        vat_percent=vat_percent,
        tien_thue=tien_thue,
        thanh_tien_sau_vat=thanh_tien,
        loai_hang=inferred.loai_hang,
        ten_san_pham_chuan=inferred.ten_san_pham_chuan,
        ten_viet_tat=inferred.ten_viet_tat,
        so_dang_ky_goi_y="",
        don_vi_tinh_nho_nhat=smallest_unit,
        so_luong_dvt_nho_nhat_trong_1_dvt_hd=pack_units,
        don_vi_chuyen_doi=conv_unit,
        so_luong_chuyen_doi=conv_qty,
        nuoc_san_xuat=inferred.nuoc_san_xuat,
        hang_san_xuat=inferred.hang_san_xuat,
        lieu_dung=inferred.lieu_dung,
        hoat_chat_chinh=inferred.hoat_chat_chinh,
        ham_luong=inferred.ham_luong_nong_do,
        duong_dung=inferred.duong_dung,
        dang_dong_goi=inferred.dang_dong_goi,
        dang_bao_che=inferred.dang_bao_che,
    )


@dataclass
class _GroupedItemBand:
    """Grouped OCR sub-rows belonging to a single invoice line item."""

    y_min: float
    y_max: float
    last_y_center: float
    has_stt: bool
    has_nums: bool
    ten_parts: list[str]
    merged_buckets: dict[str, str]


def _score_product_name_readability(raw_text: str) -> int:
    cleaned = clean_ocr_invoice_product_text(raw_text)
    if not cleaned:
        return 0
    alnum = len(re.findall(r"[A-Za-zÀ-ỹ0-9]", cleaned))
    bonus = 0
    if re.search(r"\([^()]{2,}\)", cleaned):
        bonus += 8
    if re.search(r"\b[VHC]/\d+", cleaned, flags=re.IGNORECASE):
        bonus += 6
    if re.search(r"\b\d+\s*(?:mg|mcg|ml|g|%)\b", cleaned, flags=re.IGNORECASE):
        bonus += 4
    return alnum + bonus


def _remove_table_lines_from_cell(cell: np.ndarray) -> np.ndarray:
    """Erase border-edge vertical/horizontal table lines without eroding interior glyphs."""
    h, w = cell.shape
    if h < 16 or w < 30:
        return cell
    inv = 255 - cell
    thr = cv2.adaptiveThreshold(inv, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 15, -8)
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(30, int(h * 0.70))))
    vlines = cv2.morphologyEx(thr, cv2.MORPH_OPEN, vk)
    # Only erase vertical borders near left/right cell edges so 'I'/'l' inside text stays intact.
    edge_pad = min(18, w // 6)
    vlines[:, edge_pad : w - edge_pad] = 0
    mask = cv2.dilate(vlines, np.ones((3, 3), np.uint8))
    bg_val = int(np.percentile(cell, 85))
    cleaned = cell.copy()
    cleaned[mask > 0] = bg_val
    blur = cv2.GaussianBlur(cleaned, (0, 0), 1.0)
    return cv2.addWeighted(cleaned, 1.3, blur, -0.3, 0)


def _reconcile_product_name_ocr(full_page_raw: str, cell_crop_raw: str) -> str:
    """Pick the higher-quality OCR reading and merge any missing maker or pack tag from the other."""
    full_clean = clean_ocr_invoice_product_text(full_page_raw)
    cell_clean = clean_ocr_invoice_product_text(cell_crop_raw)
    if not full_clean:
        return cell_clean
    if not cell_clean:
        return full_clean

    full_score = _score_product_name_readability(full_clean)
    cell_score = _score_product_name_readability(cell_clean)
    primary, secondary = (cell_clean, full_clean) if cell_score > full_score else (full_clean, cell_clean)

    # Preserve a parenthetical maker/tag (e.g. (3/2), (XN150), (NGỌC LIÊN)) if primary dropped it.
    if not re.search(r"\([^()]{2,}\)", primary):
        sec_paren = re.search(r"\(([^()]{2,})\)\s*$", secondary)
        if sec_paren:
            primary = f"{primary} ({sec_paren.group(1)})".strip()
    return primary


def _ocr_product_name_cells(
    image_path: Path,
    bands: list[_GroupedItemBand],
    ten_bounds: tuple[float, float],
    gray_shape: tuple[int, int],
    median_word_h: float,
) -> list[str]:
    """Run one batched Windows OCR pass on border-cleaned, upscaled product-name cells."""
    if not bands:
        return []
    x_left_raw, x_right_raw = ten_bounds
    if x_right_raw >= 1e8 or x_right_raw - x_left_raw < 80:
        return ["" for _ in bands]

    with Image.open(image_path) as img:
        rgb = np.array(img.convert("RGB"))
    green = rgb[:, :, 1]
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(green)
    if clahe.shape != gray_shape and gray_shape[0] > 0 and gray_shape[1] > 0:
        clahe = cv2.resize(clahe, (gray_shape[1], gray_shape[0]), interpolation=cv2.INTER_CUBIC)
    skew_angle = _detect_table_skew_angle(clahe)
    clahe = _rotate_gray_small_angle(clahe, skew_angle)

    if clahe.shape[0] < 20 or clahe.shape[1] < 40:
        return ["" for _ in bands]

    x1 = max(0, int(x_left_raw) + (5 if (x_right_raw - x_left_raw) > 150 else 2))
    x2 = min(clahe.shape[1], int(x_right_raw) - (5 if (x_right_raw - x_left_raw) > 150 else 2))
    if x2 - x1 < 40:
        return ["" for _ in bands]

    cell_scale = 1.6 if median_word_h < 50.0 else 1.0
    target_w = max(40, int((x2 - x1) * cell_scale))
    gap = 60
    max_strip_h = 3500
    crops: list[np.ndarray] = []

    for idx, band in enumerate(bands):
        top = int(band.y_min - 18) if idx == 0 else int((bands[idx - 1].y_max + band.y_min) / 2.0)
        bot = int(band.y_max + 45) if idx == len(bands) - 1 else int((band.y_max + bands[idx + 1].y_min) / 2.0)
        top = max(0, min(clahe.shape[0] - 20, top))
        bot = min(clahe.shape[0], max(top + 20, bot))
        raw_crop = clahe[top:bot, x1:x2]
        if raw_crop.size == 0:
            crops.append(np.full((20, target_w), 255, dtype=np.uint8))
            continue
        crop = _remove_table_lines_from_cell(raw_crop)
        if cell_scale > 1.0:
            crop = cv2.resize(
                crop,
                (target_w, max(12, int(crop.shape[0] * cell_scale))),
                interpolation=cv2.INTER_CUBIC,
            )
        crops.append(crop)

    results: list[str] = []
    batch_start = 0
    while batch_start < len(crops):
        strip_parts: list[np.ndarray] = [np.full((30, target_w), 255, dtype=np.uint8)]
        y_ranges: list[tuple[int, int]] = []
        cur_y = 30
        batch_end = batch_start
        while batch_end < len(crops):
            c = crops[batch_end]
            if batch_end > batch_start and cur_y + c.shape[0] + gap > max_strip_h:
                break
            strip_parts.append(c)
            y_ranges.append((cur_y, cur_y + c.shape[0]))
            cur_y += c.shape[0]
            strip_parts.append(np.full((gap, target_w), 255, dtype=np.uint8))
            cur_y += gap
            batch_end += 1

        strip = np.vstack(strip_parts)
        strip_words = _ocr_from_gray(strip)
        for ys, ye in y_ranges:
            cell_words = [w for w in strip_words if ys - 5 <= (w.y + w.h / 2.0) <= ye + 5]
            cell_rows = group_words_into_rows(cell_words)
            text = " ".join(" ".join(w.text for w in cr) for cr in cell_rows).strip()
            results.append(text)
        batch_start = batch_end
    return results


def _merge_buckets(target: dict[str, str], incoming: dict[str, str]) -> None:
    for col, val in incoming.items():
        if col == "ten":
            continue
        cleaned = val.strip()
        if not cleaned:
            continue
        if not target.get(col, "").strip():
            target[col] = cleaned
        else:
            target[col] = f"{target[col]} {cleaned}".strip()


def _extract_rows_with_bounds(
    data_rows: list[list[OcrWord]],
    bounds: dict[str, tuple[float, float]],
    image_path: Path | None,
    gray_shape: tuple[int, int] | None,
) -> tuple[list[VisionExtractedItem], float]:
    items: list[VisionExtractedItem] = []
    invoice_total = 0.0
    in_footer = False
    word_heights = sorted(w.h for r in data_rows for w in r)
    median_word_h = word_heights[len(word_heights) // 2] if word_heights else 36.0
    same_item_gap = max(48.0, median_word_h * 1.45)

    groups: list[_GroupedItemBand] = []

    for row in data_rows:
        line_text = " ".join(w.text for w in row).strip()
        line_norm = normalize_fuzzy_key(line_text)
        if _is_header_or_column_index_row(row, line_norm):
            continue
        if _is_summary_row(line_norm, line_text):
            in_footer = True
            collapsed_line = re.sub(r"(?<=\d)(?:[.,-]\s*|\s+)(\d{3})\b", r".\1", line_text)
            nums = re.findall(r"[\d.,]{4,}", collapsed_line)
            if nums and "vat amount" not in line_norm and "thue gtgt" not in line_norm and "truoc thue" not in line_norm:
                tot = _parse_money_token(nums[-1])
                if tot is not None and tot > invoice_total:
                    invoice_total = tot
            continue
        if in_footer:
            continue

        buckets = _bucket_row_words(row, bounds)
        ten_part = buckets.get("ten", "").strip()
        if re.fullmatch(r"(?:1\s+)?2(?:\s+3)?(?:\s+4)?", ten_part):
            ten_part = ""

        stt_raw = buckets.get("stt", "").strip()
        has_stt = bool(re.fullmatch(r"\d{1,3}", stt_raw))
        has_nums = _has_numeric_data(buckets)
        # Skip stray total-only rows (e.g., OCR dropped 'Tổng tiền trước thuế' label leaving only '976.452')
        if not ten_part and not has_stt and not buckets.get("lo", "").strip() and not buckets.get("sl", "").strip():
            continue

        y_min = min(w.y for w in row)
        y_max = max(w.y + w.h for w in row)
        y_center = (y_min + y_max) / 2.0

        start_new = False
        if not groups:
            start_new = True
        else:
            prev = groups[-1]
            dy = y_center - prev.last_y_center
            if has_stt and prev.has_stt:
                start_new = True
            elif has_nums and prev.has_nums:
                start_new = True
            elif dy <= same_item_gap:
                start_new = False
            elif not prev.has_nums and has_nums and not has_stt:
                start_new = False
            else:
                start_new = True

        if start_new:
            merged_buckets = {k: v for k, v in buckets.items() if k != "ten"}
            groups.append(
                _GroupedItemBand(
                    y_min=y_min,
                    y_max=y_max,
                    last_y_center=y_center,
                    has_stt=has_stt,
                    has_nums=has_nums,
                    ten_parts=[ten_part] if ten_part else [],
                    merged_buckets=merged_buckets,
                )
            )
        else:
            prev = groups[-1]
            prev.y_min = min(prev.y_min, y_min)
            prev.y_max = max(prev.y_max, y_max)
            prev.last_y_center = y_center
            prev.has_stt = prev.has_stt or has_stt
            prev.has_nums = prev.has_nums or has_nums
            if ten_part:
                prev.ten_parts.append(ten_part)
            _merge_buckets(prev.merged_buckets, buckets)

    valid_groups = [g for g in groups if g.has_nums and (g.ten_parts or g.has_stt)]
    cell_texts: list[str] = ["" for _ in valid_groups]
    if image_path is not None and gray_shape is not None and "ten" in bounds and valid_groups:
        cell_texts = _ocr_product_name_cells(
            image_path=image_path,
            bands=valid_groups,
            ten_bounds=bounds["ten"],
            gray_shape=gray_shape,
            median_word_h=median_word_h,
        )

    for group, cell_ten in zip(valid_groups, cell_texts):
        full_page_ten = " ".join(group.ten_parts).strip()
        chosen_ten = _reconcile_product_name_ocr(full_page_ten, cell_ten)

        sl_val = _parse_money_token(group.merged_buckets.get("sl", "")) or 0.0
        gia_val = _parse_money_token(group.merged_buckets.get("gia", "")) or 0.0
        truoc_thue_val = _parse_money_token(group.merged_buckets.get("truoc_thue", "")) or 0.0
        vat_val = _parse_money_token(group.merged_buckets.get("vat", "")) or 0.0
        tien_thue_val = _parse_money_token(group.merged_buckets.get("tien_thue", "")) or 0.0
        tien_val = _parse_money_token(group.merged_buckets.get("tien", "")) or 0.0

        sl_val, gia_val, truoc_thue_val, vat_val, tien_thue_val, tien_val = _repair_invoice_row_numbers(
            sl_val=sl_val,
            gia_val=gia_val,
            truoc_thue_val=truoc_thue_val,
            vat_val=vat_val,
            tien_thue_val=tien_thue_val,
            tien_val=tien_val,
        )

        items.append(
            _build_local_extracted_item(
                ten_hang=chosen_ten,
                so_lo=group.merged_buckets.get("lo", ""),
                han_dung=group.merged_buckets.get("hd", ""),
                don_vi=group.merged_buckets.get("dvt", ""),
                so_luong=sl_val,
                don_gia=gia_val,
                truoc_thue=truoc_thue_val,
                vat_percent=vat_val,
                tien_thue=tien_thue_val,
                thanh_tien=tien_val,
            )
        )

    return items, invoice_total


def _extract_item_heuristic(row: list[OcrWord]) -> VisionExtractedItem | None:
    tokens = [w.text for w in row]
    if len(tokens) < 4:
        return None
    if re.fullmatch(r"\d{1,3}\.?", tokens[0]):
        tokens = tokens[1:]
    if len(tokens) < 3:
        return None

    trailing_nums: list[float] = []
    cut_idx = len(tokens)
    for idx in range(len(tokens) - 1, -1, -1):
        val = _parse_money_token(tokens[idx])
        if val is not None and not re.search(r"[a-zA-Z/]", tokens[idx]):
            trailing_nums.insert(0, val)
            cut_idx = idx
        else:
            break

    if len(trailing_nums) < 2:
        return None

    sl = trailing_nums[0]
    gia = trailing_nums[1]
    vat = 0.0
    truoc_thue = 0.0
    tien_thue = 0.0
    tien = trailing_nums[-1]
    if len(trailing_nums) >= 6:
        truoc_thue = trailing_nums[2]
        vat = trailing_nums[3]
        tien_thue = trailing_nums[4]
    elif len(trailing_nums) == 4:
        vat = trailing_nums[2]

    left_tokens = tokens[:cut_idx]
    dvt_raw = ""
    if left_tokens and _normalize_ocr_unit(left_tokens[-1]) in ("Hộp", "Vỉ", "Viên", "Chai", "Lọ", "Tuýp", "Bịch", "Cái", "Gói", "Ống"):
        dvt_raw = left_tokens.pop()

    han_dung = ""
    if left_tokens and re.search(r"\d{1,2}[/-]\d{2,4}|\d{6}", left_tokens[-1]):
        han_dung = left_tokens.pop()

    ten_hang = " ".join(left_tokens).strip()
    if len(ten_hang) < 2:
        return None

    sl, gia, truoc_thue, vat, tien_thue, tien = _repair_invoice_row_numbers(
        sl_val=sl,
        gia_val=gia,
        truoc_thue_val=truoc_thue,
        vat_val=vat,
        tien_thue_val=tien_thue,
        tien_val=tien,
    )

    return _build_local_extracted_item(
        ten_hang=ten_hang,
        so_lo="",
        han_dung=han_dung,
        don_vi=dvt_raw,
        so_luong=sl,
        don_gia=gia,
        truoc_thue=truoc_thue,
        vat_percent=vat,
        tien_thue=tien_thue,
        thanh_tien=tien,
    )


def extract_invoice_with_local_ocr(image_path: Path) -> tuple[VisionInvoiceExtraction, str, int]:
    """Auto-orient image, run local Windows OCR, and return (extraction, raw_json, rotated_deg)."""
    words, gray_img, rotated_deg = auto_orient_and_ocr(image_path)
    rows = group_words_into_rows(words)
    data_start_idx, bounds = _detect_bilingual_header_columns(rows, gray_img)

    supplier_name = ""
    invoice_number = ""
    invoice_date = ""
    invoice_total = 0.0

    meta_end = data_start_idx if data_start_idx != -1 else min(7, len(rows))
    for row in rows[:meta_end]:
        line_text = " ".join(w.text for w in row).strip()
        line_norm = normalize_fuzzy_key(line_text)
        if not supplier_name and len(line_text) >= 5 and "hoa don" not in line_norm:
            supplier_name = line_text
        if not invoice_number:
            m_no = re.search(r"(?:so|no)[:\s.#-]*([A-Z0-9/-]{3,})", line_text, flags=re.IGNORECASE)
            if m_no and "tax" not in line_norm and "account" not in line_norm:
                invoice_number = m_no.group(1)
        if not invoice_date:
            m_date = re.search(r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b", line_text)
            if m_date:
                invoice_date = m_date.group(1)

    items: list[VisionExtractedItem] = []
    if bounds:
        items, invoice_total = _extract_rows_with_bounds(
            data_rows=rows[data_start_idx:],
            bounds=bounds,
            image_path=image_path,
            gray_shape=(int(gray_img.shape[0]), int(gray_img.shape[1])),
        )
    else:
        for row in rows:
            line_text = " ".join(w.text for w in row).strip()
            line_norm = normalize_fuzzy_key(line_text)
            if _is_header_or_column_index_row(row, line_norm):
                continue
            if _is_summary_row(line_norm, line_text):
                collapsed_line = re.sub(r"(?<=\d)(?:[.,-]\s*|\s+)(\d{3})\b", r".\1", line_text)
                nums = re.findall(r"[\d.,]{4,}", collapsed_line)
                if nums:
                    tot = _parse_money_token(nums[-1])
                    if tot is not None:
                        invoice_total = tot
                continue
            item = _extract_item_heuristic(row)
            if item is not None:
                items.append(item)

    if invoice_total == 0.0 and items:
        invoice_total = round(sum(item.thanh_tien_sau_vat for item in items), 2)

    if not items:
        items.append(
            _build_local_extracted_item(
                ten_hang="Chưa tách được dòng hàng — hãy đối chiếu ảnh bên trái và sửa trực tiếp",
                so_lo="",
                han_dung="",
                don_vi="",
                so_luong=0.0,
                don_gia=0.0,
                truoc_thue=0.0,
                vat_percent=0.0,
                tien_thue=0.0,
                thanh_tien=0.0,
            )
        )

    extraction = VisionInvoiceExtraction(
        supplier_name=supplier_name,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        invoice_total_after_vat=invoice_total,
        items=items,
    )
    return extraction, extraction.model_dump_json(), rotated_deg
