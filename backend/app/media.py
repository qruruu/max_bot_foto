import hashlib
import os
import warnings
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from app.config import settings

register_heif_opener()
FORMATS = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG": (".png", "image/png"),
    "GIF": (".gif", "image/gif"),
    "TIFF": (".tiff", "image/tiff"),
    "BMP": (".bmp", "image/bmp"),
    "HEIF": (".heic", "image/heic"),
    "WEBP": (".webp", "image/webp"),
}


class InvalidImage(ValueError):
    pass


def inspect_image(path: Path) -> tuple[str, str]:
    Image.MAX_IMAGE_PIXELS = settings().max_image_pixels
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as img:
                fmt = img.format
                if fmt not in FORMATS or img.width * img.height > settings().max_image_pixels:
                    raise InvalidImage("Unsupported or oversized image")
                img.seek(0)
                img.load()
                return FORMATS[fmt]
    except (
        OSError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise InvalidImage("Unreadable image") from exc


def analysis_image(path: Path, max_size: int = 2400) -> Image.Image:
    with Image.open(path) as img:
        img.seek(0)
        frame = ImageOps.exif_transpose(img).convert("RGB")
        frame.thumbnail((max_size, max_size))
        return frame.copy()


def analysis_jpeg(path: Path) -> bytes:
    buf = BytesIO()
    analysis_image(path).save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def media_path(photo_id: int, preview: bool = False) -> Path:
    data_dir = settings().data_dir
    path = preview_path(data_dir, photo_id) if preview else data_dir / "spool" / f"{photo_id}.original"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def preview_path(data_dir: Path, photo_id: int) -> Path:
    path = data_dir / "previews" / f"{photo_id}.webp"
    return path if path.is_file() else path.with_suffix(".jpg")


def preview_media_type(path: Path) -> str:
    return "image/webp" if path.suffix == ".webp" else "image/jpeg"


def preview_webp(image: Image.Image) -> bytes:
    with BytesIO() as output:
        image.save(output, format="WEBP", quality=85, method=4)
        return output.getvalue()


def write_preview(photo_id: int, original: Path):
    target = media_path(photo_id, preview=True).with_suffix(".webp")
    write_preview_bytes(target, preview_webp(analysis_image(original, 1400)))


def write_preview_bytes(target: Path, content: bytes, *, replace: bool = True):
    with NamedTemporaryFile(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp", delete=False) as temp:
        try:
            path = Path(temp.name)
            temp.write(content)
            temp.flush()
            os.fsync(temp.fileno())
            if replace:
                os.replace(path, target)
            else:
                os.link(path, target)
        finally:
            path.unlink(missing_ok=True)
    directory = os.open(target.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def digest_file(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()
