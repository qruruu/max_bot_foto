from io import BytesIO
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.media import media_path, preview_path, write_preview
from app.photo_downloads import PhotoArchiveResponse, photo_files
from app.preview_conversion import free_space, stage_previews


def test_new_preview_uses_webp_and_legacy_jpeg_remains_readable(monkeypatch):
    from app.api import preview

    legacy = media_path(1, preview=True)
    Image.new("RGB", (600, 400), "blue").save(legacy)
    original = media_path(2)
    Image.new("RGB", (1600, 800), "green").save(original, format="WEBP")
    original_bytes = original.read_bytes()

    write_preview(2, original)

    assert media_path(1, preview=True) == legacy
    assert original.read_bytes() == original_bytes
    webp = media_path(2, preview=True)
    assert webp.suffix == ".webp"
    with Image.open(webp) as image:
        assert image.format == "WEBP" and image.size == (1400, 700)
        image.load()

    monkeypatch.setattr("app.api.require_photo", lambda _db, _photo_id, _user: None)
    app = FastAPI()

    @app.get("/preview/{photo_id}")
    def preview_route(photo_id: int):
        return preview(photo_id, None, None)

    client = TestClient(app)
    for photo_id, media_type, format in ((1, "image/jpeg", "JPEG"), (2, "image/webp", "WEBP")):
        response = client.get(f"/preview/{photo_id}")
        assert response.status_code == 200 and response.headers["content-type"] == media_type
        with Image.open(BytesIO(response.content)) as image:
            assert image.format == format


def test_archive_download_preserves_each_preview_format(monkeypatch):
    jpeg = media_path(1, preview=True)
    Image.new("RGB", (40, 40), "red").save(jpeg)
    write_preview(2, jpeg)
    data_dir = jpeg.parent.parent
    monkeypatch.setattr("app.photo_downloads.photo_batch", lambda _engine, _user, _body, after: [1, 2] if not after else [])
    entries = list(photo_files(None, None, None, data_dir))
    app = FastAPI()

    @app.get("/download/{mode}")
    def download(mode: str):
        return PhotoArchiveResponse(entries, BytesIO(), single=entries[1] if mode == "single" else None)

    client = TestClient(app)
    single = client.get("/download/single")
    assert single.status_code == 200 and single.headers["content-type"] == "image/webp"
    assert 'filename="photo-2.webp"' in single.headers["content-disposition"]
    assert single.content == media_path(2, preview=True).read_bytes()
    archive = client.get("/download/zip")
    with ZipFile(BytesIO(archive.content)) as files:
        assert files.namelist() == ["photo-1.jpg", "photo-2.webp"]
        for name, path in entries:
            assert files.read(name) == path.read_bytes()


def test_replacement_requires_a_verified_webp_and_exact_jpeg_backup(tmp_path):
    legacy = media_path(1, preview=True)
    Image.new("RGB", (1200, 800), "green").save(legacy, quality=95)
    original_jpeg = legacy.read_bytes()
    original = media_path(1)
    original.write_bytes(b"original left alone")
    archive = tmp_path / "backup"
    archive.mkdir()

    estimate, skipped = stage_previews(legacy.parent)
    assert estimate[legacy.name]["webp_bytes"] < len(original_jpeg)
    assert skipped == 0 and preview_path(legacy.parent.parent, 1) == legacy
    assert stage_previews(legacy.parent, archive) == (estimate, 0)
    replacement = preview_path(legacy.parent.parent, 1)
    webp = replacement.read_bytes()
    assert legacy.read_bytes() == (archive / legacy.name).read_bytes() == original_jpeg

    replacement.write_bytes(b"damaged")
    assert free_space(legacy.parent, archive) == (0, 0, 1)
    assert legacy.read_bytes() == original_jpeg
    replacement.write_bytes(webp)
    (archive / legacy.name).write_bytes(b"wrong backup")
    assert free_space(legacy.parent, archive) == (0, 0, 1)
    assert legacy.read_bytes() == original_jpeg
    (archive / legacy.name).write_bytes(original_jpeg)
    assert free_space(legacy.parent, archive) == (1, len(original_jpeg), 0)
    assert not legacy.exists() and replacement.read_bytes() == webp
    assert (archive / legacy.name).read_bytes() == original_jpeg
    assert original.read_bytes() == b"original left alone"
    assert free_space(legacy.parent, archive) == (0, 0, 0)
