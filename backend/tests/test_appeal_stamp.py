from uuid import uuid4

from app.appeal_stamp import recognize_next
from app.domain import now
from app.models import AppealPhoto, CitizenAppeal


def test_only_original_stamp_sets_photo_location(db, monkeypatch):
    appeal = CitizenAppeal(city="Город", address="Вручную", place="", category="", description="Работы",
                           photo_count=2, latitude=60, longitude=70)
    db.add(appeal)
    db.flush()
    photos = [AppealPhoto(id=str(uuid4()), appeal_id=appeal.id, position=i, original=content,
                          stamped=b"60 N 70 E", preview=b"", width=100, height=100,
                          captured_at=now(), position_at=now(), accuracy=0, latitude=60, longitude=70)
              for i, content in enumerate([b"61.12 N 72.34 E", b"no stamp"])]
    db.add_all(photos)
    db.commit()
    monkeypatch.setattr("app.appeal_stamp.LocalOCR.recognize", lambda self, path: path.read_text())
    assert recognize_next() and recognize_next()
    assert not recognize_next()
    db.expire_all()
    assert [(p.stamp_latitude, p.stamp_longitude) for p in photos] == [(61.12, 72.34), (None, None)]
    assert (appeal.latitude, appeal.longitude) == (60, 70)
