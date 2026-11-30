"""Explicit offline cutover of an existing standalone company, preserving its identifiers."""

import hashlib
import json
import secrets
from dataclasses import asdict
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.auth import hasher
from app.config import settings
from app.db import database_engine
from app.disk_folders import DiskRoots, company_roots
from app.models import (
    Chat,
    DiskFolderSettings,
    ExchangeState,
    LoginSession,
    ModelVersion,
    Organization,
    OrganizationChat,
    User,
)
from app.organization_context import organization_scope
from app.organization_registry import control_session, lifecycle_lock, scope_for
from app.permissions import DEFAULT_OPERATOR_PERMISSIONS


def prepare(id):
    """Only a never-used, paused workspace may be emptied to receive a data-only backup."""
    id = str(UUID(id))
    with lifecycle_lock(), control_session() as control:
        record = control.get(Organization, id, with_for_update=True)
        if not record or record.legacy or record.status != "PAUSED":
            raise ValueError("Для переноса создайте новую организацию и приостановите её")
        scope = scope_for(record)
        with organization_scope(scope), Session(database_engine(scope.database_url)) as tenant:
            if control.scalar(select(OrganizationChat.max_chat_id).where(OrganizationChat.organization_id == id)):
                raise ValueError("За организацией уже закреплены чаты")
            tables = list(tenant.scalars(text("""
                SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='public' AND c.relkind IN ('r','p') AND NOT c.relispartition
                  AND c.relname <> 'alembic_version'
                  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid='pg_class'::regclass
                                  AND d.objid=c.oid AND d.deptype='e')
                ORDER BY c.relname
            """)))
            quote = tenant.get_bind().dialect.identifier_preparer.quote_identifier
            names = ", ".join("public." + quote(name) for name in tables)
            # Check exactly the tables that will be emptied under the same locks.
            tenant.execute(text(f"LOCK TABLE {names} IN ACCESS EXCLUSIVE MODE NOWAIT"))
            if tenant.scalar(select(User.id).where(
                (User.login != "platform-owner") | (User.id != record.owner_user_id)
            ).limit(1)):
                raise ValueError("В организации уже созданы операторы; существующие данные не удалены")
            roots = asdict(company_roots("MAX_PHOTOS_" + record.slug + "_" + id[:8]))
            defaults = {
                "users": """id=:owner AND login='platform-owner' AND role='ADMIN_OPERATOR'
                    AND active AND name='Владелец сервиса' AND avatar_image IS NULL AND deleted_at IS NULL
                    AND allowed_chat_ids IS NULL AND sidebar_order='[]' AND last_seen_at IS NULL
                    AND permissions=CAST(:permissions AS jsonb)""",
                "disk_folder_settings": "id=1 AND version=1 AND folder_sets=CAST(:folders AS jsonb)",
                "exchange_state": """id=1 AND intake_cohort='test' AND source_timezone=:timezone
                    AND production_started_at IS NULL AND last_test_publication_id IS NULL
                    AND last_production_publication_id IS NULL""",
                "integration_clock": "id=1 AND sequence=0 AND floor=0",
                "platform_analytics_state": "id=1",
                "jobs": """kind='ARCHIVE_ORGANIZE' AND object_id=1
                    AND dedupe_key IN ('archive-organize:v2','archive-organize:v3','archive-organize:v4')
                    AND status IN ('PENDING','DONE') AND last_error IS NULL""",
            }
            params = {"owner": record.owner_user_id, "folders": json.dumps([roots]),
                      "timezone": settings().app_timezone, "permissions": json.dumps(DEFAULT_OPERATOR_PERMISSIONS)}
            for table in tables:
                allowed = defaults.get(table, "false")
                query = f"SELECT 1 FROM public.{quote(table)} WHERE ({allowed}) IS NOT TRUE LIMIT 1"
                if tenant.scalar(text(query), params):
                    raise ValueError(f"В таблице {table} есть данные. Для переноса нужна пустая организация.")
            tenant.execute(text(f"TRUNCATE {names} RESTART IDENTITY RESTRICT"))
            tenant.commit()
            record.status = "IMPORTING"
            control.commit()
        return record.database_name, scope.data_dir


