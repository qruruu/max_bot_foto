"""Read the original frame, before any application-generated location stamp."""
from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import select, update

from app.domain import now
from app.models import AppealPhoto
from app.ocr import LocalOCR
from app.organization_registry import control_session
from app.parsers import CoordinateParser


def recognize_next():
    with control_session() as db:
        photo = db.scalar(select(AppealPhoto).where(AppealPhoto.stamp_due_at <= now())
                          .order_by(AppealPhoto.stamp_due_at, AppealPhoto.id).limit(1)
                          .with_for_update(skip_locked=True))
        if photo is None:
            return False
        photo_id, original = photo.id, photo.original
        lease = now() + timedelta(minutes=10)
        photo.stamp_due_at = lease
        db.commit()

    with NamedTemporaryFile(suffix=".jpg") as frame:
        frame.write(original)
        frame.flush()
        result = CoordinateParser().parse(LocalOCR().recognize(Path(frame.name)))
    with control_session() as db:
        db.execute(update(AppealPhoto).where(AppealPhoto.id == photo_id, AppealPhoto.stamp_due_at == lease)
                   .values(stamp_latitude=result.latitude, stamp_longitude=result.longitude, stamp_due_at=None))
        db.commit()
    return True
