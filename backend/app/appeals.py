"""Organization appeal inbox, receipt recovery and authenticated access boundaries."""

import secrets
from contextlib import contextmanager
from datetime import date, timedelta
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import AwareDatetime, Field, model_validator
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import load_only

from app import appeal_reporting as reporting
from app.appeal_archive import archived_condition, is_archived
from app.appeal_catalog import organization_catalog, public_organizations
from app.appeal_events import unanswered_comments
from app.appeal_images import MAX_PHOTO_BYTES, MAX_PHOTOS
from app.appeal_photo_download import ResponsePhotoIds, response_photo_download
from app.appeal_search import appeal_search
from app.appeal_statuses import DECISION_STATUSES, AppealStatus, is_final
from app.appeal_task_sharing import (
    AppealShareInput,
    load_tasks,
    recipient,
    save_task_messages,
    search_targets,
    staff_targets,
)
from app.auth import CurrentUser, Db, is_platform_owner
from app.config import base_settings
from app.domain import audit, now
from app.models import (
    AppealCaptureSession,
    AppealFile,
    AppealPhoto,
    AppealRateLimit,
    Audit,
    CitizenAppeal,
    InspectionMessage,
    OperatorMessage,
    Organization,
    PlatformOwner,
)
from app.permissions import Permission, has_permission
from app.organization_context import current_organization, workspace_url
from app.organization_registry import control_session
from app.schemas import StrictModel

public_router = APIRouter(prefix="/api/public/appeals", tags=["citizen appeals"])
owner_router = APIRouter(prefix="/api/platform/appeals", tags=["owner appeals"])
organization_router = APIRouter(prefix="/api/appeals", tags=["organization appeals"])
CATEGORIES = {
    "waste": "Мусор и урны", "cleaning": "Уборка территории", "landscaping": "Деревья и озеленение",
    "roads": "Дороги и тротуары", "lighting": "Освещение", "playgrounds": "Детские и спортивные площадки",
    "building": "Дом и подъезд", "other": "Другая проблема",
}


class Capture(StrictModel):
    captured_at: AwareDatetime
    position_at: AwareDatetime
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    accuracy: float = Field(gt=0, le=100, allow_inf_nan=False)

    @model_validator(mode="after")
    def fresh_position(self):
        if abs((self.captured_at - self.position_at).total_seconds()) > 15:
            raise ValueError("Дождитесь свежего местоположения и сделайте снимок ещё раз")
        return self


class OwnerEdit(StrictModel):
    status: AppealStatus
    owner_note: str = Field(max_length=4000)
    expected_version: int = Field(ge=1)
    category: str | None = Field(default=None, max_length=60)
    subject: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, min_length=1, max_length=4000)
    due_date: date | None = None


def require_appeal_access(user: CurrentUser):
    organization = current_organization()
    if (organization and user.role not in {"ADMIN_OPERATOR", "OPERATOR"}) or (not organization and not is_platform_owner(user)):
        raise HTTPException(403, "Обращения доступны администраторам выбранной организации")
    return user


AppealReader = Annotated[object, Depends(require_appeal_access)]


def appeal_conditions(user=None, *, assigned_only=False):
    organization = current_organization()
    conditions = [CitizenAppeal.organization_id == organization.id] if organization else []
    if user and user.role == "OPERATOR" and (assigned_only or not organization or not has_permission(user, Permission.APPEALS_VIEW_ALL)):
        from app.models import AppealTask
        latest = select(func.max(AppealTask.id)).where(AppealTask.appeal_id == CitizenAppeal.id).correlate(CitizenAppeal).scalar_subquery()
        from sqlalchemy.orm import aliased
        child = aliased(CitizenAppeal)
        conditions.append(~select(child.id).where(child.parent_id == CitizenAppeal.id).exists())
        conditions.append(CitizenAppeal.id.in_(select(AppealTask.appeal_id).where(
            AppealTask.id == latest, AppealTask.operator_id == user.id)))
    return conditions


