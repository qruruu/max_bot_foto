import json
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import date, timedelta
from io import BytesIO
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_organizations import companies as companies

from app.auth import digest, hasher
from app.db import engine
from app.domain import now
from app.media import media_path
from app.models import (
    AppealPhoto,
    Chat,
    CitizenAppeal,
    ExchangeState,
    Inbox,
    InspectionGrant,
    InspectionMessage,
    InspectionQR,
    Inspector,
    Organization,
    Photo,
    PlatformOwner,
    User,
    WorkType,
)
from app.organization_context import organization_scope
from app.organization_registry import control_session, scope_for

pytestmark = pytest.mark.integration
PASSWORD = "inspector-password-123"
DAY = date(2026, 10, 18)


@pytest.fixture
def inspection(companies):
    from app.api import app

    owner, scopes, operators = companies
    agency = owner.post("/api/platform/inspection/agencies", json={"name": "Администрация"}).json()
    accounts = []
    with ExitStack() as stack:
        clients = []
        for index in range(2):
            result = owner.post(f'/api/platform/inspection/agencies/{agency["id"]}/accounts', json={
                "login": f"inspector{index}", "name": f"Проверяющий {index}", "password": PASSWORD})
            assert result.status_code == 201, result.text
            accounts.append(result.json())
            client = stack.enter_context(TestClient(app))
            response = client.post("/api/auth/login", json={"login": f"inspector{index}", "password": PASSWORD})
            assert response.status_code == 200 and response.json()["role"] == "INSPECTOR", response.text
            client.headers["X-CSRF-Token"] = client.cookies["inspection_csrf"]
            clients.append(client)
        yield owner, scopes, operators, agency, accounts, clients


def qr(owner, scope):
    result = owner.post(f"/api/platform/inspection/organizations/{scope.id}/qr")
    assert result.status_code == 200, result.text
    return parse_qs(urlsplit(result.json()["url"]).fragment)["invite"][0]


def grant(owner, client, scope):
    result = client.post("/api/inspection/redeem", json={"token": qr(owner, scope)})
    assert result.status_code == 200, result.text


def seed_photos(scope):
    with organization_scope(scope), Session(engine()) as db:
        db.get(ExchangeState, 1).intake_cohort = "production"
        db.add(Chat(max_chat_id=100, name="Секретный чат", active=True))
        db.add(WorkType(code="CLEAN", name="Уборка", filename_label="Уборка", model_index=0, sort_order=1))
        db.flush()
        for id in (10, 20):
            db.add(Inbox(id=id, max_chat_id=100, message_id=str(id), payload={}))
            db.flush()
            db.add(Photo(id=id, inbox_id=id, attachment_index=0, cohort="production", max_chat_id=100,
                         chat_name="Секретный чат", max_message_id="secret-message", sender_id=987654321,
                         photo_date=DAY, received_at=now(), latitude=61.1, longitude=72.6,
                         work_type="CLEAN", work_type_source="AI", status="ACCEPTED", analyzed_at=now(),
                         sha256=f"{id:064x}", is_spam=False, is_defect=False, storage_status="SYNCED",
                         stored_filename="secret-filename.jpg", yandex_disk_path="disk:/secret/path",
                         ai_result={"secret": "result"}, ocr_raw_text="secret-ocr"))
            media_path(id, True).write_bytes(b"safe preview")
        db.commit()


def close(owner, scope):
    url = scope.prefix + "/api/day-reviews/" + DAY.isoformat()
    summary = owner.get(url)
    assert summary.status_code == 200, summary.text
    result = owner.post(url + "/close", json={"snapshot": summary.json()["snapshot"]})
    assert result.status_code == 200, result.text


def test_single_use_qr_is_personal_replaced_expired_and_atomic(inspection):
    owner, scopes, _, _, accounts, clients = inspection
    token = qr(owner, scopes[0])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda c: c.post("/api/inspection/redeem", json={"token": token}).status_code, clients))
    assert sorted(results) == [200, 409]
    winner, loser = results.index(200), results.index(409)
    assert len(clients[winner].get("/api/inspection/organizations").json()) == 1
    assert clients[loser].get("/api/inspection/organizations").json() == []
    assert clients[winner].post("/api/inspection/redeem", json={"token": token}).status_code == 409
    old, new = qr(owner, scopes[0]), qr(owner, scopes[0])
    assert clients[loser].post("/api/inspection/redeem", json={"token": old}).status_code == 409
    with control_session() as db:
        db.get(InspectionQR, digest(new)).expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert clients[loser].post("/api/inspection/redeem", json={"token": new}).status_code == 409
    grant(owner, clients[loser], scopes[0])
    assert owner.delete(f'/api/platform/inspection/accounts/{accounts[winner]["id"]}/grants/{scopes[0].id}').status_code == 200
    assert clients[winner].get("/api/inspection/organizations").json() == []
    assert clients[winner].post("/api/inspection/redeem", json={"token": token}).status_code == 409


