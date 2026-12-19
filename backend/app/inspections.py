"""Personal inspection access with explicit, restricted serializers at the tenant boundary."""

import json
import secrets
from contextlib import contextmanager
from datetime import date, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import Field, field_validator
from sqlalchemy import and_, delete, func, insert, literal, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, load_only

from app import appeal_reporting as reporting
from app.appeal_archive import ArchiveInput, archived_condition, is_archived, set_archived
from app.appeal_events import (
    CommentInput,
    CommentReadInput,
    add_comment,
    event_page,
    forward_targets,
    mark_comments_read,
    record_event,
    unanswered_comments,
)
from app.appeal_photo_download import (
    ResponsePhotoIds,
    attachment_bytes,
    published_chat_ids,
    response_photo_download,
)
from app.appeal_search import appeal_search
from app.appeal_statuses import AppealStatus, is_final
from app.appeal_task_sharing import (
    AppealShareInput,
    load_tasks,
    save_task_messages,
    search_targets,
    staff_targets,
)
from app.auth import AdminUser, Db, digest, hasher
from app.chat_messages import lock_chat_identity, remove_conversations
from app.config import base_settings
from app.contract_territories import contract_condition, contract_options
from app.day_verification import confirmed_condition
from app.db import database_engine
from app.domain import audit, now
from app.inspection_auth import InspectorUser, inspector_dict, lock_inspector
from app.media import media_path, preview_media_type
from app.models import (
    AppealAttachment,
    AppealFile,
    AppealPhoto,
    AppealTask,
    CitizenAppeal,
    District,
    InspectionAgency,
    InspectionGrant,
    InspectionMessage,
    InspectionQR,
    InspectionSession,
    Inspector,
    Organization,
    OrganizationLogin,
    Photo,
    User,
)
from app.organization_context import current_organization, organization_scope
from app.organization_registry import control_session, scope_for
from app.organizations import Owner
from app.photo_downloads import (
    MAX_DOWNLOAD_PHOTOS,
    PhotoArchiveResponse,
    PhotoDownloadInput,
    acquire_download,
    consume_ticket,
    finish_ticket,
    read_ticket,
    ticket_owner,
    ticket_write,
    write_ticket,
)
from app.photo_map import PAGE_SIZE as MAP_PAGE_SIZE
from app.photo_map import map_read, viewport_page
from app.photo_ordering import photo_order, photo_position, sort_keys
from app.schemas import StrictModel
from app.work_types import work_catalog

router = APIRouter(prefix="/api/inspection", tags=["inspection"])
owner_router = APIRouter(prefix="/api/platform/inspection", tags=["inspection-owner"])
admin_router = APIRouter(prefix="/api/inspection-admin", tags=["inspection-admin"])


class AgencyInput(StrictModel):
    name: str = Field(min_length=1, max_length=150)
    active: bool = True


class InspectorAppealStatusInput(StrictModel):
    status: Literal["COMPLETED", "CANCELLED"]
    expected_version: int = Field(ge=1)


AccountLogin = Annotated[str, Field(min_length=3, max_length=100, pattern=r"^[A-Za-z0-9_.@-]+$")]


class AccountInput(StrictModel):
    name: str = Field(min_length=1, max_length=150)
    login: AccountLogin
    password: str = Field(min_length=12, max_length=256)


class OwnerAccountInput(AccountInput):
    role: Literal["ADMIN", "USER"] = "ADMIN"