def find_appeal(db, id, *, lock=False, user=None):
    query = select(CitizenAppeal).where(CitizenAppeal.id == id, *appeal_conditions(user, assigned_only=lock))
    if lock:
        # All writes to a child serialize against parent deadline/closure changes.
        parent_id = db.scalar(select(CitizenAppeal.parent_id).where(CitizenAppeal.id == id, *appeal_conditions(user, assigned_only=lock)))
        if parent_id:
            db.get(CitizenAppeal, parent_id, with_for_update=True)
    appeal = db.scalar(query.with_for_update() if lock else query)
    if not appeal:
        raise HTTPException(404, "Обращение не найдено")
    return appeal


def private_url(path=""):
    return workspace_url(("/api/appeals" if current_organization() else "/api/platform/appeals") + path)


def check_public_request(request):
    origins = {base_settings().app_origin.rstrip("/"), base_settings().public_appeals_origin.rstrip("/")}
    if request.headers.get("origin", "") not in origins - {""} or request.headers.get("x-appeal-request") not in {"camera", "form"}:
        raise HTTPException(403, "Откройте страницу обращений")


def public_available(db):
    if not base_settings().organizations_enabled or db.scalar(select(PlatformOwner.user_id).limit(1)) is None:
        raise HTTPException(503, "Приём обращений пока не настроен. Попробуйте позже.")


@public_router.get("/catalog")
def catalog(request: Request):
    with control_session() as db:
        public_available(db)
        rate_limit(db, request, "catalog", 120, 1)
        items = public_organizations(db)
    return {"organizations": items, "yandex_maps_api_key": base_settings().yandex_maps_api_key}


def rate_limit(db, request, kind, maximum, minutes):
    # ASGI receives the address from the trusted reverse proxy, never from arbitrary HTTP headers here.
    ip = request.client.host if request.client else "unknown"
    key = sha256((kind + ":" + ip).encode()).hexdigest()
    instant = now()
    db.execute(insert(AppealRateLimit).values(key=key, count=0, started_at=instant).on_conflict_do_nothing())
    bucket = db.scalar(select(AppealRateLimit).where(AppealRateLimit.key == key).with_for_update())
    if instant - bucket.started_at > timedelta(minutes=minutes):
        bucket.count, bucket.started_at = 0, instant
    if bucket.count >= maximum:
        db.commit()
        raise HTTPException(429, "Слишком много запросов. Попробуйте позже.", headers={"Retry-After": str(minutes * 60)})
    bucket.count += 1
    db.execute(delete(AppealRateLimit).where(AppealRateLimit.started_at < instant - timedelta(days=1)))
    db.commit()


@public_router.post("/capture-sessions", status_code=201)
def create_capture_session(request: Request):
    check_public_request(request)
    with control_session() as db:
        public_available(db)
        rate_limit(db, request, "capture", 20, 10)
        instant, token = now(), secrets.token_urlsafe(32)
        expires = instant + timedelta(minutes=30)
        db.execute(delete(AppealCaptureSession).where(AppealCaptureSession.expires_at < instant - timedelta(days=1)))
        db.add(AppealCaptureSession(token_hash=sha256(token.encode()).hexdigest(), issued_at=instant, expires_at=expires))
        db.commit()
    return {"token": token, "server_time": instant.isoformat(), "expires_at": expires.isoformat(),
            "timezone": base_settings().app_timezone,
            "max_photos": MAX_PHOTOS, "max_photo_bytes": MAX_PHOTO_BYTES}


def capture_session(token, request):
    if not token or len(token) > 100:
        raise HTTPException(422, "Откройте форму обращения и начните отправку")
    with control_session() as db:
        public_available(db)
        rate_limit(db, request, "submit", 20, 60)
        session = db.get(AppealCaptureSession, sha256(token.encode()).hexdigest())
        if session is None or session.expires_at < now() - (timedelta(days=1) if session.appeal_id else timedelta()):
            raise HTTPException(409, "Время отправки истекло. Повторите отправку; анкета и фотографии сохранены.")
        return session


@public_router.post("/capture-sessions/resume")
def resume_capture_session(request: Request):
    """Resync a restored mobile draft; never expose questionnaire or photo data."""
    check_public_request(request)
    token = request.headers.get("x-capture-token", "")
    if not token or len(token) > 100:
        raise HTTPException(422, "Сессия отправки не найдена")
    with control_session() as db:
        public_available(db)
        rate_limit(db, request, "resume", 120, 60)
        session = db.get(AppealCaptureSession, sha256(token.encode()).hexdigest(), with_for_update=True)
        instant = now()
        if session is None or session.expires_at < instant - timedelta(days=1):
            raise HTTPException(409, "Сессия отправки истекла. Повторите отправку; анкета и фотографии сохранены.")
        return {"token": token, "server_time": instant.isoformat(), "expires_at": session.expires_at.isoformat(),
                "timezone": base_settings().app_timezone, "expired": session.expires_at <= instant,
                "submitted": receipt(session.appeal_id) if session.appeal_id else None}