def test_closure_gates_every_photo_route_and_reports_are_unavailable(inspection):
    owner, scopes, _, _, accounts, clients = inspection
    scope, client = scopes[0], clients[0]
    grant(owner, client, scope)
    seed_photos(scope)
    base = f"/api/inspection/organizations/{scope.id}"
    assert client.get(base + "/photos").json()["total"] == 0
    assert client.get(base + "/photos?anchor_id=10").json()["focus_id"] is None
    assert client.get(base + "/reports").status_code == 404
    assert client.get(base + "/export.xlsx").status_code == 404
    assert client.get(base + "/photos/map").json()["summary"]["total"] == 0
    assert client.get(base + "/photos/arrivals").json() == {"photo_ids": []}
    for suffix in ("", "/preview", "/original", "/navigation"):
        assert client.get(base + "/photos/10" + suffix).status_code == 404
    close(owner, scope)
    result = client.get(base + "/photos").json()
    assert result["total"] == 2
    for anchor, order in ((10, "desc"), (20, "asc")):
        anchored = client.get(base + "/photos", params={"anchor_id": anchor, "sort_order": order, "page_size": 1}).json()
        assert anchored["page"] == 2
        assert anchored["focus_id"] == anchor
        assert [p["id"] for p in anchored["items"]] == [anchor]
    excluded = client.get(base + "/photos?photo_id=20&anchor_id=10&page_size=1").json()
    assert excluded["page"] == 1
    assert excluded["focus_id"] is None
    assert [p["id"] for p in excluded["items"]] == [20]
    assert client.get(base + "/photos/10/preview").content == b"safe preview"
    serialized = json.dumps(result) + client.get(base + "/photos/10").text + client.get(base + "/meta").text
    assert not any(secret in serialized for secret in ("chat", "sender", "operator", "source", "ai_", "ocr", "filename", "disk", "secret"))
    assert client.get(base + "/reports").status_code == 404
    points = client.get(base + "/photos/map").json()
    assert points["summary"] == {"total": 2, "located": 2, "without_coordinates": 0}
    assert [p["id"] for p in points["items"]] == [10, 20]
    assert client.get(points["items"][0]["preview_url"]).content == b"safe preview"
    assert not any(key in str(points) for key in ("chat_name", "sender_id", "work_type_source", "secret"))
    assert client.get(base + "/photos/map?after_id=10&snapshot_id=20").json()["items"][0]["id"] == 20
    viewport = client.get(base + "/photos/map?bounds=70,60,74,62").json()
    assert [p["id"] for p in viewport["items"]] == [10, 20]
    assert not any(key in str(viewport) for key in ("chat_name", "sender_id", "work_type_source", "secret"))
    assert client.get(base + "/photos/map?bounds=0,0,1,1").json()["items"] == []
    assert client.get(base + "/photos/arrivals").json() == {"photo_ids": [10, 20]}
    assert client.get(base + "/photos/20/navigation").json() == {"previous": None, "next": 10}
    assert client.get(base + "/photos/10/navigation?sort_order=asc").json() == {"previous": None, "next": 20}
    assert client.get(base + "/districts").json() == {"type": "FeatureCollection", "features": []}
    for route in ("/districts", "/photos/10", "/appeals/1"):
        assert client.patch(base + route, json={"name": "Forbidden"}).status_code == 405
    assert client.get(base + "/photos?photo_id=10").json()["total"] == 1
    with organization_scope(scope):
        media_path(10).write_bytes(b"private-original")
    original = client.get(base + "/photos/10/original")
    assert original.content == b"private-original" and "secret" not in str(original.headers)
    assert client.get(base + "/export.xlsx").status_code == 404
    assert client.get(scope.prefix + "/api/reports").status_code == 401
    with organization_scope(scope), Session(engine()) as db:
        db.get(Photo, 10).is_defect = True
        db.commit()
    assert client.get(base + "/photos").json()["total"] == 1
    assert client.get(base + "/photos/10/preview").status_code == 404
    assert client.get(base + "/photos/10/original").status_code == 404
    assert client.get(base + "/photos/map").json()["summary"]["total"] == 1
    close(owner, scope)
    assert client.get(base + "/photos?is_defect=true").json()["total"] == 1
    for hidden in ("chat_id", "operator_id", "sender_id", "day_ai_only"):
        assert client.get(base + "/photos", params={hidden: "1"}).status_code == 422
    other = f"/api/inspection/organizations/{scopes[1].id}"
    for suffix in ("/photos", "/photos/10", "/photos/10/preview", "/photos/map", "/districts", "/photos/10/original", "/reports", "/export.xlsx", "/meta", "/appeals"):
        assert client.get(other + suffix).status_code == 404
    assert client.get(scope.prefix + "/api/photos/10").status_code == 401
    assert client.get("/api/platform/organizations").status_code == 401
    # A mode switch never makes training photos available to an inspector.
    with organization_scope(scope), Session(engine()) as db:
        db.get(ExchangeState, 1).intake_cohort = "test"
        db.commit()
    assert client.get(base + "/photos").json()["total"] == 2
    owner.delete(f'/api/platform/inspection/accounts/{accounts[0]["id"]}/grants/{scope.id}')
    for suffix in ("/photos", "/photos/10", "/photos/10/preview", "/reports", "/export.xlsx", "/meta", "/appeals"):
        assert client.get(base + suffix).status_code == 404


def test_owner_created_accounts_only_can_delegate_and_copy_their_grants(inspection):
    from app.api import app

    owner, scopes, _, agency, accounts, clients = inspection
    grant(owner, clients[0], scopes[0])
    body = {"login": "subordinate", "name": "Сотрудник", "password": PASSWORD}
    assert owner.post(f'/api/platform/inspection/agencies/{agency["id"]}/accounts', json={**body, "login": "same-login"}).status_code == 409
    assert owner.post(scopes[0].prefix + "/api/users", json={**body, "login": "inspector0"}).status_code == 409
    assert clients[0].post("/api/inspection/accounts", json={**body, "can_create_accounts": True}).status_code == 422
    created = clients[0].post("/api/inspection/accounts", json=body)
    assert created.status_code == 201 and not created.json()["can_create_accounts"], created.text
    assert created.json()["created_by"] == accounts[0]["id"]
    assert clients[1].get("/api/inspection/accounts").json() == []
    with TestClient(app) as child:
        assert child.post("/api/auth/login", json={"login": body["login"], "password": PASSWORD}).status_code == 200
        child.headers["X-CSRF-Token"] = child.cookies["inspection_csrf"]
        assert [org["id"] for org in child.get("/api/inspection/organizations").json()] == [scopes[0].id]
        assert child.post("/api/inspection/accounts", json={**body, "login": "grandchild"}).status_code == 403
        assert child.get("/api/inspection/accounts").status_code == 403
        assert child.get(f"/api/inspection/organizations/{scopes[1].id}/photos").status_code == 404
        assert child.get("/api/inspection/contacts").status_code == 200
        access = f'/api/platform/inspection/accounts/{created.json()["id"]}/grants'
        endpoint = f"{access}/{scopes[1].id}"
        assert clients[0].put(endpoint).status_code in (401, 403)
        assert owner.put(endpoint).status_code == 200
        assert owner.put(endpoint).status_code == 200
        assert {org["id"] for org in child.get("/api/inspection/organizations").json()} == {scope.id for scope in scopes}
        assert owner.delete(f"{access}/{scopes[0].id}").status_code == 200
        assert [org["id"] for org in child.get("/api/inspection/organizations").json()] == [scopes[1].id]
    listed = owner.get(f'/api/platform/inspection/agencies/{agency["id"]}/accounts').json()
    assert len(listed) == 3
    assert owner.patch(f'/api/platform/inspection/accounts/{accounts[0]["id"]}', json={"active": False}).status_code == 200
    assert clients[0].get("/api/inspection/me").status_code == 401
    with control_session() as db:
        assert db.get(Inspector, created.json()["id"]).active


def test_owner_can_choose_inspection_role_and_rename_login(inspection):
    owner, scopes, _, agency, accounts, clients = inspection
    endpoint = f'/api/platform/inspection/agencies/{agency["id"]}/accounts'
    body = {"name": "Сотрудник", "password": PASSWORD}
    regular = owner.post(endpoint, json={**body, "login": "staff-user", "role": "USER"})
    admin = owner.post(endpoint, json={**body, "login": "staff-admin", "role": "ADMIN"})
    assert regular.status_code == admin.status_code == 201
    assert regular.json()["can_create_accounts"] is False
    assert admin.json()["can_create_accounts"] is True
    assert clients[0].post("/api/inspection/accounts", json={**body, "login": "extra", "role": "ADMIN"}).status_code == 422

    grant(owner, clients[0], scopes[0])
    account_id = accounts[0]["id"]
    edit = f"/api/platform/inspection/accounts/{account_id}"
    assert owner.patch(edit, json={"login": "Staff-User"}).status_code == 409
    assert owner.patch(edit, json={"login": "same-login"}).status_code == 409
    renamed = owner.patch(edit, json={"login": "Inspector.Renamed"})
    assert renamed.status_code == 200
    assert renamed.json()["login"] == "inspector.renamed"
    assert renamed.json()["id"] == account_id and renamed.json()["can_create_accounts"] is True
    assert clients[0].get("/api/inspection/me").json()["login"] == "inspector.renamed"
    assert [org["id"] for org in clients[0].get("/api/inspection/organizations").json()] == [scopes[0].id]
    assert clients[0].post("/api/auth/login", json={"login": "inspector0", "password": PASSWORD}).status_code == 401
    assert clients[0].post("/api/auth/login", json={"login": "INSPECTOR.RENAMED", "password": PASSWORD}).status_code == 200