class AccountUpdate(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    login: AccountLogin | None = None
    active: bool | None = None
    password: str | None = Field(default=None, min_length=12, max_length=256)


def account_view(db, account):
    return inspector_dict(account, db.get(InspectionAgency, account.agency_id))


def require_available_account_login(db, login):
    if db.scalar(select(Inspector.id).where(Inspector.login == login, Inspector.deleted_at.is_(None))) or db.scalar(
        select(User.id).where(User.login == login)
    ) or db.scalar(select(OrganizationLogin.user_id).where(OrganizationLogin.login == login).limit(1)):
        raise HTTPException(409, "Этот логин уже занят")


def flush_account_login(db):
    try:
        db.flush()
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != "uq_inspectors_live_login":
            raise
        raise HTTPException(409, "Этот логин уже занят") from exc


def add_account(db, body, agency, *, creator=None, can_create_accounts=False):
    login = body.login.lower()
    require_available_account_login(db, login)
    account = Inspector(agency_id=agency, login=login, name=body.name, password_hash=hasher.hash(body.password),
                        active=True, can_create_accounts=can_create_accounts, created_by=creator)
    db.add(account)
    flush_account_login(db)
    return account


@owner_router.get("/agencies")
def agencies(db: Db, user: Owner):
    return [{"id": a.id, "name": a.name, "active": a.active,
             "accounts": db.scalar(select(func.count()).select_from(Inspector).where(Inspector.agency_id == a.id, Inspector.deleted_at.is_(None)))}
            for a in db.scalars(select(InspectionAgency).order_by(InspectionAgency.created_at, InspectionAgency.id))]


@owner_router.post("/agencies", status_code=201)
def create_agency(body: AgencyInput, db: Db, user: Owner):
    agency = InspectionAgency(id=str(uuid4()), **body.model_dump())
    db.add(agency)
    audit(db, user.id, "INSPECTION_AGENCY_CREATED", "inspection_agency", 0, None, {"id": agency.id, "name": agency.name})
    db.commit()
    return {"id": agency.id, "name": agency.name, "active": agency.active}


@owner_router.patch("/agencies/{agency_id}")
def update_agency(agency_id: UUID, body: AgencyInput, db: Db, user: Owner):
    agency = db.get(InspectionAgency, str(agency_id), with_for_update=True)
    if not agency:
        raise HTTPException(404, "Проверяющая администрация не найдена")
    agency.name, agency.active = body.name, body.active
    if not agency.active:
        db.execute(delete(InspectionSession).where(InspectionSession.inspector_id.in_(
            select(Inspector.id).where(Inspector.agency_id == agency.id))))
    audit(db, user.id, "INSPECTION_AGENCY_UPDATED", "inspection_agency", 0, None, body.model_dump() | {"id": agency.id})
    db.commit()
    return {"ok": True}


@owner_router.get("/agencies/{agency_id}/accounts")
def owner_accounts(agency_id: UUID, db: Db, user: Owner):
    return [account_view(db, a) for a in db.scalars(select(Inspector).where(
        Inspector.agency_id == str(agency_id), Inspector.deleted_at.is_(None)).order_by(Inspector.id))]


@owner_router.post("/agencies/{agency_id}/accounts", status_code=201)
def owner_create_account(agency_id: UUID, body: OwnerAccountInput, db: Db, user: Owner):
    agency = db.get(InspectionAgency, str(agency_id))
    if not agency:
        raise HTTPException(404, "Проверяющая администрация не найдена")
    account = add_account(db, body, agency.id, can_create_accounts=body.role == "ADMIN")
    audit(db, user.id, "INSPECTOR_CREATED", "inspector", account.id, None,
          {"agency_id": agency.id, "login": account.login, "can_create_accounts": account.can_create_accounts})
    db.commit()
    return account_view(db, account)


@owner_router.patch("/accounts/{account_id}")
def owner_update_account(account_id: int, body: AccountUpdate, db: Db, user: Owner):
    lock_inspector(db, account_id)
    account = db.get(Inspector, account_id, with_for_update=True)
    if not account or account.deleted_at:
        raise HTTPException(404, "Проверяющий не найден")
    previous_login = account.login
    if body.login is not None and body.login.lower() != previous_login:
        login = body.login.lower()
        require_available_account_login(db, login)
        account.login = login
        flush_account_login(db)
    for key in ("name", "active"):
        if getattr(body, key) is not None:
            setattr(account, key, getattr(body, key))
    if body.password:
        account.password_hash = hasher.hash(body.password)
    if body.password or body.active is False:
        db.execute(delete(InspectionSession).where(InspectionSession.inspector_id == account.id))
    audit(db, user.id, "INSPECTOR_UPDATED", "inspector", account.id,
          {"login": previous_login} if previous_login != account.login else None,
          {"name": account.name, "login": account.login, "active": account.active, "password_reset": bool(body.password)})
    db.commit()
    return account_view(db, account)


@owner_router.delete("/accounts/{account_id}")
def owner_delete_account(account_id: int, db: Db, user: Owner):
    lock_inspector(db, account_id)
    lock_chat_identity(db, f"i:{account_id}")
    account = db.get(Inspector, account_id, with_for_update=True)
    if not account:
        raise HTTPException(404, "Проверяющий не найден")
    if account.deleted_at is None:
        account.active = False
        account.deleted_at = now()
        db.execute(delete(InspectionSession).where(InspectionSession.inspector_id == account.id))
        db.execute(delete(InspectionGrant).where(InspectionGrant.inspector_id == account.id))
        remove_conversations(db, InspectionMessage, InspectionMessage.sender_key, InspectionMessage.recipient_key, f"i:{account.id}")
        audit(db, user.id, "INSPECTOR_DELETED", "inspector", account.id, None, None)
        db.commit()
    return {"ok": True}


@owner_router.get("/accounts/{account_id}/grants")
def owner_grants(account_id: int, db: Db, user: Owner):
    return [{"id": org.id, "name": org.name, "created_at": grant.created_at} for grant, org in db.execute(
        select(InspectionGrant, Organization).join(Organization).where(InspectionGrant.inspector_id == account_id))]


@owner_router.put("/accounts/{account_id}/grants/{organization_id}")
def owner_grant(account_id: int, organization_id: UUID, db: Db, user: Owner):
    lock_inspector(db, account_id)
    account = db.get(Inspector, account_id)
    if not account or account.deleted_at:
        raise HTTPException(404, "Проверяющий не найден")
    org = db.get(Organization, str(organization_id))
    if not org or org.status != "ACTIVE":
        raise HTTPException(404, "Организация недоступна")
    if not db.get(InspectionGrant, (account_id, org.id)):
        db.add(InspectionGrant(inspector_id=account_id, organization_id=org.id))
        audit(db, user.id, "INSPECTION_ACCESS_GRANTED", "inspector", account_id, None, {"organization_id": org.id})
    db.commit()
    return {"ok": True}


@owner_router.delete("/accounts/{account_id}/grants/{organization_id}")
def owner_revoke(account_id: int, organization_id: UUID, db: Db, user: Owner):
    lock_inspector(db, account_id)
    db.execute(delete(InspectionGrant).where(InspectionGrant.inspector_id == account_id,
                                            InspectionGrant.organization_id == str(organization_id)))
    audit(db, user.id, "INSPECTION_ACCESS_REVOKED", "inspector", account_id, None,
          {"organization_id": str(organization_id)})
    db.commit()
    return {"ok": True}


@router.get("/me")
def me(user: InspectorUser):
    return inspector_dict(user, user._agency)


@router.post("/presence")
def presence(db: Db, user: InspectorUser):
    from app.presence import mark_present

    mark_present(db, user)
    return {"ok": True}


@router.post("/logout")
def logout(request: Request, response: Response, db: Db, user: InspectorUser):
    db.delete(request.state.inspection_session)
    db.commit()
    for name in ("inspection_session", "inspection_csrf"):
        response.delete_cookie(name, path="/")
    return {"ok": True}


@router.get("/accounts")
def accounts(db: Db, user: InspectorUser):
    if not user.can_create_accounts:
        raise HTTPException(403, "Создавать аккаунты могут только проверяющие, добавленные владельцем")
    return [account_view(db, a) for a in db.scalars(select(Inspector).where(
        Inspector.created_by == user.id, Inspector.deleted_at.is_(None)).order_by(Inspector.id))]


@router.post("/accounts", status_code=201)
def create_account(body: AccountInput, db: Db, user: InspectorUser):
    if not user.can_create_accounts:
        raise HTTPException(403, "Создавать аккаунты могут только проверяющие, добавленные владельцем")
    account = add_account(db, body, user.agency_id, creator=user.id)
    grants = select(literal(account.id), InspectionGrant.organization_id).join(Organization).where(
        InspectionGrant.inspector_id == user.id, Organization.status == "ACTIVE",
    )
    db.execute(insert(InspectionGrant).from_select(["inspector_id", "organization_id"], grants))
    audit(db, None, "INSPECTOR_CREATED_BY_INSPECTOR", "inspector", account.id, None, {"created_by": user.id})
    db.commit()
    return account_view(db, account)


def issue_qr(db, organization_id):
    org = db.get(Organization, organization_id, with_for_update=True)
    if not org or org.status != "ACTIVE":
        raise HTTPException(409, "Организация недоступна")
    db.execute(update(InspectionQR).where(InspectionQR.organization_id == org.id,
                                         InspectionQR.used_by.is_(None)).values(revoked=True))
    token = secrets.token_urlsafe(32)
    expires = now() + timedelta(minutes=15)
    db.add(InspectionQR(token_hash=digest(token), organization_id=org.id, expires_at=expires, revoked=False))
    # The secret is in the fragment: it never enters access logs or Referer headers.
    url = base_settings().app_origin.rstrip("/") + "/inspection#invite=" + token
    return {"url": url, "expires_at": expires}


@owner_router.post("/organizations/{organization_id}/qr")
def owner_qr(organization_id: UUID, db: Db, user: Owner):
    result = issue_qr(db, str(organization_id))
    audit(db, user.id, "INSPECTION_QR_CREATED", "organization", 0, None, {"id": str(organization_id)})
    db.commit()
    return result


@admin_router.post("/qr")
def admin_qr(user: AdminUser):
    org = current_organization()
    if not org:
        raise HTTPException(404)
    with control_session() as db:
        result = issue_qr(db, org.id)
        audit(db, None, "INSPECTION_QR_CREATED", "organization", 0, None, {"id": org.id, "admin_id": user.id})
        db.commit()
        return result


class QRInput(StrictModel):
    token: str = Field(min_length=40, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")


@router.post("/redeem")
def redeem(body: QRInput, db: Db, user: InspectorUser):
    invitation = db.get(InspectionQR, digest(body.token), with_for_update=True)
    if not invitation or invitation.revoked or invitation.used_by is not None or invitation.expires_at <= now():
        raise HTTPException(409, "QR уже использован, заменён или истёк. Попросите новый QR организации.")
    org = db.get(Organization, invitation.organization_id)
    if not org or org.status != "ACTIVE":
        raise HTTPException(404, "Организация недоступна")
    # Lock the account as well: distinct invitations redeemed simultaneously cannot duplicate a grant.
    db.get(Inspector, user.id, with_for_update=True)
    if not db.get(InspectionGrant, (user.id, org.id)):
        db.add(InspectionGrant(inspector_id=user.id, organization_id=org.id))
    invitation.used_by, invitation.used_at = user.id, now()
    audit(db, None, "INSPECTION_ACCESS_GRANTED", "inspector", user.id, None, {"organization_id": org.id})
    db.commit()
    return {"id": org.id, "name": org.name}


@router.get("/organizations")
def organizations(db: Db, user: InspectorUser):
    return [{"id": org.id, "name": org.name, "city": org.city} for org in db.scalars(select(Organization).join(
        InspectionGrant, InspectionGrant.organization_id == Organization.id).where(
            InspectionGrant.inspector_id == user.id, Organization.status == "ACTIVE").order_by(Organization.name))]


def authorized_organization(db, user, organization_id):
    org = db.get(Organization, str(organization_id))
    if not org or org.status != "ACTIVE" or not db.get(InspectionGrant, (user.id, org.id)):
        raise HTTPException(404, "Организация недоступна. Отсканируйте её новый QR.")
    return org


@contextmanager
def tenant_reader(control, user, organization_id):
    org = authorized_organization(control, user, organization_id)
    scope = scope_for(org)
    with organization_scope(scope), Session(database_engine(scope.database_url)) as tenant:
        # Read-only at the database level as an additional boundary for the inspection service.
        tenant.execute(text("SET TRANSACTION READ ONLY"))
        yield tenant


class InspectionFilters(StrictModel):
    contract_id: str | None = Field(default=None, max_length=60)
    date_from: date | None = None
    date_to: date | None = None
    district_id: int | None = Field(default=None, ge=0)
    work_type: str | None = Field(default=None, max_length=60)
    is_defect: bool | None = None
    photo_id: int | None = Field(default=None, gt=0)
    date_basis: Literal["photo", "received"] = "photo"
    sort_order: Literal["asc", "desc"] = "desc"
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=40, ge=1, le=100)

    @field_validator("date_basis")
    @classmethod
    def use_capture_date(cls, value):
        # Old bookmarks may still specify the receipt date.
        return "photo"


def visible_photos(filters):
    stmt = select(Photo).where(Photo.cohort == "production", Photo.preview_removed_at.is_(None), confirmed_condition())
    if filters.date_from:
        stmt = stmt.where(Photo.photo_date >= filters.date_from)
    if filters.date_to:
        stmt = stmt.where(Photo.photo_date <= filters.date_to)
    if filters.photo_id:
        stmt = stmt.where(Photo.id == filters.photo_id)
    if filters.contract_id:
        stmt = stmt.where(contract_condition(filters.contract_id))
    if filters.district_id is not None:
        stmt = stmt.where(Photo.district_id == filters.district_id if filters.district_id else Photo.district_id.is_(None))
    if filters.work_type:
        stmt = stmt.where(Photo.work_type == filters.work_type if filters.work_type != "NONE" else Photo.work_type.is_(None))
    if filters.is_defect is not None:
        stmt = stmt.where(Photo.is_defect == filters.is_defect)
    return stmt


def restricted_photo(photo, districts, catalog, org_id):
    from app.catalog import work_type_label
    # An allowlist is deliberate: future operator fields must never become public here.
    result = {key: getattr(photo, key) for key in (
        "id", "photo_date", "photo_time", "received_at", "latitude", "longitude", "district_id", "work_type", "is_defect",
        "detected_address", "detected_city",
    )}
    result.update(district_name=districts.get(photo.district_id),
                  status="ACCEPTED", original_available=bool(photo.yandex_disk_path),
                  work_type_name=work_type_label(photo.work_type, photo.is_defect, catalog),
                  preview_url=f"/api/inspection/organizations/{org_id}/photos/{photo.id}/preview")
    return result


@router.get("/organizations/{organization_id}/meta")
def metadata(organization_id: UUID, db: Db, user: InspectorUser):
    with tenant_reader(db, user, organization_id) as tenant:
        from app.work_types import catalog_rows
        return {"contracts": contract_options(tenant), "districts": [{"id": d.id, "name": d.name, "active": d.active} for d in tenant.scalars(select(District).order_by(District.name))],
                "work_types": [{"code": w.code, "name": w.name, "description": w.description} for w in catalog_rows(tenant)],
                "yandex_maps_api_key": base_settings().yandex_maps_api_key,
                "timezone": base_settings().app_timezone, "today": now().astimezone(ZoneInfo(base_settings().app_timezone)).date()}


@router.get("/organizations/{organization_id}/districts")
def district_map(organization_id: UUID, db: Db, user: InspectorUser):
    with tenant_reader(db, user, organization_id) as tenant:
        return {"type": "FeatureCollection", "features": [
            {"type": "Feature", "id": id, "properties": {"id": id, "name": name, "active": active},
             "geometry": json.loads(geometry)} for id, name, active, geometry in tenant.execute(
                 select(District.id, District.name, District.active, func.ST_AsGeoJSON(District.geometry)).order_by(District.name))]}


class MapFilters(InspectionFilters):
    bounds: str | None = Field(default=None, max_length=120)
    after_id: int = Field(default=0, ge=0)
    snapshot_id: int | None = Field(default=None, ge=0)


@router.get("/organizations/{organization_id}/photos/map")
def photo_map(organization_id: UUID, db: Db, user: InspectorUser, filters: Annotated[MapFilters, Query()]):
    with tenant_reader(db, user, organization_id) as tenant, map_read(tenant):
        if filters.bounds is not None:
            return inspection_viewport(tenant, filters, organization_id)
        return inspection_map_batches(tenant, filters, organization_id)


def inspection_viewport(tenant, filters, organization_id):
    selection = visible_photos(filters).with_only_columns(
        Photo.id, Photo.longitude, Photo.latitude, Photo.photo_date, Photo.photo_time,
        Photo.received_at, Photo.work_type, Photo.is_defect, District.name.label("district_name"),
    ).outerjoin(District, District.id == Photo.district_id)
    rows = viewport_page(tenant, selection, filters.bounds, filters.after_id)
    catalog = work_catalog(tenant) if rows else {}
    from app.catalog import work_type_label

    items = [
        {**row,
         "work_type_name": work_type_label(row["work_type"], row["is_defect"], catalog),
         "preview_url": f"/api/inspection/organizations/{organization_id}/photos/{row['id']}/preview"}
        for row in rows[:MAP_PAGE_SIZE]
    ]
    return {"items": items, "summary": None, "snapshot_id": None,
            "next_after_id": items[-1]["id"] if len(rows) > MAP_PAGE_SIZE else None}


def inspection_map_batches(tenant, filters, organization_id):
    selection = visible_photos(filters)
    snapshot = filters.snapshot_id
    if snapshot is None:
        snapshot = tenant.scalar(selection.with_only_columns(func.max(Photo.id))) or 0
    selection = selection.where(Photo.id <= snapshot)
    located = Photo.latitude.between(-90, 90) & Photo.longitude.between(-180, 180)
    summary = None
    if filters.after_id == 0:
        total, count = tenant.execute(selection.with_only_columns(func.count(), func.count().filter(located))).one()
        summary = {"total": total, "located": count, "without_coordinates": total - count}
    rows = list(tenant.scalars(selection.where(located, Photo.id > filters.after_id).order_by(Photo.id).limit(1001)))
    districts = dict(tenant.execute(select(District.id, District.name)).all())
    catalog = work_catalog(tenant)
    return {"items": [restricted_photo(p, districts, catalog, str(organization_id)) for p in rows[:1000]],
            "summary": summary, "snapshot_id": snapshot,
            "next_after_id": rows[999].id if len(rows) > 1000 else None}


@router.get("/organizations/{organization_id}/photos/arrivals")
def arrivals(organization_id: UUID, db: Db, user: InspectorUser):
    from app.models import DayClosure, DayPhotoReview
    with tenant_reader(db, user, organization_id) as tenant:
        rows = tenant.scalars(visible_photos(InspectionFilters()).join(DayPhotoReview, DayPhotoReview.photo_id == Photo.id)
            .join(DayClosure, DayClosure.id == DayPhotoReview.closure_id)
            .where(DayClosure.confirmed_at > now() - timedelta(days=1)).with_only_columns(Photo.id).order_by(Photo.id))
        return {"photo_ids": list(rows)}


class InspectionPhotoListFilters(InspectionFilters):
    anchor_id: int | None = Field(default=None, gt=0)


@router.get("/organizations/{organization_id}/photos")
def photos(organization_id: UUID, db: Db, user: InspectorUser,
           filters: Annotated[InspectionPhotoListFilters, Query()]):
    with tenant_reader(db, user, organization_id) as tenant:
        stmt = visible_photos(filters)
        total = tenant.scalar(select(func.count()).select_from(stmt.subquery()))
        page = min(filters.page, max(1, (total + filters.page_size - 1) // filters.page_size))
        if filters.anchor_id and total:
            anchor = tenant.scalar(stmt.where(Photo.id == filters.anchor_id))
            if anchor is not None:
                preceding = stmt.with_only_columns(Photo.id).where(photo_position(filters, anchor, before=True))
                index = tenant.scalar(select(func.count()).select_from(preceding.subquery()))
                page = index // filters.page_size + 1
        rows = tenant.scalars(stmt.order_by(*photo_order(filters))
                              .offset((page - 1) * filters.page_size).limit(filters.page_size))
        districts = dict(tenant.execute(select(District.id, District.name)).all())
        catalog = work_catalog(tenant)
        items = [restricted_photo(p, districts, catalog, str(organization_id)) for p in rows]
        focus_id = next((item["id"] for item in items if item["id"] == filters.anchor_id), None)
        return {"items": items, "page": page, "page_size": filters.page_size, "total": total, "focus_id": focus_id}


@router.get("/organizations/{organization_id}/photos/selection")
def inspection_selection(organization_id: UUID, db: Db, user: InspectorUser,
                         filters: Annotated[InspectionFilters, Query()]):
    with tenant_reader(db, user, organization_id) as tenant:
        statement = visible_photos(filters).with_only_columns(Photo.id).where(Photo.sha256.is_not(None))
        return {"ids": list(tenant.scalars(statement.order_by(*photo_order(filters)).limit(MAX_DOWNLOAD_PHOTOS)))}


def inspection_photo_ids(tenant, ids):
    return set(tenant.scalars(visible_photos(InspectionFilters()).with_only_columns(Photo.id)
                              .where(Photo.id.in_(ids))))


class InspectionDownloadInput(StrictModel):
    ids: list[Annotated[int, Field(gt=0, lt=2**31)]] = Field(min_length=1, max_length=MAX_DOWNLOAD_PHOTOS)


@router.post("/organizations/{organization_id}/photos/downloads")
def create_inspection_download(organization_id: UUID, request: Request, body: InspectionDownloadInput,
                               db: Db, user: InspectorUser):
    selection = PhotoDownloadInput(ids=body.ids)
    with tenant_reader(db, user, organization_id) as tenant:
        if inspection_photo_ids(tenant, selection.ids) != set(selection.ids):
            raise HTTPException(404, "Одна из фотографий недоступна")
    with ticket_write():
        token = write_ticket(ticket_owner(request, user, inspection_org=organization_id), selection)
    path = f"/inspection/organizations/{organization_id}/photos/downloads/{token}"
    return {"url": "/api" + path, "status_url": path + "/status"}


@router.get("/organizations/{organization_id}/photos/downloads/{token}/status")
def inspection_download_status(organization_id: UUID, token: str, request: Request, db: Db, user: InspectorUser):
    authorized_organization(db, user, organization_id)
    return {"state": read_ticket(token, ticket_owner(request, user, inspection_org=organization_id))["state"]}


@router.get("/organizations/{organization_id}/photos/downloads/{token}")
def get_inspection_download(organization_id: UUID, token: str, request: Request, db: Db, user: InspectorUser):
    owner = ticket_owner(request, user, inspection_org=organization_id)
    lease = getattr(request.state, "photo_download_lease", None) or acquire_download()
    consumed = False
    try:
        authorized_organization(db, user, organization_id)
        selection = consume_ticket(token, owner)
        consumed = True
        with tenant_reader(db, user, organization_id) as tenant:
            if inspection_photo_ids(tenant, selection.ids) != set(selection.ids):
                raise HTTPException(404, "Одна из фотографий недоступна")
            previews = (media_path(id, preview=True) for id in selection.ids)
            files = [(f"photo-{path.name}", path) for path in previews]
            if any(not path.is_file() for _, path in files):
                raise HTTPException(404, "Одно из превью недоступно")
        return PhotoArchiveResponse(files, lease, single=files[0] if len(files) == 1 else None,
                                    complete=lambda success: finish_ticket(token, owner, success))
    except BaseException:
        lease.close()
        if consumed:
            finish_ticket(token, owner, False)
        raise


def require_visible_photo(tenant, photo_id):
    photo = tenant.scalar(visible_photos(InspectionFilters()).where(Photo.id == photo_id))
    if photo is None:
        raise HTTPException(404, "Фотография недоступна до закрытия дня или после изменения данных")
    return photo


@router.get("/organizations/{organization_id}/photos/{photo_id}")
def photo_detail(organization_id: UUID, photo_id: int, db: Db, user: InspectorUser):
    with tenant_reader(db, user, organization_id) as tenant:
        photo = require_visible_photo(tenant, photo_id)
        return restricted_photo(photo, dict(tenant.execute(select(District.id, District.name)).all()),
                                work_catalog(tenant), str(organization_id))


@router.get("/organizations/{organization_id}/photos/{photo_id}/preview")
def photo_preview(organization_id: UUID, photo_id: int, db: Db, user: InspectorUser):
    with tenant_reader(db, user, organization_id) as tenant:
        require_visible_photo(tenant, photo_id)
        path = media_path(photo_id, True)
        if not path.is_file():
            raise HTTPException(404, "Превью временно недоступно")
        return FileResponse(path, media_type=preview_media_type(path), headers={"Cache-Control": "private, no-store"})


@router.get("/organizations/{organization_id}/photos/{photo_id}/navigation")
def photo_navigation(organization_id: UUID, photo_id: int, db: Db, user: InspectorUser,
                     filters: Annotated[InspectionFilters, Query()]):
    with tenant_reader(db, user, organization_id) as tenant:
        anchor = require_visible_photo(tenant, photo_id)
        selection = visible_photos(filters)
        previous_order = [getattr(col, "desc" if direction == "asc" else "asc")().nullsfirst()
                          for col, direction in sort_keys(filters)]
        return {"next": tenant.scalar(selection.where(photo_position(filters, anchor)).with_only_columns(Photo.id)
                                       .order_by(*photo_order(filters)).limit(1)),
                "previous": tenant.scalar(selection.where(photo_position(filters, anchor, before=True)).with_only_columns(Photo.id)
                                           .order_by(*previous_order).limit(1))}


@router.get("/organizations/{organization_id}/photos/{photo_id}/original")
def original(organization_id: UUID, photo_id: int, db: Db, user: InspectorUser):
    import httpx

    from app.integrations import YandexDisk, safe_url
    with tenant_reader(db, user, organization_id) as tenant:
        photo = require_visible_photo(tenant, photo_id)
        extension = photo.extension if photo.extension in {".jpg", ".jpeg", ".png", ".webp", ".heic", ".tiff", ".gif", ".bmp"} else ".bin"
        headers = {"Cache-Control": "private, no-store", "Content-Disposition": f'inline; filename="photo-{photo.id}{extension}"'}
        local = media_path(photo.id)
        if local.is_file():
            return FileResponse(local, media_type=photo.mime_type or "application/octet-stream", headers=headers)
        if not photo.yandex_disk_path:
            raise HTTPException(404, "Оригинал пока недоступен")
        try:
            result = YandexDisk().request("GET", "/resources/download", params={"path": photo.yandex_disk_path})
            result.raise_for_status()
            url = safe_url(result.json()["href"], ("yandex.net", "yandex.ru", "yandex.com"))
            content = bytearray()
            with httpx.stream("GET", url, timeout=60, follow_redirects=False) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes(64 * 1024):
                    if len(content) + len(chunk) > base_settings().max_file_bytes:
                        raise ValueError("Original too large")
                    content.extend(chunk)
        except (httpx.HTTPError, ValueError, KeyError, RuntimeError, OSError) as exc:
            raise HTTPException(502, "Оригинал временно недоступен. Повторите позже.") from exc
        return Response(bytes(content), media_type=photo.mime_type or "application/octet-stream", headers=headers)


def inspector_agency_scope(user):
    agency_accounts = select(Inspector.id).where(Inspector.agency_id == user.agency_id)
    return CitizenAppeal.submitted_by_inspector_id.is_(None) | CitizenAppeal.submitted_by_inspector_id.in_(agency_accounts)


def inspector_appeal_scope(organization_id, user):
    return ((CitizenAppeal.organization_id == str(organization_id)) & CitizenAppeal.admin_submission_id.is_(None)
            & inspector_agency_scope(user))


def find_inspector_appeal(db, organization_id, appeal_id, user, *, lock=False):
    conditions = (CitizenAppeal.id == appeal_id, inspector_appeal_scope(organization_id, user))
    query = select(CitizenAppeal).where(*conditions)
    if lock:
        parent_id = db.scalar(select(CitizenAppeal.parent_id).where(*conditions))
        if parent_id:
            db.get(CitizenAppeal, parent_id, with_for_update=True)
        query = query.with_for_update()
    appeal = db.scalar(query)
    if not appeal:
        raise HTTPException(404, "Обращение не найдено")
    return appeal


@router.get("/appeals/notifications")
def all_appeal_notifications(db: Db, user: InspectorUser):
    allowed = select(InspectionGrant.organization_id).join(Organization, Organization.id == InspectionGrant.organization_id).where(
        InspectionGrant.inspector_id == user.id, Organization.status == "ACTIVE")
    condition = (CitizenAppeal.organization_id.in_(allowed) & ~archived_condition(user, inspector=True)
                 & CitizenAppeal.admin_submission_id.is_(None) & inspector_agency_scope(user))
    latest = db.scalar(select(CitizenAppeal).where(condition, CitizenAppeal.status == "NEW")
                       .order_by(CitizenAppeal.id.desc()).limit(1))
    return {"new_count": db.scalar(select(func.count()).select_from(CitizenAppeal).where(condition, CitizenAppeal.status == "NEW")),
            "latest_id": db.scalar(select(func.max(CitizenAppeal.id)).where(condition)) or 0,
            "organization_id": latest.organization_id if latest else None}


@router.get("/organizations/{organization_id}/appeals/recipients")
def appeal_recipients(organization_id: UUID, db: Db, user: InspectorUser):
    with tenant_reader(db, user, organization_id) as tenant:
        return list(tenant.scalars(select(User.name).where(User.active, User.role == "ADMIN_OPERATOR")
                                   .order_by(func.lower(User.name), User.id)))


@router.get("/organizations/{organization_id}/appeals/catalog")
def appeal_catalog(organization_id: UUID, db: Db, user: InspectorUser):
    from app.appeal_catalog import organization_appeal_catalog
    org = authorized_organization(db, user, organization_id)
    return {"organization": {**organization_appeal_catalog(db, org), "color": "#2563eb"},
            "yandex_maps_api_key": base_settings().yandex_maps_api_key}


def inspector_submission(db, user, organization_id, client_id):
    appeal = db.scalar(select(CitizenAppeal).where(CitizenAppeal.submitted_by_inspector_id == user.id,
                                                  CitizenAppeal.inspector_submission_id == str(client_id)))
    if appeal and appeal.organization_id != str(organization_id):
        raise HTTPException(409, "Этот номер отправки уже использован для другой организации")
    return appeal


def inspector_appeal_receipt(appeal):
    return {"id": appeal.id, "number": f"ОБ-{appeal.id:06d}", "is_public": False}


@router.get("/organizations/{organization_id}/appeals/submissions/{client_id}")
def resume_appeal_submission(organization_id: UUID, client_id: UUID, db: Db, user: InspectorUser):
    authorized_organization(db, user, organization_id)
    appeal = inspector_submission(db, user, organization_id, client_id)
    if not appeal:
        raise HTTPException(404, "Отправка ещё не подтверждена")
    return inspector_appeal_receipt(appeal)


def save_inspector_appeal(organization_id, inspector_id, body, photos, documents=None):
    from app.appeal_workflow import create_appeal
    with control_session() as db:
        # One inspector/client UUID creates one appeal, including simultaneous retries.
        actor = db.get(Inspector, inspector_id, with_for_update=True)
        agency = db.get(InspectionAgency, actor.agency_id) if actor else None
        if not actor or not actor.active or not agency or not agency.active:
            raise HTTPException(403, "Аккаунт проверяющего недоступен")
        if not db.get(InspectionGrant, (actor.id, str(organization_id)), with_for_update=True):
            raise HTTPException(404, "Нет доступа к организации")
        authorized_organization(db, actor, organization_id)
        existing = inspector_submission(db, actor, organization_id, body.client_id)
        if existing:
            return inspector_appeal_receipt(existing)
        if str(body.organization_id) != str(organization_id):
            raise HTTPException(422, "Выберите текущую организацию")
        appeal = create_appeal(db, body, photos, is_public=False, inspector=actor)
        from app.appeal_files import store_files
        store_files(db, appeal, documents or [])
        audit(db, None, "INSPECTOR_APPEAL_CREATED", "citizen_appeal", appeal.id, None,
              {"inspector_id": actor.id, "inspector_name": actor.name, "organization_id": appeal.organization_id})
        db.commit()
        return inspector_appeal_receipt(appeal)


@router.post("/organizations/{organization_id}/appeals", status_code=201)
async def create_inspector_appeal(organization_id: UUID, request: Request, db: Db, user: InspectorUser):
    from app.appeal_workflow import InspectorAppealInput, multipart
    authorized_organization(db, user, organization_id)
    documents = []
    body, photos = await multipart(request, InspectorAppealInput, require_photos=False, documents=documents)
    return await run_in_threadpool(save_inspector_appeal, organization_id, user.id, body, photos, documents)


def inspection_appeal_quick_filters():
    parent = aliased(CitizenAppeal)
    parent_deadline = select(parent.inspector_due_date).where(
        parent.id == CitizenAppeal.parent_id
    ).correlate(CitizenAppeal).scalar_subquery()
    task_deadline = select(AppealTask.due_date).where(
        AppealTask.id == reporting.latest_id(), AppealTask.status.in_(("ASSIGNED", "IN_PROGRESS"))
    ).correlate(CitizenAppeal).scalar_subquery()
    deadline = func.coalesce(parent_deadline, CitizenAppeal.inspector_due_date, task_deadline)
    active = and_(CitizenAppeal.status.in_(("NEW", "IN_REVIEW", "ASSIGNED", "IN_PROGRESS")),
                  CitizenAppeal.resolved_at.is_(None), CitizenAppeal.archived_at.is_(None))
    current_day = reporting.today()
    return deadline, {
        "result": or_(
            CitizenAppeal.status == "COMPLETED",
            func.btrim(CitizenAppeal.public_response) != "",
            select(AppealAttachment.id).where(AppealAttachment.appeal_id == CitizenAppeal.id,
                                              AppealAttachment.published).exists(),
            published_chat_ids(CitizenAppeal.id).exists(),
        ),
        "today": and_(active, deadline == current_day),
        "overdue": and_(active, deadline < current_day),
    }


@router.get("/organizations/{organization_id}/appeals")
def appeals(organization_id: UUID, db: Db, user: InspectorUser, page: int = Query(default=1, ge=1),
            status: AppealStatus | None = None,
            archived: bool = False, q: str = Query(default="", max_length=200),
            category: str = Query(default="", max_length=60), source: reporting.SourceFilter = 'all',
            quick: Literal['result', 'today', 'overdue'] | None = None):
    authorized_organization(db, user, organization_id)
    scope = inspector_appeal_scope(organization_id, user)
    condition = scope
    personal = archived_condition(user, inspector=True)
    condition = condition & (personal if archived else ~personal)
    if status:
        condition = condition & (CitizenAppeal.status == status)
    for match in appeal_search(q):
        condition = condition & match
    for match in reporting.filters(category, source=source):
        condition = condition & match
    deadline, quick_filters = inspection_appeal_quick_filters()
    counts = db.execute(select(
        *(func.count().filter(predicate).label(name) for name, predicate in quick_filters.items())
    ).select_from(CitizenAppeal).where(condition)).one()._mapping
    if quick:
        condition = condition & quick_filters[quick]
    rows = db.execute(select(CitizenAppeal, deadline, quick_filters["overdue"]).where(condition)
                      .order_by(CitizenAppeal.id.desc()).offset((page - 1) * 20).limit(20)).all()
    messages = unanswered_comments(db, [appeal.id for appeal, _, _ in rows], user, inspector=True)
    total = counts[quick] if quick else db.scalar(select(func.count()).select_from(CitizenAppeal).where(condition))
    return {"total": total, "page": page, "page_size": 20, "quick_counts": dict(counts),
            "yandex_maps_api_key": base_settings().yandex_maps_api_key,
            "public_url": base_settings().public_appeals_origin.rstrip("/") or "/appeals",
            "filter_options": reporting.options(db, [scope], show_assignments=False),
            "items": [{**restricted_appeal(db, appeal), "due_date": due, "overdue": bool(overdue),
                       "unanswered_comments": messages.get(appeal.id, 0)} for appeal, due, overdue in rows]}


@router.get("/organizations/{organization_id}/appeals/statistics")
def appeal_statistics(organization_id: UUID, db: Db, user: InspectorUser, start: date, end: date,
                      category: str = Query(default="", max_length=60),
                      source: reporting.SourceFilter = 'all'):
    authorized_organization(db, user, organization_id)
    return reporting.statistics(db, [inspector_appeal_scope(organization_id, user)], start, end, category, source=source, show_assignments=False)


def restricted_appeal(db, appeal, *, shared_root=None):
    from app.appeal_workflow import workflow_detail
    from app.appeals import appeal_source
    photos = list(db.scalars(select(AppealPhoto).options(load_only(
        AppealPhoto.id, AppealPhoto.captured_at, AppealPhoto.latitude, AppealPhoto.longitude, AppealPhoto.stamp_due_at, AppealPhoto.stamp_latitude, AppealPhoto.stamp_longitude, AppealPhoto.accuracy,
    )).where(AppealPhoto.appeal_id == appeal.id).order_by(AppealPhoto.position)))
    shared = shared_root is not None
    root = shared_root or f"/api/inspection/organizations/{appeal.organization_id}/appeals"
    return {key: getattr(appeal, key) for key in ("id", "organization_id", "organization_name", "city", "address", "place",
            "subject", "description", "work_type_name", "category", "status", "version", "created_at", "updated_at", "latitude", "longitude",
            "public_response", "resolved_at", "is_public", "submitted_by_inspector_id", "submitted_by_inspector_name", "archived_at")} | workflow_detail(db, appeal,
                lambda path: root + path, private=False, show_assignments=False, shared=shared) | {
        "number": f"ОБ-{appeal.id:06d}", "photo_count": appeal.photo_count, "source": appeal_source(appeal),
        "can_manage": False, "can_execute": False,
        "is_final": is_final(appeal),
        "can_share": not shared,
        "can_set_task_status": not shared and bool(appeal.submitted_by_inspector_id) and not appeal.archived_at and not is_final(appeal)
            and not db.scalar(select(CitizenAppeal.id).where(CitizenAppeal.parent_id == appeal.id).limit(1)),
        "can_set_inspector_deadline": not shared and bool(appeal.submitted_by_inspector_id) and not appeal.parent_id,
        "preview_url": f"{root}/{appeal.id}/photos/{photos[0].id}?variant=preview" if photos else None,
        "photos": [{"id": p.id, "stamp_pending": p.stamp_due_at is not None, "url": f"{root}/{appeal.id}/photos/{p.id}",
                    "preview_url": f"{root}/{appeal.id}/photos/{p.id}?variant=preview",
                    "original_url": f"{root}/{appeal.id}/photos/{p.id}?variant=original",
                    **{key: getattr(p, key) for key in ("captured_at", "latitude", "longitude", "stamp_latitude", "stamp_longitude", "accuracy")}}
                   for p in photos]}


@router.get("/organizations/{organization_id}/appeals/share-recipients")
def appeal_share_recipients(organization_id: UUID, db: Db, user: InspectorUser,
                            q: str = Query("", max_length=200)):
    return search_targets(inspection_task_targets(db, user, organization_id), q)


def inspection_task_targets(db, user, organization_id):
    from app.inspection_chats import inspection_tenant

    org = authorized_organization(db, user, organization_id)
    scope = scope_for(org)
    with inspection_tenant(db, org, scope) as tenant:
        admins = staff_targets(tenant, roles=("ADMIN_OPERATOR",), scope=scope, control=db, prefix=f"a:{org.id}:")
    colleagues = db.execute(select(Inspector.id, Inspector.name).join(
        InspectionGrant, InspectionGrant.inspector_id == Inspector.id,
    ).where(
        Inspector.agency_id == user.agency_id, Inspector.id != user.id, Inspector.active,
        InspectionGrant.organization_id == org.id,
    ).order_by(func.lower(Inspector.name), Inspector.id))
    return admins + [{"key": f"i:{id}", "name": name, "label": "Проверяющий"} for id, name in colleagues]


@router.post("/organizations/{organization_id}/appeals/share")
def share_appeals(organization_id: UUID, body: AppealShareInput, db: Db, user: InspectorUser):
    if body.recipient not in {item["key"] for item in inspection_task_targets(db, user, organization_id)}:
        raise HTTPException(404, "Получатель недоступен")
    appeals = load_tasks(db, body, [inspector_appeal_scope(organization_id, user)])
    return save_task_messages(db, body, appeals, f"i:{user.id}", body.recipient)


def find_inspector_shared_appeal(db, user, appeal_id):
    colleague = select(Inspector.id).where(
        InspectionMessage.sender_key == func.concat("i:", Inspector.id),
        Inspector.agency_id == user.agency_id, Inspector.active,
    ).exists()
    message = select(InspectionMessage.id).where(
        InspectionMessage.recipient_key == f"i:{user.id}", InspectionMessage.shared_appeal_id == CitizenAppeal.id,
        InspectionMessage.sender_key.startswith(func.concat("a:", CitizenAppeal.organization_id, ":"))
        | InspectionMessage.sender_key.startswith("o:") | colleague,
    ).exists()
    appeal = db.scalar(select(CitizenAppeal).join(Organization).join(
        InspectionGrant, InspectionGrant.organization_id == Organization.id).where(
        CitizenAppeal.id == appeal_id, Organization.status == "ACTIVE", InspectionGrant.inspector_id == user.id, message,
    ))
    if not appeal:
        raise HTTPException(404, "Обращение недоступно")
    return appeal


@router.get("/shared-appeals/{appeal_id}")
def inspector_shared_detail(appeal_id: int, db: Db, user: InspectorUser):
    appeal = find_inspector_shared_appeal(db, user, appeal_id)
    return {**restricted_appeal(db, appeal, shared_root="/api/inspection/shared-appeals"),
            "yandex_maps_api_key": base_settings().yandex_maps_api_key}


@router.get("/shared-appeals/{appeal_id}/photos/{photo_id}")
def inspector_shared_photo(appeal_id: int, photo_id: UUID, db: Db, user: InspectorUser,
                           variant: Literal["stamped", "preview", "original"] = "stamped"):
    return appeal_photo_response(db, find_inspector_shared_appeal(db, user, appeal_id), photo_id, variant)


@router.get("/shared-appeals/{appeal_id}/attachments/{photo_id}")
def inspector_shared_attachment(appeal_id: int, photo_id: UUID, db: Db, user: InspectorUser,
                                variant: Literal["content", "preview"] = "content"):
    return published_attachment_response(db, find_inspector_shared_appeal(db, user, appeal_id), photo_id, variant)


@router.get("/shared-appeals/{appeal_id}/response-photos/download")
def inspector_shared_response_download(appeal_id: int, photo_id: ResponsePhotoIds, db: Db, user: InspectorUser):
    appeal = find_inspector_shared_appeal(db, user, appeal_id)
    return response_photo_download(db, appeal.id, photo_id)


@router.get("/shared-appeals/{appeal_id}/files/{file_id}")
def inspector_shared_file(appeal_id: int, file_id: UUID, db: Db, user: InspectorUser, preview: bool = False):
    from app.appeal_files import file_response

    appeal = find_inspector_shared_appeal(db, user, appeal_id)
    if not db.scalar(select(AppealFile.id).where(AppealFile.id == str(file_id),
                     AppealFile.appeal_id == appeal.id, AppealFile.event_id.is_(None))):
        raise HTTPException(404)
    return file_response(db, appeal, file_id, preview=preview)


@router.get("/organizations/{organization_id}/appeals/notifications")
def appeal_notifications(organization_id: UUID, db: Db, user: InspectorUser):
    authorized_organization(db, user, organization_id)
    condition = inspector_appeal_scope(organization_id, user) & ~archived_condition(user, inspector=True)
    return {"new_count": db.scalar(select(func.count()).select_from(CitizenAppeal).where(
                condition, CitizenAppeal.status == "NEW")),
            "latest_id": db.scalar(select(func.max(CitizenAppeal.id)).where(condition)) or 0}


@router.get("/organizations/{organization_id}/appeals/{appeal_id}/events")
def appeal_events(organization_id: UUID, appeal_id: int, db: Db, user: InspectorUser,
                  before: int = Query(default=0, ge=0), after: int = Query(default=0, ge=0)):
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user)
    if not appeal.submitted_by_inspector_id:
        raise HTTPException(403, "Обращения граждан доступны только для просмотра")
    return event_page(db, appeal, user=user, inspector=True, before=before, after=after)


@router.post("/organizations/{organization_id}/appeals/{appeal_id}/events/read")
def read_appeal_comments(organization_id: UUID, appeal_id: int, body: CommentReadInput, db: Db, user: InspectorUser):
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user)
    return mark_comments_read(db, appeal, body, user, inspector=True)


@router.get("/organizations/{organization_id}/appeals/{appeal_id}/forward-targets")
def appeal_forward_targets(organization_id: UUID, appeal_id: int, db: Db, user: InspectorUser,
                           message_id: int = Query(gt=0), q: str = Query("", max_length=200)):
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user)
    return forward_targets(db, appeal, message_id, user, "inspector", q, inspector=True)