def receipt(id):
    return {"number": f"ОБ-{id:06d}", "message": "Обращение передано администраторам выбранной организации"}


@public_router.post("", status_code=201)
async def submit_appeal(request: Request):
    # Old tabs can recover an existing receipt, but cannot bypass address/map validation.
    from app.appeal_workflow import gallery_submission
    return await gallery_submission(request)


def appeal_source(appeal):
    if appeal.admin_submission_id:
        return "admin"
    return "inspector" if appeal.submitted_by_inspector_id else "signal"


def appeal_dict(appeal):
    return {"id": appeal.id, "source": appeal_source(appeal), "number": receipt(appeal.id)["number"], "is_final": is_final(appeal),
            **{key: getattr(appeal, key) for key in ("city", "address", "place", "category", "subject", "description",
                "organization_id", "organization_name", "work_type_name",
                "organization_hint", "contact", "photo_count", "status", "owner_note", "version",
                "created_at", "updated_at", "latitude", "longitude", "is_public", "public_response", "resolved_at",
                "submitted_by_inspector_id", "submitted_by_inspector_name", "archived_at", "inspector_due_date", "parent_id")}}


def photo_dict(photo):
    url = private_url(f"/{photo.appeal_id}/photos/{photo.id}")
    return {"id": photo.id, "stamp_pending": photo.stamp_due_at is not None, "preview_url": url + "?variant=preview", "url": url,
            "original_url": url + "?variant=original", **{key: getattr(photo, key) for key in (
                "captured_at", "latitude", "longitude", "stamp_latitude", "stamp_longitude", "accuracy", "width", "height")}}


@owner_router.get("")
@organization_router.get("")
def list_appeals(user: AppealReader, tenant: Db, status: AppealStatus | None = None, page: int = Query(default=1, ge=1), archived: bool = False,
                 q: str = Query(default="", max_length=200), category: str = Query(default="", max_length=60),
                 operator: str = Query(default="", max_length=100), deadline: reporting.DeadlineFilter = 'any', source: reporting.SourceFilter = 'all'):
    from app.inspection_chats import workspace_control_session

    with workspace_control_session(tenant) as db:
        conditions = appeal_conditions(user) + ([CitizenAppeal.status == status] if status else [])
        personal = archived_condition(user)
        conditions.append(personal if archived else ~personal)
        conditions.extend(appeal_search(q))
        conditions.extend(reporting.filters(category, operator, deadline, source=source))
        total = db.scalar(select(func.count()).select_from(CitizenAppeal).where(*conditions))
        rows = db.execute(select(CitizenAppeal, AppealPhoto.id).outerjoin(AppealPhoto,
            (AppealPhoto.appeal_id == CitizenAppeal.id) & (AppealPhoto.position == 0)).where(*conditions)
            .order_by(CitizenAppeal.created_at.desc(), CitizenAppeal.id.desc()).offset((page - 1) * 20).limit(20)).all()
        messages = unanswered_comments(db, [appeal.id for appeal, _ in rows], user)
        tasks = reporting.task_summaries(db, [appeal for appeal, _ in rows])
        return {"items": [{**private_appeal_dict(appeal, user), **tasks[appeal.id], "unanswered_comments": messages.get(appeal.id, 0), "preview_url":
            private_url(f"/{appeal.id}/photos/{photo_id}?variant=preview") if photo_id else None} for appeal, photo_id in rows],
            "total": total, "page": page, "page_size": 20, "categories": CATEGORIES,
            "public_url": base_settings().public_appeals_origin.rstrip("/") or "/appeals",
            "yandex_maps_api_key": base_settings().yandex_maps_api_key,
            "filter_options": reporting.options(db, appeal_conditions(user)),
            "can_manage": user.role == "ADMIN_OPERATOR", "can_execute": user.role == "OPERATOR"}


