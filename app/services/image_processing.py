"""Image validation, EXIF orientation normalization, rotation, and base64 encoding."""

import base64
from io import BytesIO
from pathlib import Path
import uuid
from PIL import Image, ImageOps, UnidentifiedImageError


def save_and_normalize_uploaded_image(
    raw_bytes: bytes,
    original_filename: str,
    uploads_dir: Path,
) -> str:
    """Validate uploaded image bytes, apply EXIF upright rotation, and save to uploads_dir."""
    if not raw_bytes:
        raise ValueError(f"Uploaded image '{original_filename}' is empty (0 bytes).")

    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise ValueError(
            f"File '{original_filename}' is not a supported image format: {exc}"
        ) from exc

    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            upright = ImageOps.exif_transpose(img)
            if upright.mode != "RGB":
                upright = upright.convert("RGB")

            stored_name = f"{uuid.uuid4().hex}.jpg"
            target_path = uploads_dir / stored_name
            upright.save(target_path, format="JPEG", quality=92)
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise ValueError(
            f"File '{original_filename}' is corrupted or incomplete and cannot be decoded: {exc}"
        ) from exc
    return stored_name


def rotate_stored_image(image_path: Path, clockwise_degrees: int) -> None:
    """Rotate a stored invoice image clockwise by 90, 180, or 270 degrees."""
    normalized_cw = clockwise_degrees % 360
    if normalized_cw == 0:
        return
    if normalized_cw not in (90, 180, 270):
        raise ValueError(f"Rotation must be 90, 180, or 270 degrees, got {clockwise_degrees}.")
    if not image_path.exists():
        raise FileNotFoundError(f"Invoice image not found at '{image_path}'.")

    with Image.open(image_path) as img:
        # PIL rotate() is counter-clockwise, so clockwise 90 == -90.
        rotated = img.rotate(-normalized_cw, expand=True)
        if rotated.mode != "RGB":
            rotated = rotated.convert("RGB")
        rotated.save(image_path, format="JPEG", quality=92)


def encode_image_for_vision(image_path: Path, max_dimension: int) -> tuple[str, str]:
    """Load an invoice image, downscale if oversized, and return (base64_data, mime_type)."""
    if not image_path.exists():
        raise FileNotFoundError(f"Invoice image not found at '{image_path}'.")

    with Image.open(image_path) as img:
        working = img.convert("RGB")
        width, height = working.size
        if max(width, height) > max_dimension:
            working.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
        buffer = BytesIO()
        working.save(buffer, format="JPEG", quality=90)
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return encoded, "image/jpeg"