@router.get("/organizations/{organization_id}/appeals/photo-targets")
def inspection_photo_targets(organization_id: UUID, db: Db, user: InspectorUser,
                             q: str = Query("", max_length=200)):
    authorized_organization(db, user, organization_id)
    rows = db.execute(select(CitizenAppeal.id, CitizenAppeal.subject).where(
        inspector_appeal_scope(organization_id, user), CitizenAppeal.submitted_by_inspector_id.is_not(None),
        CitizenAppeal.archived_at.is_(None), *appeal_search(q),
    ).order_by(CitizenAppeal.id.desc()).limit(20))
    return {"items": [{"id": id, "number": f"ОБ-{id:06d}", "subject": subject} for id, subject in rows]}


@router.post("/organizations/{organization_id}/appeals/{appeal_id}/photo-comments", status_code=201)
def inspection_photo_comment(organization_id: UUID, appeal_id: int, body: CommentInput, db: Db, user: InspectorUser):
    authorized_organization(db, user, organization_id)
    if not body.photo_ids:
        raise HTTPException(422, "Выберите фотографии")
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user, lock=True)
    with tenant_reader(db, user, organization_id) as tenant:
        return add_comment(db, appeal, body, user, inspector=True, photos_db=tenant)


@router.post("/organizations/{organization_id}/appeals/{appeal_id}/comments", status_code=201)
def appeal_comment(organization_id: UUID, appeal_id: int, body: CommentInput, db: Db, user: InspectorUser):
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user, lock=True)
    return add_comment(db, appeal, body, user, inspector=True)