@owner_router.get("/statistics")
@organization_router.get("/statistics")
def appeal_statistics(user: AppealReader, start: date, end: date, category: str = Query(default="", max_length=60),
                      operator: str = Query(default="", max_length=100), organization: str = Query(default="", max_length=36), source: reporting.SourceFilter = 'all'):
    with control_session() as db:
        return reporting.statistics(db, appeal_conditions(user), start, end, category, operator, organization,
                                    task_operator_id=user.id if user.role == "OPERATOR" else None, source=source)


@organization_router.get("/notifications")
def appeal_notifications(user: AppealReader):
    with control_session() as db:
        conditions = appeal_conditions(user, assigned_only=True)
        conditions.append(~archived_condition(user))
        statuses = ("ASSIGNED", "IN_PROGRESS") if user.role == "OPERATOR" else ("NEW", "COMPLETED", "REJECTED", "CANCELLED")
        count = db.scalar(select(func.count()).select_from(CitizenAppeal).where(
            *conditions, CitizenAppeal.status.in_(statuses), CitizenAppeal.resolved_at.is_(None)))
        latest = db.scalar(select(func.max(CitizenAppeal.id)).where(*conditions)) or 0
        return {"new_count": count, "latest_id": latest}


@owner_router.get("/{appeal_id}")
@organization_router.get("/{appeal_id}")
def appeal_detail(appeal_id: int, user: AppealReader, tenant: Db):
    from app.inspection_chats import workspace_control_session

    with workspace_control_session(tenant) as db:
        from app.appeal_workflow import can_archive_appeal, cancelled_by_inspector, workflow_detail
        appeal = find_appeal(db, appeal_id, user=user)
        workflow = workflow_detail(db, appeal, private_url, private=True,
                                   operator_id=user.id if user.role == "OPERATOR" else None)
        may_act = user.role != "OPERATOR" or db.scalar(
            select(CitizenAppeal.id).where(CitizenAppeal.id == appeal.id, *appeal_conditions(user, assigned_only=True))
        ) is not None
        return {**private_appeal_dict(appeal, user), "personal_archived": is_archived(db, appeal, user), "unanswered_comments": unanswered_comments(db, [appeal.id], user).get(appeal.id, 0),
                **workflow,
                "can_manage": user.role == "ADMIN_OPERATOR", "can_execute": user.role == "OPERATOR" and may_act,
                "can_archive": may_act and can_archive_appeal(db, appeal),
                "cancelled_by_inspector": user.role == "ADMIN_OPERATOR" and cancelled_by_inspector(db, appeal),
                "photos": [photo_dict(photo) for photo in db.scalars(select(AppealPhoto).options(load_only(
            AppealPhoto.id, AppealPhoto.appeal_id, AppealPhoto.captured_at, AppealPhoto.latitude,
            AppealPhoto.longitude, AppealPhoto.stamp_due_at, AppealPhoto.stamp_latitude, AppealPhoto.stamp_longitude, AppealPhoto.accuracy, AppealPhoto.width, AppealPhoto.height,
        )).where(AppealPhoto.appeal_id == appeal.id).order_by(AppealPhoto.position))]}


@organization_router.get("/sharing/recipients")
def organization_share_recipients(user: AppealReader, tenant: Db, q: str = Query("", max_length=200)):
    from app.inspection_chats import workspace_control_session

    with workspace_control_session(tenant) as db:
        return search_targets(workspace_task_targets(user, tenant, db), q)


@organization_router.post("/sharing/send")
def organization_share_appeals(body: AppealShareInput, user: AppealReader, tenant: Db):
    from app.inspection_chats import admin_identity, staff_owner_identity, workspace_control_session

    with workspace_control_session(tenant) as db:
        if body.recipient not in {item["key"] for item in workspace_task_targets(user, tenant, db)}:
            raise HTTPException(404, "Получатель недоступен")
        appeals = load_tasks(db, body, appeal_conditions(user, assigned_only=True))
        if body.recipient.isdecimal():
            return save_task_messages(tenant, body, appeals, user.id, int(body.recipient), workspace=True)
        if body.recipient.startswith("i:"):
            actor, _ = admin_identity(user)
        else:
            actor, _ = staff_owner_identity(user, db)
        return save_task_messages(db, body, appeals, actor, body.recipient)