def finish(id, *, old_data_dir, roots):
    id = str(UUID(id))
    with lifecycle_lock(), control_session() as control:
        record = control.get(Organization, id, with_for_update=True)
        if not record or record.legacy or record.status != "IMPORTING":
            raise ValueError("Организация не подготовлена для переноса")
        scope = scope_for(record)
        old_root = Path(old_data_dir)
        with organization_scope(scope), Session(database_engine(scope.database_url)) as tenant:
            if not tenant.scalar(select(User.id).limit(1)) or tenant.get(ExchangeState, 1) is None:
                raise ValueError("Восстановите полную копию данных исходной компании")
            instance_id = tenant.get(ExchangeState, 1).instance_id
            for other in control.scalars(select(Organization).where(
                Organization.id != id, Organization.status.in_(["ACTIVE", "PAUSED"])
            )):
                other_scope = scope_for(other)
                with Session(database_engine(other_scope.database_url)) as other_db:
                    state = other_db.get(ExchangeState, 1)
                    if state and state.instance_id == instance_id:
                        raise ValueError("Копия этой компании уже подключена к сервису")
            chats = list(tenant.scalars(select(Chat)))
            for chat in sorted(chats, key=lambda row: row.max_chat_id):
                control.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:chat, 7010))"),
                                {"chat": str(chat.max_chat_id)})
                binding = control.get(OrganizationChat, chat.max_chat_id)
                if binding and binding.organization_id != id:
                    raise ValueError("MAX chat ID уже принадлежит другой компании: " + str(chat.max_chat_id))
            for version in tenant.scalars(select(ModelVersion).where(ModelVersion.model_path.is_not(None))):
                try:
                    current_path = Path(version.model_path)
                    try:
                        relative = current_path.relative_to(scope.data_dir / "models")
                    except ValueError:
                        relative = current_path.relative_to(old_root / "models")
                except ValueError as exc:
                    raise ValueError("Путь модели находится вне папки моделей исходной компании") from exc
                target = scope.data_dir / "models" / relative
                if not target.resolve().is_relative_to((scope.data_dir / "models").resolve()):
                    raise ValueError("Недопустимый путь модели")
                if version.status == "ACTIVE":
                    if not target.is_file():
                        raise ValueError("Не скопирован файл действующей модели")
                    with target.open("rb") as file:
                        if hashlib.file_digest(file, "sha256").hexdigest() != version.model_sha256:
                            raise ValueError("Контрольная сумма действующей модели не совпадает")
                version.model_path = str(target)
            actor = tenant.scalar(select(User).where(User.login == "platform-owner"))
            if actor is None:
                actor = User(login="platform-owner", name="Владелец сервиса", role="ADMIN_OPERATOR", active=True,
                             password_hash=hasher.hash(secrets.token_urlsafe(48)))
                tenant.add(actor)
                tenant.flush()
            actor.role, actor.active, actor.allowed_chat_ids = "ADMIN_OPERATOR", True, None
            actor.password_hash = hasher.hash(secrets.token_urlsafe(48))
            folders = tenant.get(DiskFolderSettings, 1)
            if folders is None:
                raise ValueError("Сначала обновите исходную компанию до текущей версии")
            if not folders.folder_sets:
                # Keep original folder names when they were previously set only in .env.
                folders.folder_sets = [asdict(DiskRoots(**roots))]
            tenant.execute(delete(LoginSession))
            tenant.commit()
            for chat in chats:
                if control.get(OrganizationChat, chat.max_chat_id) is None:
                    control.add(OrganizationChat(max_chat_id=chat.max_chat_id, organization_id=id, name=chat.name))
            record.owner_user_id, record.status = actor.id, "PAUSED"
            control.commit()
        from app.signin_directory import sync_directory
        sync_directory(scope_for(record))
        return record.id
