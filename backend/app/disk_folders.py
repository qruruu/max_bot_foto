"""Company folder settings, previous destinations and Disk ownership claims."""

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from fastapi import APIRouter, HTTPException
from pydantic import Field, field_validator
from sqlalchemy import String, cast, func, literal, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.auth import AdminUser, Db
from app.config import settings
from app.db import engine
from app.domain import audit, safe_component, storage_path
from app.integrations import YandexDisk
from app.models import Audit, DailyReportingSettings, DiskFolderSettings, District, ExchangeState, Job, Photo
from app.schemas import StrictModel
from app.work_types import work_catalog

router = APIRouter(prefix="/api/storage-folders", tags=["storage"])
OWNER_FILE = "_MAX_FOTO_OWNER.json"


@dataclass(frozen=True)
class DiskRoots:
    photo_root: str
    training_root: str
    spam_root: str
    exchange_root: str

    @property
    def yandex_disk_root(self):
        return self.photo_root

    @property
    def training_folder(self):
        return self.training_root

    @property
    def spam_folder(self):
        return self.spam_root

    @property
    def exchange_folder(self):
        return self.exchange_root

    def photo_roots(self):
        return (self.photo_root, self.training_root, self.spam_root)


def environment_roots():
    cfg = settings()
    return DiskRoots(cfg.yandex_disk_root, cfg.training_folder, cfg.spam_folder, cfg.exchange_folder)


def company_roots(name):
    return DiskRoots(name, name+"_TRAINING", name+"_SPAM", name+"_ARM_EXCHANGE")


def folder_sets(db):
    row = db.get(DiskFolderSettings, 1)
    return [DiskRoots(**values) for values in row.folder_sets] if row and row.folder_sets else [environment_roots()]


def current_disk_roots(db):
    return folder_sets(db)[-1]


def configured_disk_roots():
    with Session(engine()) as db:
        return current_disk_roots(db)


def known_photo_roots(db):
    return {root for group in folder_sets(db) for root in group.photo_roots()}


def roots_for_photo(db, photo):
    """Keep old photos, spam transitions and interrupted writes in their original folder family."""
    groups = folder_sets(db)
    path = photo.yandex_disk_path
    if not path:
        plan = db.scalar(select(Audit).where(
            Audit.photo_id == photo.id,
            Audit.action.in_(["STORAGE_TRANSFER_PLANNED", "TRAINING_RELOCATION_PLANNED"]),
        ).order_by(Audit.id.desc()).limit(1))
        if plan and (plan.old_value or {}).get("path") is None and (plan.new_value or {}).get("sha256") == photo.sha256:
            path = (plan.new_value or {}).get("path")
    if path:
        if ".." not in PurePosixPath(path).parts:
            for group in groups:
                if any(path.startswith(f"disk:/{root}/") for root in group.photo_roots()):
                    return group
        raise RuntimeError("INVALID_STORAGE_TRANSFER_PATH")
    return groups[-1]


def contract_archive_folder(contracts, areas, district_id):
    if not contracts:
        return None
    ids = {area["contract_id"] for area in areas if district_id in area["district_ids"]}
    matches = [c for c in contracts if c["id"] in ids]
    if not matches:
        return "Без контракта"
    if len(matches) > 1:
        return "Несколько контрактов"
    contract = matches[0]
    name = safe_component(contract["number"], 100)
    if sum(safe_component(c["number"], 100).casefold() == name.casefold() for c in contracts) > 1:
        return f"Контракт {name} [{contract['id']}]"
    return f"Контракт {name}"


def queue_contract_moves(db, before, after, version):
    old = before.get("contracts", []), before.get("areas", [])
    new = after.get("contracts", []), after.get("areas", [])
    districts = {d for areas in (old[1], new[1]) for area in areas for d in area["district_ids"]}
    changed = {d for d in districts if contract_archive_folder(*old, d) != contract_archive_folder(*new, d)}
    if bool(old[0]) != bool(new[0]):
        # First or last contract also changes the destination of unassigned photos.
        affected = or_(Photo.district_id.is_(None), Photo.district_id.not_in(districts - changed))
    elif changed:
        affected = Photo.district_id.in_(changed)
    else:
        return
    jobs = select(literal("CONTRACT_MOVE"), Photo.id,
                  literal(f"contract-move:{version}:") + cast(Photo.id, String),
                  literal("PENDING"), literal(0)).where(
        affected, Photo.cohort == "production", Photo.is_spam.is_(False),
        Photo.preview_removed_at.is_(None), Photo.sha256.is_not(None),
        or_(Photo.yandex_disk_path.is_not(None), Photo.analyzed_at.is_not(None)),
    )
    db.execute(insert(Job).from_select(
        ["kind", "object_id", "dedupe_key", "status", "attempts"], jobs
    ).on_conflict_do_nothing(index_elements=[Job.dedupe_key]))


