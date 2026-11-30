"""Stage WebP previews and archive the exact JPEGs before freeing disk space."""

import argparse
import hashlib
import json
import re
from contextlib import nullcontext
from io import BytesIO
from itertools import islice
from pathlib import Path

from PIL import Image, ImageOps

from app.media import preview_webp, write_preview_bytes

JPEG_NAME = re.compile(r"[1-9][0-9]*\.jpg")
MANIFEST = "replacements.json"


def checksum(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def webp_replacement(jpeg: bytes) -> bytes | None:
    with Image.open(BytesIO(jpeg)) as image:
        if image.format != "JPEG":
            raise ValueError("Expected JPEG")
        frame = ImageOps.exif_transpose(image)
        size = frame.size
        webp = preview_webp(frame)
    if len(webp) >= len(jpeg):
        return None
    with Image.open(BytesIO(webp)) as image:
        image.load()
        if image.format != "WEBP" or image.size != size:
            raise ValueError("Replacement has an unexpected format or dimensions")
    return webp


def stage_previews(directory, archive=None, limit=None, lock=lambda _id: nullcontext()):
    staged = read_manifest(directory, archive) if archive is not None else {}
    paths = sorted(path for path in directory.iterdir() if JPEG_NAME.fullmatch(path.name))
    results = {}
    skipped = 0
    for path in islice(paths, limit):
        try:
            with lock(int(path.stem)):
                if path.is_symlink():
                    raise ValueError("Preview is a symbolic link")
                jpeg = path.read_bytes()
                webp = webp_replacement(jpeg)
                if webp is None:
                    skipped += 1
                    continue
                if archive is not None:
                    save_exact(archive / path.name, jpeg)
                    save_exact(path.with_suffix(".webp"), webp)
                results[path.name] = {
                    "jpeg_sha256": checksum(jpeg), "webp_sha256": checksum(webp),
                    "jpeg_bytes": len(jpeg), "webp_bytes": len(webp),
                }
        except (OSError, ValueError) as exc:
            skipped += 1
            print(f"{path.name}: {exc}")
    if archive is not None:
        staged.update(results)
        manifest = {"directory": str(directory.resolve()), "files": staged}
        write_preview_bytes(archive / MANIFEST, json.dumps(manifest).encode())
    return results, skipped


def save_exact(path, content):
    try:
        write_preview_bytes(path, content, replace=False)
    except FileExistsError:
        if path.is_symlink() or path.read_bytes() != content:
            raise ValueError(f"Existing file differs: {path.name}") from None


def read_manifest(directory, archive, *, required=False):
    path = archive / MANIFEST
    try:
        manifest = json.loads(path.read_text())
    except FileNotFoundError:
        if required:
            raise
        return {}
    if manifest["directory"] != str(directory.resolve()):
        raise ValueError("Archive was staged for a different preview directory")
    return manifest["files"]


def free_space(directory, archive, lock=lambda _id: nullcontext()):
    records = read_manifest(directory, archive, required=True)
    released = count = skipped = 0
    for name, record in records.items():
        if not JPEG_NAME.fullmatch(name):
            raise ValueError(f"Unexpected preview filename: {name}")
        path = directory / name
        with lock(int(path.stem)):
            if not path.exists():
                continue
            try:
                backup = archive / name
                replacement = path.with_suffix(".webp")
                jpeg_hash = record["jpeg_sha256"]
                if (any(item.is_symlink() for item in (path, backup, replacement))
                        or checksum(backup.read_bytes()) != jpeg_hash
                        or checksum(replacement.read_bytes()) != record["webp_sha256"]
                        or checksum(path.read_bytes()) != jpeg_hash):
                    raise ValueError("Backup, JPEG or WebP differs from the staged files")
                path.unlink()
                released += record["jpeg_bytes"]
                count += 1
            except (OSError, ValueError) as exc:
                skipped += 1
                print(f"{name}: {exc}")
    return count, released, skipped


def run(args, lock):
    from app.config import settings

    directory = settings().data_dir / "previews"
    archive = args.archive_dir
    if archive is not None:
        archive = archive.resolve()
        if archive == directory.resolve() or directory.resolve() in archive.parents:
            raise SystemExit("Папка архива должна находиться вне previews")
        if not args.free_space:
            archive.mkdir(parents=True, exist_ok=True)
    if args.free_space:
        count, released, skipped = free_space(directory, archive, lock)
        print(f"Освобождено в previews: {released:,} байт, файлов: {count}, пропущено: {skipped}")
        return
    results, skipped = stage_previews(directory, archive, args.limit, lock)
    before = sum(record["jpeg_bytes"] for record in results.values())
    after = sum(record["webp_bytes"] for record in results.values())
    print(f"Превью: {len(results)}, JPEG: {before:,} байт, WebP: {after:,} байт, пропущено: {skipped}")


def main():
    parser = argparse.ArgumentParser(description="Конвертация локальных превью в WebP")
    parser.add_argument("--organization", help="Организация с отдельным томом данных")
    parser.add_argument("--archive-dir", type=Path, help="Папка для точных копий JPEG и журнала замены")
    parser.add_argument("--free-space", action="store_true", help="Убрать JPEG, для которых проверены архив и замена")
    parser.add_argument("--limit", type=int, help="Обработать не более указанного числа превью")
    args = parser.parse_args()
    if args.free_space and (args.archive_dir is None or args.limit is not None):
        parser.error("--free-space требует --archive-dir и использует журнал замены")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit должен быть положительным")

    from app.processing import photo_lock

    lock = photo_lock if args.archive_dir is not None else lambda _id: nullcontext()
    if args.organization is None:
        run(args, lock)
        return
    from app.models import Organization
    from app.organization_context import organization_scope
    from app.organization_registry import control_session, scope_for

    with control_session() as db:
        record = db.get(Organization, args.organization)
        if record is None:
            raise SystemExit("Организация не найдена")
        scope = scope_for(record)
    with organization_scope(scope):
        run(args, lock)


if __name__ == "__main__":
    main()