def workspace_task_targets(user, tenant, db):
    from app.inspection_chats import admin_contacts, staff_owner_identity
    from app.operator_chats import uses_workspace_inbox

    scope = current_organization()
    if scope is None:
        raise HTTPException(404)
    inspectors = [
        {"key": item["key"], "name": item["name"], "label": "Проверяющий"}
        for item in admin_contacts(db, scope.id)
    ] if user.role == "ADMIN_OPERATOR" else []
    if not uses_workspace_inbox(user):
        _, contacts = staff_owner_identity(user, db)
        primary = db.scalar(select(Organization.owner_user_id).where(Organization.legacy).limit(1))
        return [recipient(item["key"], item["name"], "OPERATOR" if item["kind"] == "Оператор" else "ADMIN_OPERATOR")
                for item in contacts if item["key"].startswith(f"a:{scope.id}:") or item["key"] == f"o:{primary}"] + inspectors
    roles = ("ADMIN_OPERATOR", "OPERATOR") if user.role == "ADMIN_OPERATOR" else ("ADMIN_OPERATOR",)
    excluded = set()
    if tenant is db:
        excluded = {str(id) for id in db.scalars(select(PlatformOwner.user_id)) if id != scope.owner_user_id}
    return [item for item in staff_targets(tenant, roles=roles, scope=scope, control=db, exclude=user.id)
            if item["key"] not in excluded] + inspectors


@contextmanager
def shared_workspace_appeal(appeal_id, user, tenant):
    from app.inspection_chats import workspace_control_session
    from app.operator_chats import uses_workspace_inbox

    scope = current_organization()
    if scope is None:
        raise HTTPException(404)
    with workspace_control_session(tenant) as db:
        identities = []
        if uses_workspace_inbox(user):
            identities.append(f"a:{scope.id}:{user.id}")
        if is_platform_owner(user):
            identities.append(f"o:{user._platform_user_id}")
            if tenant is db and not uses_workspace_inbox(user):
                identities.append(f"a:{scope.id}:{user._platform_user_id}")
        direct = uses_workspace_inbox(user) and tenant.scalar(select(OperatorMessage.id).where(
            OperatorMessage.recipient_id == user.id, OperatorMessage.shared_appeal_id == appeal_id).limit(1))
        inspection = db.scalar(select(InspectionMessage.id).where(
            InspectionMessage.recipient_key.in_(identities), InspectionMessage.shared_appeal_id == appeal_id).limit(1))
        if not (direct or inspection):
            raise HTTPException(404, "Обращение недоступно")
        appeal = db.scalar(select(CitizenAppeal).where(CitizenAppeal.id == appeal_id, CitizenAppeal.organization_id == scope.id))
        if appeal is None:
            raise HTTPException(404, "Обращение недоступно")
        yield db, appeal


@organization_router.get("/shared-view/{appeal_id}")
def workspace_shared_detail(appeal_id: int, user: AppealReader, tenant: Db):
    from app.inspections import restricted_appeal

    with shared_workspace_appeal(appeal_id, user, tenant) as (db, appeal):
        return {**restricted_appeal(db, appeal, shared_root=private_url("/shared-view")),
                "yandex_maps_api_key": base_settings().yandex_maps_api_key}


@organization_router.get("/shared-view/{appeal_id}/photos/{photo_id}")
def workspace_shared_photo(appeal_id: int, photo_id: UUID, user: AppealReader, tenant: Db,
                           variant: Literal["stamped", "preview", "original"] = "stamped"):
    from app.inspections import appeal_photo_response

    with shared_workspace_appeal(appeal_id, user, tenant) as (db, appeal):
        return appeal_photo_response(db, appeal, photo_id, variant)


@organization_router.get("/shared-view/{appeal_id}/attachments/{photo_id}")
def workspace_shared_attachment(appeal_id: int, photo_id: UUID, user: AppealReader, tenant: Db,
                                 variant: Literal["content", "preview"] = "content"):
    from app.inspections import published_attachment_response

    with shared_workspace_appeal(appeal_id, user, tenant) as (db, appeal):
        return published_attachment_response(db, appeal, photo_id, variant)