def test_admin_chats_hide_operators_are_personal_and_revoke_access(inspection):
    owner, scopes, operators, _, accounts, clients = inspection
    scope, client, admin = scopes[0], clients[0], operators[0]
    assert admin.post(scope.prefix + "/api/inspection-admin/qr").status_code == 403
    with organization_scope(scope), Session(engine()) as db:
        user = db.scalar(select(User).where(User.login == "same-login"))
        user.role = "ADMIN_OPERATOR"
        admin_id = user.id
        db.add(User(login="hidden", name="Скрытый оператор", role="OPERATOR", password_hash="unused", active=True))
        db.commit()
    response = admin.post(scope.prefix + "/api/inspection-admin/qr")
    assert response.status_code == 200, response.text
    token = parse_qs(urlsplit(response.json()["url"]).fragment)["invite"][0]
    assert client.post("/api/inspection/redeem", json={"token": token}).status_code == 200
    contacts = client.get("/api/inspection/contacts").json()
    admins = [c for c in contacts if c["key"].startswith("a:")]
    assert {c["key"] for c in admins} == {f"a:{scope.id}:{admin_id}"}
    platform = next(c for c in contacts if c["kind"] == "Владелец сервиса")
    assert platform["aliases"] == [f"a:{scope.id}:{scope.owner_user_id}"]
    assert "Скрытый" not in str(contacts)
    peer = f"a:{scope.id}:{admin_id}"
    png = BytesIO()
    Image.new("RGB", (40, 24), "green").save(png, "PNG")
    body = {"body": "Проверьте уборку", "client_id": str(uuid4()),
            "screenshots": [b64encode(png.getvalue()).decode()]}
    result = client.post("/api/inspection/messages", params={"peer": peer}, json=body)
    assert result.status_code == 201, result.text
    assert client.post("/api/inspection/messages", params={"peer": peer}, json=body).json()["id"] == result.json()["id"]
    assert client.post("/api/inspection/messages", params={"peer": peer}, json={**body, "body": "Другое"}).status_code == 409
    assert clients[1].get("/api/inspection/messages", params={"peer": peer}).status_code == 404
    assert client.get("/api/inspection/messages", params={"peer": f"a:{scope.id}:{admin_id + 1}"}).status_code == 404
    contact = admin.get(scope.prefix + "/api/inspection-admin/contacts").json()[0]
    assert contact["key"] == f'i:{accounts[0]["id"]}' and contact["unread"] == 1
    message = admin.get(scope.prefix + "/api/inspection-admin/messages", params={"peer": contact["key"]}).json()["items"][0]
    assert message["body"] == body["body"] and not message["outgoing"]
    screenshot = message["screenshots"][0]
    assert admin.get(screenshot).headers["content-type"] == "image/jpeg"
    assert clients[1].get(result.json()["screenshots"][0]).status_code == 404
    assert admin.get(scope.prefix + "/api/inspection-admin/unread").json() == {"unread": 1}
    response = admin.post(scope.prefix + "/api/inspection-admin/messages", params={"peer": contact["key"]},
                          json={"body": "Проверим", "client_id": str(uuid4()), "reply_to_id": message["id"]})
    assert response.status_code == 201
    assert response.json()["reply"]["body"] == body["body"]
    monitor = owner.get(f'/api/platform/inspection/accounts/{accounts[0]["id"]}/messages').json()
    assert len(monitor["items"]) == 2
    assert operators[1].get(scopes[1].prefix + "/api/inspection-admin/contacts").status_code == 403
    owner.delete(f'/api/platform/inspection/accounts/{accounts[0]["id"]}/grants/{scope.id}')
    assert client.get("/api/inspection/messages", params={"peer": peer}).status_code == 404
    assert admin.get(scope.prefix + "/api/inspection-admin/messages", params={"peer": contact["key"]}).status_code == 404
    peer = f'i:{accounts[1]["id"]}'
    assert client.post("/api/inspection/messages", params={"peer": peer}, json={"body": "Привет", "client_id": str(uuid4())}).status_code == 201
    assert clients[1].get("/api/inspection/messages", params={"peer": f'i:{accounts[0]["id"]}'}).json()["items"][0]["body"] == "Привет"


def test_chat_history_cursors_read_receipts_and_contact_avatars(inspection):
    owner, scopes, admins, _, accounts, clients = inspection
    scope, client, colleague = scopes[0], clients[0], clients[1]
    grant(owner, client, scope)
    actor, peer = f'i:{accounts[0]["id"]}', f'i:{accounts[1]["id"]}'
    with control_session() as db:
        db.get(Inspector, accounts[0]["id"]).avatar_image = b"inspector-avatar"
        db.get(Inspector, accounts[1]["id"]).avatar_image = b"colleague-avatar"
        rows = [InspectionMessage(sender_key=actor, recipient_key=peer, client_id=str(uuid4()),
                                  body=f"Сообщение {index}") for index in range(110)]
        db.add_all(rows)
        db.commit()
        ids = [row.id for row in rows]
    with organization_scope(scope), Session(engine()) as db:
        admin = db.scalar(select(User).where(User.login == "same-login"))
        admin.role, admin.avatar_image = "ADMIN_OPERATOR", b"admin-avatar"
        admin_peer = f"a:{scope.id}:{admin.id}"
        db.commit()

    contacts = client.get("/api/inspection/contacts").json()
    preview = next(c for c in contacts if c["key"] == peer)
    assert preview["last_message"] == "Сообщение 109" and preview["last_message_outgoing"]
    assert preview["last_message_at"] and client.get(preview["avatar_url"]).content == b"colleague-avatar"
    admin_avatar = next(c["avatar_url"] for c in contacts if c["key"] == admin_peer)
    assert client.get(admin_avatar).content == b"admin-avatar"
    assert colleague.get(admin_avatar).status_code == 404
    assert client.get("/api/inspection/contact-avatar", params={"peer": "a:invalid:1"}).status_code == 404
    admin_contacts = admins[0].get(scope.prefix + "/api/inspection-admin/contacts").json()
    assert len(admin_contacts) == 1
    assert admins[0].get(admin_contacts[0]["avatar_url"]).content == b"inspector-avatar"

    endpoint = "/api/inspection/messages"
    latest = client.get(endpoint, params={"peer": peer}).json()
    assert [m["id"] for m in latest["items"]] == ids[60:]
    older = client.get(endpoint, params={"peer": peer, "before_id": latest["next_before_id"]}).json()
    assert [m["id"] for m in older["items"]] == ids[10:60]
    first = client.get(endpoint, params={"peer": peer, "before_id": older["next_before_id"]}).json()
    assert [m["id"] for m in first["items"]] == ids[:10] and first["next_before_id"] is None
    received, cursor = [], 0
    while True:
        page = client.get(endpoint, params={"peer": peer, "after_id": cursor}).json()
        received.extend(m["id"] for m in page["items"])
        if not page["has_newer"]:
            break
        cursor = received[-1]
    assert received == ids
    assert client.get(endpoint, params={"peer": peer, "before_id": ids[-1], "after_id": 0}).status_code == 422
    assert colleague.get("/api/inspection/contacts").json()[0]["unread"] == 110
    assert colleague.get("/api/inspection/unread").json() == {"unread": 110}
    assert colleague.post(endpoint + "/read", params={"peer": actor}, json={"through_id": ids[-1]}).status_code == 200
    receipt = client.get(endpoint, params={"peer": peer, "after_id": ids[-1]}).json()
    assert receipt["items"] == [] and receipt["peer_read_through_id"] == ids[-1]
    assert colleague.get("/api/inspection/contacts").json()[0]["unread"] == 0
    assert colleague.get("/api/inspection/unread").json() == {"unread": 0}
    owner.delete(f'/api/platform/inspection/accounts/{accounts[0]["id"]}/grants/{scope.id}')
    assert client.get(admin_avatar).status_code == 404
    assert admins[0].get(admin_contacts[0]["avatar_url"]).status_code == 404