@router.get("/organizations/{organization_id}/appeals/{appeal_id}/attachments/{photo_id}")
def appeal_attachment(organization_id: UUID, appeal_id: int, photo_id: UUID, db: Db, user: InspectorUser,
                      variant: Literal["content", "preview"] = "content"):
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user)
    return published_attachment_response(db, appeal, photo_id, variant)


@router.get("/organizations/{organization_id}/appeals/{appeal_id}/response-photos/download")
def inspector_response_download(organization_id: UUID, appeal_id: int, photo_id: ResponsePhotoIds,
                                db: Db, user: InspectorUser):
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user)
    return response_photo_download(db, appeal.id, photo_id)


def published_attachment_response(db, appeal, photo_id, variant):
    from app.appeal_workflow import image_response
    return image_response(attachment_bytes(db, appeal.id, photo_id, variant))


@router.get("/organizations/{organization_id}/appeals/{appeal_id}")
def appeal_detail(organization_id: UUID, appeal_id: int, db: Db, user: InspectorUser):
    from app.appeal_workflow import can_archive_appeal
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user)
    return {**restricted_appeal(db, appeal), "personal_archived": is_archived(db, appeal, user, inspector=True),
            "can_archive": can_archive_appeal(db, appeal),
            "unanswered_comments": unanswered_comments(db, [appeal.id], user, inspector=True).get(appeal.id, 0)}


