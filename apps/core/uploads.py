"""Kiểm tra và nén file tải lên (dùng chung: tài liệu, ảnh CCCD, ảnh đại diện, logo / ảnh nền công ty).

- Giới hạn dung lượng: file thường ≤ MAX_UPLOAD_MB, ảnh gốc ≤ MAX_IMAGE_UPLOAD_MB (trước khi nén).
- Chặn đuôi file nguy hiểm (html, svg, js, exe, …): tải về / mở inline có thể chạy mã trên trình duyệt / máy.
- Ảnh: xoay theo EXIF, thu cạnh dài về IMAGE_MAX_SIDE, nén JPEG IMAGE_QUALITY (ảnh trong suốt giữ PNG),
  bỏ metadata (vị trí GPS, máy chụp). Ảnh quá IMAGE_MAX_PIXELS điểm ảnh bị từ chối (chống "bom giải nén").
  GIF động giữ nguyên. Nén ra lớn hơn file gốc thì giữ file gốc.
"""

from __future__ import annotations

import io
import os

from django.conf import settings
from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError
from rest_framework.exceptions import ValidationError

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
BLOCKED_EXTS = {
    ".html", ".htm", ".xhtml", ".shtml", ".svg", ".svgz", ".xml", ".js", ".mjs", ".css", ".php", ".phtml", ".jsp",
    ".asp", ".aspx", ".cgi", ".pl", ".py", ".sh", ".bash", ".ps1", ".bat", ".cmd", ".com", ".exe", ".msi", ".dll",
    ".scr", ".jar", ".vbs", ".wsf", ".hta", ".lnk", ".reg", ".apk", ".app", ".swf",
}


def _err(field: str | None, message: str) -> ValidationError:
    """Trong validate_<field> của serializer (field=None) DRF tự gắn lỗi vào đúng field."""
    return ValidationError({field: message} if field else message)


def _mb(name: str, default: int) -> int:
    return int(getattr(settings, name, default)) * 1024 * 1024


def is_image(f) -> bool:
    ext = os.path.splitext(getattr(f, "name", "") or "")[1].lower()
    return ext in IMAGE_EXTS or (getattr(f, "content_type", "") or "").startswith("image/")


def check_upload(f, field: str | None = "file") -> None:
    """Đuôi file và dung lượng tối đa (ảnh được phép lớn hơn một chút vì sẽ nén lại)."""
    ext = os.path.splitext(getattr(f, "name", "") or "")[1].lower()
    if ext in BLOCKED_EXTS:
        raise _err(field, f"Không cho tải lên file {ext}.")
    image = is_image(f)
    limit = _mb("MAX_IMAGE_UPLOAD_MB", 15) if image else _mb("MAX_UPLOAD_MB", 20)
    if f.size > limit:
        raise _err(field, f"{'Ảnh' if image else 'File'} vượt quá {limit // (1024 * 1024)} MB.")


def optimize_image(f, *, max_side: int | None = None, quality: int | None = None, strict: bool = False,
                   field: str | None = "file"):
    """Trả về file ảnh đã nén (ContentFile, có .content_type) hoặc chính `f` nếu không cần / không nén được.

    strict=True (ảnh CCCD, ảnh đại diện, logo): file không đọc được như ảnh → báo lỗi thay vì lưu nguyên."""
    max_side = max_side or getattr(settings, "IMAGE_MAX_SIDE", 2048)
    quality = quality or getattr(settings, "IMAGE_QUALITY", 82)
    max_pixels = getattr(settings, "IMAGE_MAX_PIXELS", 50_000_000)
    try:
        if getattr(f, "optimized", False):
            return f
        f.seek(0)
        img = Image.open(f)
        width, height = img.size
        if width * height > max_pixels:
            raise _err(field, f"Ảnh quá lớn ({width}×{height}). Tối đa {max_pixels // 1_000_000} megapixel.")
        if img.format == "GIF" and getattr(img, "is_animated", False):
            f.seek(0)
            return f
        img.load()
    except ValidationError:
        raise
    except Image.DecompressionBombError as exc:
        raise _err(field, f"Ảnh quá lớn. Tối đa {max_pixels // 1_000_000} megapixel.") from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        if strict:
            raise _err(field, "File ảnh hỏng hoặc không đúng định dạng (PNG, JPG, WEBP, GIF).") from exc
        f.seek(0)
        return f

    original_format = img.format
    img = ImageOps.exif_transpose(img)
    resized = max(img.size) > max_side
    if resized:
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

    has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
    out = io.BytesIO()
    stem = os.path.splitext(os.path.basename(getattr(f, "name", "") or "image"))[0] or "image"
    if has_alpha:
        img.convert("RGBA").save(out, "PNG", optimize=True)
        ext, ctype = ".png", "image/png"
    else:
        img.convert("RGB").save(out, "JPEG", quality=quality, optimize=True, progressive=True)
        ext, ctype = ".jpg", "image/jpeg"

    if not resized and out.tell() >= f.size and original_format in ("JPEG", "PNG"):
        f.seek(0)
        f.optimized = True
        return f  # đã đủ nhỏ, nén lại chỉ làm xấu ảnh
    result = ContentFile(out.getvalue(), name=f"{stem[:200]}{ext}")
    result.content_type = ctype
    result.optimized = True
    return result


def prepare_upload(f, *, strict_image: bool = False, max_side: int | None = None, field: str | None = "file"):
    """check_upload + nén nếu là ảnh. Dùng ở mọi chỗ nhận file từ người dùng."""
    check_upload(f, field)
    if is_image(f) or strict_image:
        return optimize_image(f, max_side=max_side, strict=strict_image, field=field)
    return f