def test_inspectors_can_write_owner_and_forward_only_their_own_available_messages(inspection):
    owner, scopes, operators, _, accounts, clients = inspection
    client, colleague = clients
    owner_peer = next(c["key"] for c in client.get("/api/inspection/contacts").json() if c["kind"] == "Владелец сервиса")
    peer = f'i:{accounts[0]["id"]}'
    endpoint = "/api/inspection/messages"
    sent = client.post(endpoint, params={"peer": owner_peer}, json={"client_id": str(uuid4()), "body": "Вопрос владельцу"})
    assert sent.status_code == 201, sent.text
    owner_endpoint = "/api/platform/inspection/chat/messages"
    assert owner.get("/api/platform/inspection/chat/unread").json() == {"unread": 1}
    assert owner.get(owner_endpoint, params={"peer": peer}).json()["items"][0]["body"] == "Вопрос владельцу"
    assert owner.get(owner_endpoint, params={"peer": f'i:{accounts[1]["id"]}'}).json()["items"] == []
    assert client.get("/api/platform/inspection/chat/contacts").status_code in (401, 403)
    assert operators[0].get(scopes[0].prefix + "/api/platform/inspection/chat/contacts").status_code in (401, 403, 404)
    response = owner.post(owner_endpoint, params={"peer": peer}, json={"client_id": str(uuid4()), "body": "Ответ владельца"})
    assert response.status_code == 201, response.text
    assert client.get("/api/inspection/unread").json() == {"unread": 1}
    read = owner.post(owner_endpoint + "/read", params={"peer": peer}, json={"through_id": sent.json()["id"]})
    assert read.status_code == 200 and owner.get("/api/platform/inspection/chat/unread").json() == {"unread": 0}
    forward_body = {"client_id": str(uuid4()), "forward_message_id": response.json()["id"]}
    assert colleague.post(endpoint, params={"peer": owner_peer}, json=forward_body).status_code == 404
    forwarded = client.post(endpoint, params={"peer": f'i:{accounts[1]["id"]}'}, json=forward_body)
    assert forwarded.status_code == 201, forwarded.text
    assert forwarded.json()["body"] == "Ответ владельца" and forwarded.json()["forwarded"]
    assert forwarded.json()["forwarded_name"]
    assert "forwarded_from_id" not in forwarded.json() and "sender_key" not in forwarded.json()
    assert client.post(endpoint, params={"peer": f'i:{accounts[1]["id"]}'}, json=forward_body).json()["id"] == forwarded.json()["id"]
    assert client.post(endpoint, params={"peer": owner_peer}, json=forward_body).status_code == 409
    assert client.post(endpoint, params={"peer": owner_peer}, json={**forward_body, "client_id": str(uuid4()), "body": "Изменить оригинал"}).status_code == 422
    assert colleague.get(endpoint, params={"peer": peer}).json()["items"][0]["body"] == "Ответ владельца"
    assert colleague.get(endpoint, params={"peer": owner_peer}).json()["items"] == []


def test_photo_sharing_and_forwarding_preserve_each_recipients_own_access(inspection):
    owner, scopes, _, _, accounts, clients = inspection
    client, colleague = clients
    scope = scopes[0]
    seed_photos(scope)
    grant(owner, client, scope)
    owner_peer = next(c["key"] for c in client.get("/api/inspection/contacts").json() if c["kind"] == "Владелец сервиса")
    peer = f'i:{accounts[1]["id"]}'
    endpoint = "/api/inspection/messages"
    owner_endpoint = "/api/platform/inspection/chat/messages"
    content = {"client_id": str(uuid4()), "photo_organization_id": scope.id, "photo_id": 10}
    assert client.post(endpoint, params={"peer": owner_peer}, json=content).status_code == 404
    close(owner, scope)
    assert client.post(endpoint, params={"peer": peer}, json=content).status_code == 404
    candidates = client.get("/api/inspection/contacts", params={"photo_organization_id": scope.id, "photo_id": 10}).json()
    assert [c["key"] for c in candidates] == [owner_peer]
    sent = client.post(endpoint, params={"peer": owner_peer}, json=content)
    assert sent.status_code == 201, sent.text
    assert sent.json()["body"] == "" and sent.json()["photo"]["organization_id"] == scope.id
    assert client.post(endpoint, params={"peer": owner_peer}, json=content).json()["id"] == sent.json()["id"]
    assert client.post(endpoint, params={"peer": owner_peer}, json={**content, "photo_id": 20}).status_code == 409
    preview = sent.json()["photo"]["preview_url"]
    assert client.get(preview).content == b"safe preview"
    assert colleague.get(preview).status_code == 404
    received = owner.get(owner_endpoint, params={"peer": f'i:{accounts[0]["id"]}'}).json()["items"][0]
    assert received["photo"]["available"] and owner.get(received["photo"]["preview_url"]).content == b"safe preview"
    forward = {"client_id": str(uuid4()), "forward_message_id": sent.json()["id"]}
    assert owner.post(owner_endpoint, params={"peer": peer}, json=forward).status_code == 404
    grant(owner, colleague, scope)
    forwarded = client.post(endpoint, params={"peer": peer}, json=forward)
    assert forwarded.status_code == 201 and forwarded.json()["forwarded"], forwarded.text
    own_history = colleague.get(endpoint, params={"peer": f'i:{accounts[0]["id"]}'}).json()["items"]
    assert len(own_history) == 1 and own_history[0]["photo"]["available"]
    recipient_preview = own_history[0]["photo"]["preview_url"]
    assert colleague.get(recipient_preview).content == b"safe preview"
    assert "inspection_chat=" in own_history[0]["photo"]["detail_url"]
    assert owner.post(owner_endpoint, params={"peer": peer}, json={**forward, "client_id": str(uuid4())}).status_code == 201
    owner.delete(f'/api/platform/inspection/accounts/{accounts[1]["id"]}/grants/{scope.id}')
    unavailable = colleague.get(endpoint, params={"peer": f'i:{accounts[0]["id"]}'}).json()["items"][0]["photo"]
    assert not unavailable["available"] and unavailable["preview_url"] is None and unavailable["organization_id"] is None
    assert colleague.get(recipient_preview).status_code == 404
    assert colleague.get("/api/inspection/contacts", params={"forward_message_id": forwarded.json()["id"]}).status_code == 404
    assert client.post(endpoint, params={"peer": peer}, json={**forward, "client_id": str(uuid4())}).status_code == 404
    with organization_scope(scope), Session(engine()) as tenant:
        tenant.get(Photo, 10).is_defect = True
        tenant.commit()
    assert client.get(preview).status_code == 404
    assert owner.get(received["photo"]["preview_url"]).status_code == 404
    assert client.post(endpoint, params={"peer": owner_peer}, json={"client_id": str(uuid4()), "body": " "}).status_code == 422
    assert client.post(endpoint, params={"peer": owner_peer}, json={"client_id": str(uuid4()), "photo_id": 10}).status_code == 422