@router.post("/organizations/{organization_id}/appeals/{appeal_id}/archive")
def inspector_archive_appeal(organization_id: UUID, appeal_id: int, body: ArchiveInput, db: Db, user: InspectorUser):
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user, lock=True)
    from app.appeal_workflow import validate_archive
    validate_archive(db, appeal, body.archived)
    return set_archived(db, appeal, user, body.archived, inspector=True)


@router.post("/organizations/{organization_id}/appeals/{appeal_id}/task-status")
def inspector_appeal_status(organization_id: UUID, appeal_id: int, body: InspectorAppealStatusInput, db: Db, user: InspectorUser):
    from app.appeal_workflow import latest_task, versioned
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user, lock=True)
    versioned(appeal, body.expected_version)
    if not appeal.submitted_by_inspector_id:
        raise HTTPException(403, "Обращения граждан доступны только для просмотра")
    if db.scalar(select(CitizenAppeal.id).where(CitizenAppeal.parent_id == appeal.id).limit(1)):
        raise HTTPException(409, "Статус родительской задачи определяется работой с подзадачами")
    if appeal.archived_at or is_final(appeal):
        raise HTTPException(409, "Статус закрытого обращения или спама изменить нельзя")
    if appeal.status != body.status:
        before = appeal.status
        task = latest_task(db, appeal.id)
        if task:
            task.status = body.status
            task.finished_at = now()
        appeal.status, appeal.updated_at = body.status, now()
        appeal.version += 1
        record_event(db, appeal, "STATUS", user, inspector=True)
        audit(db, None, "INSPECTOR_APPEAL_STATUS", "citizen_appeal", appeal.id, {"status": before},
              {"status": appeal.status, "inspector_id": user.id, "organization_id": appeal.organization_id})
    db.commit()
    return {"ok": True, "version": appeal.version}