@organization_router.get("/shared-view/{appeal_id}/response-photos/download")
def workspace_shared_response_download(appeal_id: int, photo_id: ResponsePhotoIds, user: AppealReader, tenant: Db):
    with shared_workspace_appeal(appeal_id, user, tenant) as (db, appeal):
        return response_photo_download(db, appeal.id, photo_id)


@organization_router.get("/shared-view/{appeal_id}/files/{file_id}")
def workspace_shared_file(appeal_id: int, file_id: UUID, user: AppealReader, tenant: Db, preview: bool = False):
    from app.appeal_files import file_response

    with shared_workspace_appeal(appeal_id, user, tenant) as (db, appeal):
        if not db.scalar(select(AppealFile.id).where(AppealFile.id == str(file_id),
                         AppealFile.appeal_id == appeal.id, AppealFile.event_id.is_(None))):
            raise HTTPException(404)
        return file_response(db, appeal, file_id, preview=preview)


def work_types_for_appeal(db, appeal):
    organization = db.get(Organization, appeal.organization_id) if appeal.organization_id else None
    if organization is None:
        raise HTTPException(422, "У обращения не назначена организация")
    try:
        return organization_catalog(organization, public=False)["work_types"]
    except (OSError, ValueError, RuntimeError, SQLAlchemyError) as exc:
        raise HTTPException(503, "Не удалось загрузить виды работ организации. Попробуйте ещё раз.") from exc


@owner_router.get("/{appeal_id}/work-types")
@organization_router.get("/{appeal_id}/work-types")
def appeal_work_types(appeal_id: int, user: AppealReader):
    if user.role != "ADMIN_OPERATOR":
        raise HTTPException(403, "Назначать вид работ может администратор")
    with control_session() as db:
        return work_types_for_appeal(db, find_appeal(db, appeal_id, user=user))


@owner_router.get("/{appeal_id}/changes")
@organization_router.get("/{appeal_id}/changes")
def appeal_changes(appeal_id: int, user: AppealReader):
    with control_session() as db:
        appeal = find_appeal(db, appeal_id, user=user)
        rows = db.scalars(select(Audit).where(
            Audit.object_type == "citizen_appeal", Audit.object_id == appeal.id,
            Audit.action == "CITIZEN_APPEAL_UPDATED",
        ).order_by(Audit.id.desc()).limit(100))
        result = []
        for row in rows:
            before, after = row.old_value or {}, row.new_value or {}
            changes = {key: [before[key], after[key]] for key in
                       ("subject", "description", "status", "work_type_name", "owner_note", "due_date")
                       if key in before and key in after and before[key] != after[key]
                       and (key != "owner_note" or user.role == "ADMIN_OPERATOR")}
            if changes:
                result.append({"id": row.id, "at": row.at, "actor": after.get("actor_name"), "changes": changes})
        return result