def test_workspace_admin_can_share_photos_in_a_local_operator_chat(inspection):
    owner, scopes, operators, _, _, _ = inspection
    scope = scopes[0]
    seed_photos(scope)
    with organization_scope(scope), Session(engine()) as db:
        peer = db.scalar(select(User).where(User.login == "same-login"))
        peer.allowed_chat_ids = []
        peer_id = peer.id
        db.commit()
    endpoint = scope.prefix + "/api/operator-chats"
    real_admin = owner.get("/api/auth/me").json()
    staff_contacts = operators[0].get(endpoint).json()["items"]
    visible_admin = next(item for item in staff_contacts if item["id"] == scope.owner_user_id)
    assert visible_admin["name"] == real_admin["name"]
    assert visible_admin["platform_owner_key"] == f'o:{real_admin["id"]}'
    targets = operators[0].get(scope.prefix + "/api/appeals/sharing/recipients").json()
    assert any(item["name"] == real_admin["name"] and item["key"] == str(scope.owner_user_id) for item in targets)
    contacts = owner.get(endpoint, params={"photo_id": 10, "share_photo": True})
    assert contacts.status_code == 200, contacts.text
    assert peer_id in {item["id"] for item in contacts.json()["items"]}
    sent = owner.post(f"{endpoint}/{peer_id}/messages", json={
        "client_id": str(uuid4()), "photo_id": 10, "share_photo": True,
    })
    assert sent.status_code == 201, sent.text
    response = operators[0].get(f"{endpoint}/{scope.owner_user_id}/messages")
    assert response.status_code == 200, response.text
    preview = response.json()["items"][0]["photo"]["shared_preview_url"]
    assert preview.startswith(scope.prefix + "/api/operator-chats/")
    assert operators[0].get(preview).content == b"safe preview"
    assert operators[1].get(preview).status_code in (401, 404)


def test_organization_admin_can_forward_only_to_its_authorized_inspectors(inspection):
    owner, scopes, admins, _, accounts, clients = inspection
    scope, admin, client = scopes[0], admins[0], clients[0]
    with organization_scope(scope), Session(engine()) as db:
        operator = db.scalar(select(User).where(User.login == "same-login"))
        operator.role = "ADMIN_OPERATOR"
        admin_peer = f"a:{scope.id}:{operator.id}"
        db.commit()
    seed_photos(scope)
    close(owner, scope)
    grant(owner, client, scope)
    sent = client.post("/api/inspection/messages", params={"peer": admin_peer}, json={
        "client_id": str(uuid4()), "photo_organization_id": scope.id, "photo_id": 10, "body": "Для проверки"})
    assert sent.status_code == 201, sent.text
    endpoint = scope.prefix + "/api/inspection-admin"
    received = admin.get(endpoint + "/messages", params={"peer": f'i:{accounts[0]["id"]}'}).json()["items"][0]
    assert received["photo"]["preview_url"].startswith(scope.prefix + "/api/inspection-admin/")
    assert admin.get(received["photo"]["preview_url"]).content == b"safe preview"
    body = {"client_id": str(uuid4()), "forward_message_id": sent.json()["id"]}
    peer = f'i:{accounts[1]["id"]}'
    assert admin.post(endpoint + "/messages", params={"peer": peer}, json=body).status_code == 404
    grant(owner, clients[1], scope)
    result = admin.post(endpoint + "/messages", params={"peer": peer}, json=body)
    assert result.status_code == 201 and result.json()["forwarded"], result.text
    assert clients[1].get("/api/inspection/messages/" + str(sent.json()["id"]) + "/photo").status_code == 404
    history = clients[1].get("/api/inspection/messages", params={"peer": admin_peer}).json()["items"]
    assert len(history) == 1 and history[0]["body"] == "Для проверки"
    assert clients[1].get(history[0]["photo"]["preview_url"]).content == b"safe preview"


def test_appeals_and_photos_are_scoped_to_personal_organization_grant(inspection):
    owner, scopes, _, _, _, clients = inspection
    grant(owner, clients[0], scopes[0])
    records = []
    with control_session() as db:
        for scope in scopes:
            appeal = CitizenAppeal(organization_id=scope.id, organization_name=scope.name, city="Город",
                address="Улица", place="Двор", category="CLEAN", work_type_name="Уборка", description="Жалоба",
                contact="private-contact", owner_note="private-note", photo_count=1)
            db.add(appeal)
            db.flush()
            photo = AppealPhoto(id=str(uuid4()), appeal_id=appeal.id, position=0, original=b"original",
                preview=b"preview", stamped=b"stamped", width=100, height=100, captured_at=now(),
                latitude=61.1, longitude=72.6, accuracy=10, position_at=now())
            db.add(photo)
            records.append((appeal.id, photo.id))
        db.commit()
    base = f"/api/inspection/organizations/{scopes[0].id}/appeals"
    result = clients[0].get(base).json()
    assert result["total"] == 1 and result["items"][0]["organization_name"] == scopes[0].name
    assert "private" not in str(result)
    assert clients[0].get(result["items"][0]["photos"][0]["url"]).content == b"stamped"
    assert clients[0].get(base + '/' + str(records[0][0])).json()["photos"][0]["original_url"].endswith('variant=original')
    assert clients[0].get(base + '?status=RESOLVED').json()["total"] == 0
    assert clients[0].patch(base + '/' + str(records[0][0]), json={"status": "RESOLVED"}).status_code == 405
    assert clients[0].get(base + f"/{records[1][0]}/photos/{records[1][1]}").status_code == 404
    assert clients[1].get(result["items"][0]["photos"][0]["url"]).status_code == 404