@router.get("/organizations/{organization_id}/appeals/{appeal_id}/photos/{photo_id}")
def appeal_photo(organization_id: UUID, appeal_id: int, photo_id: UUID, db: Db, user: InspectorUser,
                 variant: Literal["stamped", "preview", "original"] = "stamped"):
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user)
    return appeal_photo_response(db, appeal, photo_id, variant)


def appeal_photo_response(db, appeal, photo_id, variant):
    photo = db.get(AppealPhoto, str(photo_id))
    if not photo or photo.appeal_id != appeal.id:
        raise HTTPException(404, "Фотография не найдена")
    return Response(getattr(photo, variant), media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@router.get("/organizations/{organization_id}/appeals/{appeal_id}/files/{file_id}")
def appeal_file(organization_id: UUID, appeal_id: int, file_id: UUID, db: Db, user: InspectorUser, preview: bool = False):
    from app.appeal_files import file_response
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user)
    return file_response(db, appeal, file_id, inspector=True, preview=preview)


@router.post("/organizations/{organization_id}/appeals/{appeal_id}/deadline")
def inspector_deadline(organization_id: UUID, appeal_id: int, request_body: dict, db: Db, user: InspectorUser):
    from pydantic import ValidationError

    from app.appeal_workflow import DeadlineInput, validate_due_date, versioned
    from app.models import AppealTask
    try:
        body = DeadlineInput.model_validate(request_body)
    except ValidationError as exc:
        raise HTTPException(422, "Проверьте дату и версию задачи") from exc
    authorized_organization(db, user, organization_id)
    appeal = find_inspector_appeal(db, organization_id, appeal_id, user, lock=True)
    if not appeal.submitted_by_inspector_id or appeal.parent_id:
        raise HTTPException(403, "Срок проверяющего доступен только у его родительской задачи")
    versioned(appeal, body.expected_version)
    if appeal.archived_at or is_final(appeal):
        raise HTTPException(409, "Задача закрыта или находится в архиве")
    validate_due_date(body.due_date)
    children = list(db.scalars(select(CitizenAppeal).where(CitizenAppeal.parent_id == appeal.id)))
    active = list(db.scalars(select(AppealTask).where(AppealTask.appeal_id.in_([appeal.id] + [c.id for c in children]),
                            AppealTask.status.in_(["ASSIGNED", "IN_PROGRESS"]))))
    if body.due_date and any(task.due_date and task.due_date > body.due_date for task in active):
        raise HTTPException(422, "Сначала сократите сроки исполнителей и подзадач у администратора")
    if appeal.inspector_due_date != body.due_date:
        appeal.inspector_due_date = body.due_date
        for task in active:
            if body.due_date and task.due_date is None:
                task.due_date = body.due_date
        appeal.version += 1
        appeal.updated_at = now()
        # Child forms must refresh when their inherited deadline changes.
        for child in children:
            child.version += 1
        record_event(db, appeal, "DEADLINE", user, inspector=True,
                     comment="Срок проверяющего: " + (str(body.due_date) if body.due_date else "не установлен"))
    db.commit()
    return {"ok": True, "version": appeal.version}