@owner_router.patch("/{appeal_id}")
@organization_router.patch("/{appeal_id}")
def edit_appeal(appeal_id: int, body: OwnerEdit, user: AppealReader):
    if user.role != "ADMIN_OPERATOR":
        raise HTTPException(403, "Изменять обращение может администратор")
    with control_session() as db:
        appeal = find_appeal(db, appeal_id, lock=True)
        if ((appeal.is_public or appeal.submitted_by_inspector_id or appeal.admin_submission_id) and body.status not in {"NEW", "IN_REVIEW", "SPAM"}
                or body.status in DECISION_STATUSES - {"RESOLVED"}) and body.status != appeal.status:
            raise HTTPException(422, "Назначьте исполнителя или используйте закрытие с публичным ответом")
        if appeal.archived_at:
            raise HTTPException(409, "Сначала верните обращение из архива")
        if appeal.version != body.expected_version:
            raise HTTPException(409, "Обращение изменилось. Обновите карточку перед сохранением.")
        if appeal.parent_id and body.status != appeal.status:
            parent = db.get(CitizenAppeal, appeal.parent_id)
            if is_final(parent):
                raise HTTPException(409, "Сначала верните родительскую задачу на рассмотрение")
            if body.status in {"NEW", "IN_REVIEW"}:
                parent.status = "IN_PROGRESS"
                parent.version += 1
                parent.updated_at = now()
        if body.status != appeal.status and body.status in {"NEW", "IN_REVIEW", "SPAM"}:
            children = list(db.scalars(select(CitizenAppeal).where(CitizenAppeal.parent_id == appeal.id)))
            if any(not is_final(child) for child in children):
                raise HTTPException(409, "Родительская задача остаётся в работе до завершения подзадач")
        before = {"subject": appeal.subject, "description": appeal.description,
                  "status": appeal.status, "owner_note": appeal.owner_note,
                  "category": appeal.category, "work_type_name": appeal.work_type_name}
        if body.category is not None and body.category != appeal.category:
            work = None
            if body.category:
                work = next((item for item in work_types_for_appeal(db, appeal) if item["code"] == body.category), None)
            if body.category and work is None:
                raise HTTPException(422, "Выберите вид работ из справочника организации обращения")
            appeal.category, appeal.work_type_name = body.category, work["name"] if work else ""
        if body.subject is not None or body.description is not None:
            if appeal_source(appeal) == "signal":
                raise HTTPException(422, "Редактирование текста доступно для задач")
            for key in ("subject", "description"):
                value = getattr(body, key)
                if value is not None:
                    if not value.strip():
                        raise HTTPException(422, "Заполните название и описание задачи")
                    setattr(appeal, key, value.strip())
        appeal.status, appeal.owner_note = body.status, body.owner_note
        if before["status"] != appeal.status and appeal.status in {"NEW", "IN_REVIEW"}:
            appeal.resolved_at = None
        deadline_task = None
        if "due_date" in body.model_fields_set:
            from app.appeal_workflow import (
                active_executor_task,
                effective_due_date,
                update_executor_due_date,
                validate_executor_due_date,
            )
            deadline_task = active_executor_task(db, appeal)
            validate_executor_due_date(body.due_date, effective_due_date(db, appeal))
            before["due_date"] = deadline_task.due_date
            update_executor_due_date(db, appeal, deadline_task, user, body.due_date, standalone=False)
        from app.appeal_events import record_event
        if before["status"] != appeal.status:
            record_event(db, appeal, "STATUS", user)
        if before["owner_note"] != appeal.owner_note:
            record_event(db, appeal, "NOTE", user, comment=appeal.owner_note, visibility="ADMIN")
        if before["category"] != appeal.category:
            record_event(db, appeal, "WORK_TYPE", user,
                         comment=f'{before["work_type_name"] or "Не назначен"} → {appeal.work_type_name or "Не назначен"}')
        appeal.version += 1
        appeal.updated_at = now()
        organization = current_organization()
        audit(db, None if organization else user.id, "CITIZEN_APPEAL_UPDATED", "citizen_appeal", appeal.id, before,
              {"subject": appeal.subject, "description": appeal.description,
               "status": appeal.status, "owner_note": appeal.owner_note,
               "category": appeal.category, "work_type_name": appeal.work_type_name,
               **({"due_date": deadline_task.due_date} if deadline_task else {}),
               "organization_id": appeal.organization_id,
               "actor_user_id": user.id, "actor_name": user.name,
               "actor_organization_id": organization.id if organization else None})
        db.commit()
        return appeal_dict(appeal)


@owner_router.get("/{appeal_id}/photos/{photo_id}")
@organization_router.get("/{appeal_id}/photos/{photo_id}")
def appeal_photo(appeal_id: int, photo_id: UUID, user: AppealReader, tenant: Db,
                 variant: Literal["stamped", "preview", "original"] = "stamped"):
    from app.inspection_chats import workspace_control_session

    with workspace_control_session(tenant) as db:
        find_appeal(db, appeal_id, user=user)
        photo = db.execute(select(getattr(AppealPhoto, variant), AppealPhoto.position).where(
            AppealPhoto.id == str(photo_id), AppealPhoto.appeal_id == appeal_id)).one_or_none()
        if photo is None:
            raise HTTPException(404, "Фотография не найдена")
        content, position = photo
        return Response(content, media_type="image/jpeg", headers={
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'inline; filename="appeal-{appeal_id}-{position + 1}-{variant}.jpg"'})


def private_appeal_dict(appeal, user):
    result = appeal_dict(appeal)
    result["can_share"] = current_organization() is not None
    if user.role == "OPERATOR":
        for key in ("contact", "organization_hint", "owner_note"):
            result.pop(key, None)
    return result