def test_csrf_group_pause_password_reset_and_logout_revoke_sessions(inspection):
    owner, scopes, _, agency, accounts, clients = inspection
    client = clients[0]
    token = qr(owner, scopes[0])
    assert client.post("/api/inspection/redeem", json={"token": token}, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.post("/api/inspection/redeem", json={"token": token}, headers={"Origin": "https://wrong.example"}).status_code == 403
    assert client.post("/api/inspection/redeem", json={"token": token}).status_code == 200
    assert owner.patch(f'/api/platform/inspection/accounts/{accounts[0]["id"]}', json={"password": "new-inspector-password"}).status_code == 200
    assert client.get("/api/inspection/me").status_code == 401
    assert client.post("/api/auth/login", json={"login": "inspector0", "password": PASSWORD}).status_code == 401
    assert client.post("/api/auth/login", json={"login": "inspector0", "password": "new-inspector-password"}).status_code == 200
    assert client.get("/api/auth/entry").json()["user"]["role"] == "INSPECTOR"
    client.headers["X-CSRF-Token"] = client.cookies["inspection_csrf"]
    assert client.post("/api/inspection/logout").status_code == 200
    assert client.get("/api/inspection/me").status_code == 401
    assert owner.patch(f'/api/platform/inspection/agencies/{agency["id"]}', json={"name": "Администрация", "active": False}).status_code == 200
    assert clients[1].get("/api/inspection/me").status_code == 401
    with control_session() as db:
        assert db.get(InspectionGrant, (accounts[0]["id"], scopes[0].id))


def test_inspector_avatar_sidebar_and_device_sessions_are_personal(inspection):
    from PIL import Image

    from app.api import app

    _, _, _, _, _, clients = inspection
    client, other = clients
    buffer = BytesIO()
    Image.new('RGB', (40, 60), 'green').save(buffer, format='PNG')
    response = client.put('/api/inspection/avatar', content=buffer.getvalue(), headers={'Content-Type': 'image/png'})
    assert response.status_code == 200, response.text
    avatar_url = response.json()['avatar_url']
    assert client.get(avatar_url).status_code == 200
    assert other.get(avatar_url).status_code == 404
    assert client.put('/api/inspection/avatar', content=b'invalid').status_code == 422
    assert client.put('/api/inspection/sidebar-order', json={'sidebar_order': ['/photos', '/districts', '/']}).status_code == 200
    assert client.get('/api/inspection/me').json()['sidebar_order'] == ['/photos', '/districts']
    assert other.get('/api/inspection/me').json()['sidebar_order'] != ['/photos', '/districts']
    assert '/' not in other.get('/api/inspection/me').json()['sidebar_order']
    with control_session() as db:
        account = db.get(Inspector, client.get('/api/inspection/me').json()['id'])
        account.sidebar_order = ['/', '/photos', '/districts']
        db.commit()
    assert client.get('/api/inspection/me').json()['sidebar_order'] == ['/photos', '/districts']
    assert client.put('/api/inspection/sidebar-order', json={'sidebar_order': ['/forbidden']}).status_code == 422
    with TestClient(app) as second:
        assert second.post('/api/auth/login', json={'login': 'inspector0', 'password': PASSWORD},
                           headers={'User-Agent': 'Mozilla/5.0 (iPhone) Version/18.0 Safari/605.1'}).status_code == 200
        second.headers['X-CSRF-Token'] = second.cookies['inspection_csrf']
        sessions = client.get('/api/inspection/sessions').json()['items']
        assert len(sessions) == 2
        current = next(s for s in sessions if s['current'])
        remote = next(s for s in sessions if not s['current'])
        assert remote['device_type'] == 'phone' and remote['created_at']
        assert other.delete('/api/inspection/sessions/' + remote['id']).status_code == 404
        assert client.delete('/api/inspection/sessions/' + current['id']).status_code == 409
        assert client.delete('/api/inspection/sessions/' + remote['id']).status_code == 200
        assert second.get('/api/inspection/me').status_code == 401
    assert client.delete('/api/inspection/avatar').status_code == 200
    assert client.get(avatar_url).status_code == 404


def test_inspector_password_change_revokes_only_own_sessions_and_checks_csrf(inspection):
    from app.api import app

    _, _, _, _, _, clients = inspection
    client, other = clients
    with TestClient(app) as second:
        second.post('/api/auth/login', json={'login': 'inspector0', 'password': PASSWORD})
        second.headers['X-CSRF-Token'] = second.cookies['inspection_csrf']
        assert client.post('/api/inspection/sessions/revoke-others').json() == {'revoked': 1}
        assert second.get('/api/inspection/me').status_code == 401
    body = {'current_password': PASSWORD, 'new_password': 'changed-inspector-password'}
    assert client.post('/api/inspection/password', json=body, headers={'X-CSRF-Token': 'wrong'}).status_code == 403
    assert client.post('/api/inspection/password', json={**body, 'current_password': 'wrong'}).status_code == 400
    assert client.post('/api/inspection/password', json=body).status_code == 200
    assert client.get('/api/inspection/me').status_code == 401
    assert other.get('/api/inspection/me').status_code == 200
    assert client.post('/api/auth/login', json={'login': 'inspector0', 'password': body['new_password']}).status_code == 200


def test_admin_can_forward_between_colleague_and_inspector_chats(inspection):
    owner, scopes, operators, _, accounts, clients = inspection
    scope, operator, inspector = scopes[0], operators[0], clients[0]
    grant(owner, inspector, scope)
    operator_path = scope.prefix + "/api/operator-chats"
    inspector_path = scope.prefix + "/api/inspection-admin"
    inspector_peer = f'i:{accounts[0]["id"]}'
    colleague = operator.get(operator_path).json()["items"][0]
    sent = operator.post(f'{operator_path}/{colleague["id"]}/messages',
                         json={"client_id": str(uuid4()), "body": "От коллеги"})
    assert sent.status_code == 201, sent.text
    source_id = sent.json()["id"]
    forward = {"client_id": str(uuid4()), "forward_operator_message_id": source_id}
    assert operator.post(inspector_path + "/messages", params={"peer": inspector_peer}, json=forward).status_code == 403
    recipients = owner.get(inspector_path + "/contacts", params={"forward_operator_message_id": source_id})
    assert [item["key"] for item in recipients.json()] == [inspector_peer]
    posted = owner.post(inspector_path + "/messages", params={"peer": inspector_peer}, json=forward)
    assert posted.status_code == 201, posted.text
    assert posted.json()["forwarded_name"] == "Operator 0"
    assert posted.json()["body"] == "От коллеги"

    operator_id = sent.json()["sender_id"]
    reply = owner.post(inspector_path + "/messages", params={"peer": inspector_peer},
                       json={"client_id": str(uuid4()), "body": "По проверке"})
    assert reply.status_code == 201, reply.text
    reverse = {"client_id": str(uuid4()), "forward_inspection_message_id": reply.json()["id"]}
    assert operator.get(operator_path, params={"forward_inspection_message_id": reply.json()["id"]}).status_code == 403
    path = f"{operator_path}/{operator_id}/messages"
    copied = owner.post(path, json=reverse)
    assert copied.status_code == 201, copied.text
    assert copied.json()["forwarded"] and copied.json()["body"] == "По проверке"
    assert owner.post(path, json=reverse).json()["id"] == copied.json()["id"]
    assert owner.post(scopes[1].prefix + f"/api/operator-chats/{operator_id}/messages", json=reverse).status_code == 404



def test_inspector_has_one_owner_chat_with_both_histories_and_scoped_replies(inspection):
    owner, scopes, _, _, accounts, clients = inspection
    scope, inspector = scopes[0], clients[0]
    admin_peer = f"a:{scope.id}:{scope.owner_user_id}"
    inspector_peer = f'i:{accounts[0]["id"]}'
    workspace = scope.prefix + "/api/inspection-admin/messages"
    platform = "/api/platform/inspection/chat/messages"
    grant(owner, inspector, scope)
    seed_photos(scope)
    close(owner, scope)

    old = owner.post(platform, params={"peer": inspector_peer}, json={
        "body": "Из общего кабинета", "client_id": str(uuid4()),
    })
    assert old.status_code == 201, old.text
    sent = owner.post(workspace, params={"peer": inspector_peer}, json={
        "body": "Проверьте фото", "client_id": str(uuid4()), "photo_id": 10, "photo_organization_id": scope.id,
    })
    assert sent.status_code == 201, sent.text
    contacts = inspector.get("/api/inspection/contacts").json()
    assert not any(item["key"] == admin_peer for item in contacts)
    contact = next(item for item in contacts if admin_peer in item.get("aliases", ()))
    assert contact["unread"] == 2 and contact["last_message"] == "Фото #10 · Проверьте фото"
    owner_peer = contact["key"]
    assert inspector.get("/api/inspection/unread").json() == {"unread": 2}
    endpoint = "/api/inspection/messages"
    messages = inspector.get(endpoint, params={"peer": owner_peer}).json()["items"]
    assert [item["id"] for item in messages] == [old.json()["id"], sent.json()["id"]]
    assert inspector.get(messages[-1]["photo"]["preview_url"]).content == b"safe preview"
    assert inspector.get(endpoint, params={"peer": admin_peer}).json()["items"] == messages
    assert inspector.post(endpoint + "/read", params={"peer": owner_peer},
                          json={"through_id": messages[-1]["id"]}).status_code == 200

    payload = {"body": "Проверил", "client_id": str(uuid4())}
    reply = inspector.post(endpoint, params={"peer": owner_peer}, json=payload)
    assert reply.status_code == 201, reply.text
    history = owner.get(workspace, params={"peer": inspector_peer}).json()["items"]
    assert history[0]["read_at"] and history[-1]["body"] == "Проверил"
    quoted = inspector.post(endpoint, params={"peer": owner_peer}, json={
        "body": "Ответ на старое сообщение", "client_id": str(uuid4()), "reply_to_id": messages[0]["id"],
    })
    assert quoted.status_code == 201, quoted.text
    assert inspector.post(endpoint, params={"peer": owner_peer}, json=payload).json()["id"] == reply.json()["id"]
    history = owner.get(platform, params={"peer": inspector_peer}).json()["items"]
    assert history[0]["read_at"] and history[-1]["reply"]["id"] == messages[0]["id"]
    quote_id = quoted.json()["id"]
    assert owner.post(platform + "/read", params={"peer": inspector_peer}, json={"through_id": quote_id}).status_code == 200
    receipts = inspector.get(endpoint, params={"peer": owner_peer, "after_id": quote_id}).json()
    assert receipts["peer_read_through_id"] == quote_id

    assert clients[1].get(endpoint, params={"peer": admin_peer}).status_code == 404
    revoked = owner.delete(f'/api/platform/inspection/accounts/{accounts[0]["id"]}/grants/{scope.id}')
    assert revoked.status_code == 200, revoked.text
    assert inspector.get(endpoint, params={"peer": admin_peer}).status_code == 404
    remaining = inspector.get(endpoint, params={"peer": owner_peer}).json()["items"]
    assert [item["id"] for item in remaining] == [messages[0]["id"], quoted.json()["id"]]



def test_inspector_contacts_merge_each_owner_in_the_legacy_organization(inspection):
    owner, _, _, _, accounts, clients = inspection
    with control_session() as db:
        legacy = db.scalar(select(Organization).where(Organization.legacy))
        scope = scope_for(legacy)
        developer = User(login="developer", name="Разработчик", password_hash="unused", role="ADMIN_OPERATOR", active=True)
        db.add(developer)
        db.flush()
        db.add(PlatformOwner(user_id=developer.id))
        db.commit()
        developer_id = developer.id
    grant(owner, clients[0], scope)
    peer = f'i:{accounts[0]["id"]}'
    sent = owner.post(scope.prefix + "/api/inspection-admin/messages", params={"peer": peer},
                      json={"body": "Из организации", "client_id": str(uuid4())})
    assert sent.status_code == 201, sent.text
    items = clients[0].get("/api/inspection/contacts").json()
    owners = {item["key"]: item for item in items if item["key"].startswith("o:")}
    assert len(owners) == 2
    assert not any(item["key"].startswith(f"a:{scope.id}:") for item in items)
    for id in (scope.owner_user_id, developer_id):
        assert owners[f"o:{id}"]["aliases"] == [f"a:{scope.id}:{id}"]
    assert owners[f"o:{scope.owner_user_id}"]["unread"] == 1
    assert owners[f"o:{developer_id}"]["unread"] == 0


def test_owner_inbox_includes_direct_employee_messages_and_mirrors_inspector_history(inspection):
    owner, scopes, operators, _, accounts, clients = inspection
    scope, staff, inspector = scopes[0], operators[0], clients[0]
    grant(owner, inspector, scope)
    platform = "/api/platform/inspection/chat"
    workspace = scope.prefix + "/api/inspection-admin"
    owner_key = next(item["key"] for item in staff.get(workspace + "/owners/contacts").json())
    inspector_key = f'i:{accounts[0]["id"]}'
    response = staff.post(workspace + "/owners/messages", params={"peer": owner_key}, json={
        "body": "От сотрудника", "client_id": str(uuid4()),
    })
    assert response.status_code == 201, response.text
    contact = next(item for item in owner.get(platform + "/contacts").json() if item["name"] == "Operator 0")
    assert contact["unread"] == 1
    received = owner.get(platform + "/messages", params={"peer": contact["key"]}).json()["items"]
    assert received[0]["body"] == "От сотрудника"
    response = owner.post(platform + "/messages", params={"peer": contact["key"]}, json={
        "body": "От владельца", "client_id": str(uuid4()), "reply_to_id": received[0]["id"],
    })
    assert response.status_code == 201, response.text
    assert staff.get(workspace + "/owners/messages", params={"peer": owner_key}).json()["items"][-1]["body"] == "От владельца"
    assert operators[1].get(scopes[1].prefix + "/api/inspection-admin/owners/messages",
                            params={"peer": owner_key}).json()["items"] == []

    message = inspector.post("/api/inspection/messages", params={"peer": owner_key}, json={
        "body": "Из кабинета проверяющего", "client_id": str(uuid4()),
    })
    assert message.status_code == 201, message.text
    assert owner.get(workspace + "/messages", params={"peer": inspector_key}).json()["items"][0]["id"] == message.json()["id"]
    sent = owner.post(workspace + "/messages", params={"peer": inspector_key}, json={
        "body": "Из организации", "client_id": str(uuid4()),
    })
    assert sent.status_code == 201, sent.text
    assert [item["id"] for item in owner.get(platform + "/messages", params={"peer": inspector_key}).json()["items"]] == [
        message.json()["id"], sent.json()["id"],
    ]


def test_deleting_inspector_and_employee_removes_their_personal_chats(inspection):
    owner, scopes, operators, agency, accounts, clients = inspection
    scope, staff, inspector = scopes[0], operators[0], clients[0]
    grant(owner, inspector, scope)
    platform = "/api/platform/inspection/chat"
    workspace = scope.prefix + "/api/inspection-admin"
    inspector_peer = f'i:{accounts[0]["id"]}'
    sent = owner.post(platform + "/messages", params={"peer": inspector_peer},
                      json={"body": "Убрать после удаления", "client_id": str(uuid4())})
    assert sent.status_code == 201, sent.text
    deleted = owner.delete(f'/api/platform/inspection/accounts/{accounts[0]["id"]}')
    assert deleted.status_code == 200, deleted.text
    assert inspector.get("/api/inspection/me").status_code == 401
    assert [item["id"] for item in owner.get(f'/api/platform/inspection/agencies/{agency["id"]}/accounts').json()] == [accounts[1]["id"]]
    with control_session() as db:
        assert db.get(InspectionMessage, sent.json()["id"]) is None

    owner_key = next(item["key"] for item in staff.get(workspace + "/owners/contacts").json())
    sent = staff.post(workspace + "/owners/messages", params={"peer": owner_key},
                      json={"body": "Удалить личный чат", "client_id": str(uuid4())})
    assert sent.status_code == 201, sent.text
    user_path = scope.prefix + "/api/users"
    user = next(item for item in owner.get(user_path).json() if item["login"] == "same-login")
    assert owner.delete(f"{user_path}/{scope.owner_user_id}").status_code == 403
    deleted = owner.delete(f'{user_path}/{user["id"]}')
    assert deleted.status_code == 200, deleted.text
    assert not any(item["id"] == user["id"] for item in owner.get(user_path).json())
    assert staff.get(workspace + "/owners/contacts").status_code == 401
    with control_session() as db:
        assert db.get(InspectionMessage, sent.json()["id"]) is None


def test_second_owner_workspace_cannot_read_primary_chats_and_can_write_to_primary(inspection):
    from app.api import app

    owner, scopes, operators, _, _, _ = inspection
    scope, staff = scopes[0], operators[0]
    seed_photos(scope)
    with control_session() as db:
        primary = db.scalar(select(PlatformOwner.user_id))
        developer = User(login="developer", name="Разработчик", password_hash=hasher.hash(PASSWORD),
                         role="ADMIN_OPERATOR", active=True)
        db.add(developer)
        db.flush()
        developer_id = developer.id
        db.add(PlatformOwner(user_id=developer_id))
        db.commit()
    local = scope.prefix + "/api/operator-chats"
    primary_message = staff.post(f"{local}/{scope.owner_user_id}/messages", json={
        "client_id": str(uuid4()), "body": "Переписка основного владельца",
    })
    assert primary_message.status_code == 201, primary_message.text
    staff_id = primary_message.json()["sender_id"]
    assert owner.get(f"{local}/{staff_id}/messages").json()["items"]
    with TestClient(app) as second:
        login = second.post("/api/auth/login", json={"login": "developer", "password": PASSWORD})
        assert login.status_code == 200, login.text
        second.headers["X-CSRF-Token"] = second.cookies["platform_csrf"]
        assert second.get(local).json() == {"items": [], "unread": 0}
        assert second.get(f"{local}/{staff_id}/messages").status_code == 404
        direct = scope.prefix + "/api/inspection-admin/owners"
        contacts = second.get(direct + "/contacts").json()
        assert f"o:{primary}" in {item["key"] for item in contacts}
        assert f"o:{developer_id}" not in {item["key"] for item in contacts}
        staff_key = f"a:{scope.id}:{staff_id}"
        targets = second.get(scope.prefix + "/api/appeals/sharing/recipients").json()
        assert {(item["key"], item["label"]) for item in targets} == {
            (f"o:{primary}", "Администратор"), (staff_key, "Оператор"),
        }
        assert second.get(direct + "/messages", params={"peer": staff_key}).json()["items"] == []
        with organization_scope(scope), Session(engine()) as tenant:
            tenant.get(User, staff_id).allowed_chat_ids = []
            tenant.commit()
        photo = {"photo_id": 10, "photo_organization_id": scope.id, "share_photo": True}
        staff_contacts = second.get(direct + "/contacts", params=photo)
        assert staff_contacts.status_code == 200 and {item["key"] for item in staff_contacts.json()} == {staff_key}
        shared = second.post(direct + "/messages", params={"peer": staff_key},
                             json={**photo, "client_id": str(uuid4())})
        assert shared.status_code == 201, shared.text
        staff_history = staff.get(direct + "/messages", params={"peer": f"o:{developer_id}"}).json()["items"]
        preview = staff_history[0]["photo"]["shared_preview_url"]
        assert staff.get(preview).content == b"safe preview"
        assert owner.get(preview).status_code == 404
        sent = second.post(direct + "/messages", params={"peer": f"o:{primary}"},
                           json={"client_id": str(uuid4()), "body": "Лично владельцу"})
        assert sent.status_code == 201, sent.text
        history = owner.get(direct + "/messages", params={"peer": f"o:{developer_id}"}).json()["items"]
        assert [item["id"] for item in history] == [sent.json()["id"]]


def test_presence_is_available_to_authorized_inspection_contacts(inspection):
    owner, scopes, _, _, accounts, clients = inspection
    first, second = clients
    assert owner.post(scopes[0].prefix + "/api/auth/presence").status_code == 200
    owner_contact = next(item for item in second.get("/api/inspection/contacts").json()
                         if item["key"].startswith("o:"))
    assert owner_contact["last_seen_at"] == owner.get("/api/auth/me").json()["last_seen_at"]
    assert owner_contact["last_seen_at"]
    assert first.post("/api/inspection/presence").status_code == 200
    contact = next(item for item in second.get("/api/inspection/contacts").json()
                   if item["key"] == f"i:{accounts[0]['id']}")
    assert contact["last_seen_at"] == first.get("/api/inspection/me").json()["last_seen_at"]
    assert contact["last_seen_at"]
    assert first.post("/api/inspection/logout").status_code == 200
    assert next(item for item in second.get("/api/inspection/contacts").json()
                if item["key"] == contact["key"])["last_seen_at"] == contact["last_seen_at"]


def test_deleted_inspector_login_can_be_reused_without_restoring_old_access(inspection):
    owner, scopes, _, agency, accounts, clients = inspection
    old_id = accounts[0]["id"]
    grant(owner, clients[0], scopes[0])
    assert owner.delete(f"/api/platform/inspection/accounts/{old_id}").status_code == 200
    endpoint = f'/api/platform/inspection/agencies/{agency["id"]}/accounts'
    body = {"login": "INSPECTOR0", "name": "Новый проверяющий", "password": "replacement-password"}
    created = owner.post(endpoint, json=body)
    assert created.status_code == 201, created.text
    assert created.json()["id"] != old_id
    assert owner.post(endpoint, json=body).status_code == 409
    assert clients[0].get("/api/inspection/me").status_code == 401
    logged_in = clients[0].post("/api/auth/login", json={"login": "inspector0", "password": body["password"]})
    assert logged_in.json()["id"] == created.json()["id"]
    assert clients[0].get("/api/inspection/organizations").json() == []


def test_inspector_batch_actions_require_visible_photos_and_writable_task(inspection):
    owner, scopes, _, _, accounts, clients = inspection
    scope, client = scopes[0], clients[0]
    grant(owner, client, scope)
    seed_photos(scope)
    base = f"/api/inspection/organizations/{scope.id}"
    with control_session() as db:
        values = dict(organization_id=scope.id, city="Город", address="Улица", place="Двор",
                      category="CLEAN", description="Проверить двор", photo_count=0)
        task = CitizenAppeal(**values, subject="Задача", submitted_by_inspector_id=accounts[0]["id"])
        citizen = CitizenAppeal(**values, subject="Обращение")
        db.add_all([task, citizen])
        db.flush()
        task_id, citizen_id = task.id, citizen.id
        db.commit()
    body = {"client_id": str(uuid4()), "photo_ids": [10, 20]}
    endpoint = base + f"/appeals/{task_id}/photo-comments"
    assert client.post(endpoint, json=body).status_code == 404
    assert client.post(base + "/photos/downloads", json={"ids": [10, 20]}).status_code == 404
    with organization_scope(scope):
        for id in (10, 20):
            Image.new("RGB", (320, 240), "green").save(media_path(id, preview=True))
    close(owner, scope)
    assert set(client.get(base + "/photos/selection").json()["ids"]) == {10, 20}
    assert [item["id"] for item in client.get(base + "/appeals/photo-targets").json()["items"]] == [task_id]
    assert client.post(base + f"/appeals/{citizen_id}/photo-comments", json=body).status_code == 403
    sent = client.post(endpoint, json=body)
    assert sent.status_code == 201, sent.text
    assert client.post(endpoint, json=body).json() == sent.json()
    events = client.get(base + f"/appeals/{task_id}/events").json()["items"]
    assert len(next(event for event in events if event["id"] == sent.json()["id"])["files"]) == 2
    ticket = client.post(base + "/photos/downloads", json={"ids": [10, 20]})
    assert ticket.status_code == 200, ticket.text
    download = client.get(ticket.json()["url"])
    assert download.status_code == 200
    assert download.content.startswith(b"PK")