def queue_vacated_folder(db, photo_id, source, target):
    folder = str(PurePosixPath(source).parent)
    if folder == str(PurePosixPath(target).parent) or not any(
        PurePosixPath(f"disk:/{root}") in PurePosixPath(folder).parents for root in known_photo_roots(db)
    ):
        return
    plan_id = db.scalar(select(Audit.id).where(
        Audit.photo_id == photo_id,
        Audit.action.in_(["STORAGE_TRANSFER_PLANNED", "TRAINING_RELOCATION_PLANNED"]),
        Audit.old_value["path"].as_string() == source,
    ).order_by(Audit.id.desc()).limit(1))
    if plan_id is None:
        raise RuntimeError("MISSING_STORAGE_TRANSFER_PLAN")
    key = "vacated-folder:" + hashlib.sha256(folder.encode()).hexdigest()
    job = insert(Job).values(kind="PRUNE_FOLDER", object_id=plan_id, dedupe_key=key,
                             status="PENDING", attempts=0)
    db.execute(job.on_conflict_do_update(
        index_elements=[Job.dedupe_key],
        set_={"object_id": plan_id, "status": "PENDING", "attempts": 0,
              "last_error": None, "next_run_at": func.now()},
        where=Job.status != "PENDING",
    ))


def photo_destination(db, photo):
    district = db.get(District, photo.district_id) if photo.district_id else None
    folder = None
    if photo.cohort == "production" and not photo.is_spam:
        config = db.execute(select(DailyReportingSettings.config["contracts"],
                                   DailyReportingSettings.config["areas"]).where(DailyReportingSettings.id == 1)).first()
        if config:
            folder = contract_archive_folder(config[0] or [], config[1] or [], photo.district_id)
    return storage_path(photo, district.name if district else None, work_catalog(db), roots_for_photo(db, photo), folder)


class FolderChange(StrictModel):
    photo_root: str = Field(min_length=1, max_length=100)
    version: int = Field(ge=1)

    @field_validator("photo_root")
    @classmethod
    def valid_name(cls, value):
        value = value.strip()
        if not value or value in {".", ".."}:
            raise ValueError("Укажите название папки компании")
        if any(ord(char) < 32 or ord(char) == 127 or char in '/\\:*?"<>|' for char in value):
            raise ValueError("Введите одно название папки без слешей, двоеточия и специальных символов")
        return value


def settings_dict(db):
    row = db.get(DiskFolderSettings, 1)
    return {"version": row.version if row else 1, **asdict(current_disk_roots(db))}


def claim_folders(disk, roots, instance_id):
    plans = []
    # Check every destination first. Never adopt an existing unowned archive.
    for kind, name in asdict(roots).items():
        data = json.dumps({"source_instance_id": instance_id, "purpose": kind, "schema_version": 1},
                          sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(data).hexdigest()
        target = f"disk:/{name}/{OWNER_FILE}"
        existing = disk.metadata(f"disk:/{name}")
        if existing and (existing.get("type") != "dir" or not disk.matches(target, digest)):
            raise HTTPException(409, f"Папка «{name}» уже существует и не принадлежит этой программе. Выберите другое название.")
        plans.append((target, data, digest))
    with TemporaryDirectory(prefix="max-folder-claim-") as temp:
        file = Path(temp)/OWNER_FILE
        for target, data, digest in plans:
            file.write_bytes(data)
            disk.upload(file, target, digest)


@router.get("")
def get_folder_settings(db: Db, user: AdminUser):
    return settings_dict(db)


@router.put("")
def change_folder_settings(body: FolderChange, db: Db, user: AdminUser):
    from app.exchange_housekeeping import publisher_lock
    from app.processing import storage_lock

    # Same lock order as archive organization. Each process reads settings from the DB.
    with publisher_lock(), storage_lock(shared=False):
        row = db.scalar(select(DiskFolderSettings).where(DiskFolderSettings.id == 1).with_for_update())
        if not row or row.version != body.version:
            raise HTTPException(409, "Настройки уже изменены. Обновите страницу.")
        before = settings_dict(db)
        if body.photo_root == before["photo_root"]:
            return before
        groups = folder_sets(db)
        roots = company_roots(body.photo_root)
        used = {name.casefold() for group in groups for name in asdict(group).values()}
        if any(name.casefold() in used for name in asdict(roots).values()):
            raise HTTPException(409, "Название пересекается с прежними папками этой программы. Выберите новое название.")
        state = db.get(ExchangeState, 1)
        try:
            claim_folders(YandexDisk(), roots, state.instance_id)
        except HTTPException:
            raise
        except RuntimeError as exc:
            if str(exc) == "YANDEX_DESTINATION_CONFLICT":
                raise HTTPException(409, "Папка занята другой программой. Выберите другое название.") from None
            raise HTTPException(503, "Не удалось проверить папки. Проверьте подключение Яндекс.Диска и повторите.") from None
        except Exception:
            raise HTTPException(503, "Не удалось проверить папки. Проверьте подключение Яндекс.Диска и повторите.") from None
        row.folder_sets = [asdict(group) for group in [*groups, roots]]
        row.version += 1
        after = settings_dict(db)
        audit(db, user.id, "DISK_FOLDERS_CHANGED", "disk_folder_settings", 1, before, after)
        db.commit()
        return after
