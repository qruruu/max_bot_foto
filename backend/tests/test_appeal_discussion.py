import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_appeal_workflow import inspector_metadata, metadata, multipart, submit
from test_appeal_workflow import workflow as workflow
from test_inspections import inspection as inspection
from test_organizations import companies as companies

from app.appeals_public import app as public_app
from app.models import CitizenAppeal
from app.organization_registry import control_session

pytestmark = pytest.mark.integration


def test_short_descriptions_and_no_public_checkbox(workflow):
    _, scopes, _, _, addresses, inspectors = workflow
    with TestClient(public_app) as citizen:
        body = metadata(scopes[0], addresses[0])
        body.pop('public_consent')
        assert submit(citizen, {**body, 'description': 'Мусор'}).status_code == 201
        assert submit(citizen, {**body, 'description': '  '}).status_code == 422
    endpoint = f'/api/inspection/organizations/{scopes[0].id}/appeals'
    body = {**inspector_metadata(scopes[0], addresses[0]), 'description': 'Грязь'}
    assert multipart(inspectors[0], endpoint, {**body, 'contact': 'Лишний контакт'}).status_code == 422
    assert multipart(inspectors[0], endpoint, body).status_code == 201


def test_discussion_history_and_operator_status_access(workflow):
    owner, scopes, operators, operator_ids, addresses, inspectors = workflow
    inspection_endpoint = f'/api/inspection/organizations/{scopes[0].id}/appeals'
    created = multipart(inspectors[0], inspection_endpoint, inspector_metadata(scopes[0], addresses[0]))
    id = created.json()['id']
    endpoint = scopes[0].prefix + f'/api/appeals/{id}'
    inspection_endpoint += f'/{id}'
    body = {'client_id': str(uuid4()), 'comment': 'Уточнение от проверяющего'}
    first = inspectors[0].post(inspection_endpoint + '/comments', json=body)
    assert first.status_code == 201, first.text
    assert inspectors[0].post(inspection_endpoint + '/comments', json=body).json() == first.json()
    assert inspectors[1].get(inspection_endpoint + '/events').status_code == 404
    assert inspectors[1].post(inspection_endpoint + '/comments', json=body).status_code == 404
    assert operators[0].get(endpoint + '/events').status_code == 404
    assert owner.post(endpoint + '/assign', json={'operator_id': operator_ids[0], 'instruction': 'secret-task-note', 'expected_version': 1}).status_code == 200
    assert owner.patch(endpoint, json={'status': 'ASSIGNED', 'owner_note': 'secret-admin-note', 'expected_version': 2}).status_code == 200
    assert operators[0].post(endpoint + '/comments', json={'client_id': str(uuid4()), 'comment': 'Ответ оператора'}).status_code == 201
    operator_events = operators[0].get(endpoint + '/events').json()
    assert 'secret-task-note' in json.dumps(operator_events)
    assert 'secret-admin-note' not in json.dumps(operator_events)
    inspector_events = inspectors[0].get(inspection_endpoint + '/events').json()
    assert 'secret-' not in json.dumps(inspector_events)
    assert len([event for event in inspector_events['items'] if event['kind'] == 'COMMENT']) == 1
    assert 'Ответ оператора' not in json.dumps(inspector_events, ensure_ascii=False)
    assert operators[0].post(endpoint + '/task-status', json={'status': 'IN_PROGRESS', 'expected_version': 3}).status_code == 200
    assert operators[0].post(endpoint + '/task-status', json={'status': 'ASSIGNED', 'expected_version': 4}).status_code == 200
    assert operators[0].post(endpoint + '/task-status', json={'status': 'IN_PROGRESS', 'expected_version': 4}).status_code == 409
    reported = multipart(operators[0], endpoint + '/result', {'status': 'CANCELLED', 'comment': 'Нужна другая техника', 'expected_version': 5})
    assert reported.status_code == 200, reported.text
    events = inspectors[0].get(inspection_endpoint + '/events').json()['items']
    assert all(event['kind'] != 'RESULT' for event in events)
    assert 'Нужна другая техника' not in json.dumps(events, ensure_ascii=False)
    operator_result = operators[0].get(endpoint + '/events').json()['items'][-1]
    assert operator_result['kind'] == 'RESULT' and operator_result['status'] == 'CANCELLED'
    cursor = events[-2]['id']
    assert [event['id'] for event in inspectors[0].get(inspection_endpoint + '/events', params={'after': cursor}).json()['items']] == [events[-1]['id']]
    assert all(event['id'] < cursor for event in inspectors[0].get(inspection_endpoint + '/events', params={'before': cursor}).json()['items'])
    assert owner.get(scopes[0].prefix + '/api/appeals/notifications').json()['new_count'] == 1
    with TestClient(public_app) as citizen:
        assert citizen.get(f'/api/public/appeals/wall/{id}').status_code == 404
        assert citizen.get(f'/api/public/appeals/wall/{id}/events').status_code == 404


def test_personal_archive_preserves_public_response_and_can_be_restored(workflow):
    owner, scopes, operators, _, addresses, inspectors = workflow
    with TestClient(public_app) as citizen:
        assert submit(citizen, metadata(scopes[0], addresses[0])).status_code == 201
        list_endpoint = scopes[0].prefix + '/api/appeals'
        id = owner.get(list_endpoint).json()['items'][0]['id']
        endpoint = list_endpoint + f'/{id}'
        assert owner.post(endpoint + '/archive', json={'archived': True}).status_code == 409
        closed = multipart(owner, endpoint + '/close', {'comment': 'Проблема устранена', 'expected_version': 1})
        assert closed.status_code == 200, closed.text
        archived = owner.post(endpoint + '/archive', json={'archived': True, 'expected_version': 2})
        assert archived.status_code == 200, archived.text
        assert owner.get(list_endpoint).json()['total'] == 0
        assert owner.get(list_endpoint, params={'archived': True}).json()['total'] == 1
        inspection_endpoint = f'/api/inspection/organizations/{scopes[0].id}/appeals'
        assert inspectors[0].get(inspection_endpoint).json()['total'] == 1
        assert inspectors[0].get(inspection_endpoint, params={'archived': True}).json()['total'] == 0
        assert inspectors[0].post(inspection_endpoint + f'/{id}/archive', json={'archived': True}).status_code == 200
        assert owner.post(endpoint + '/comments', json={'client_id': str(uuid4()), 'comment': 'Позднее сообщение'}).status_code == 201
        assert operators[0].post(endpoint + '/archive', json={'archived': True}).status_code == 404
        public = citizen.get(f'/api/public/appeals/wall/{id}').json()
        assert public['response']['comment'] == 'Проблема устранена'
        assert citizen.get(public['response']['photos'][0]['url']).status_code == 200
        assert owner.post(endpoint + '/archive', json={'archived': False, 'expected_version': 3}).status_code == 200
        assert owner.get(list_endpoint).json()['total'] == 1
        assert [event['kind'] for event in owner.get(endpoint + '/events').json()['items']] == ['CREATED', 'CLOSED', 'COMMENT']
        assert inspectors[0].get(inspection_endpoint, params={'archived': True}).json()['total'] == 1


def test_wall_search_text_numbers_and_local_dates_never_searches_private_fields(workflow):
    owner, scopes, _, _, addresses, inspectors = workflow
    with TestClient(public_app) as citizen:
        first = submit(citizen, {**metadata(scopes[0], addresses[0]), 'description': 'Мусор возле фонаря'})
        assert first.status_code == 201, first.text
        second = submit(citizen, {**metadata(scopes[0], addresses[0]), 'description': 'Сломанная урна'})
        assert second.status_code == 201
        assert multipart(inspectors[0], f'/api/inspection/organizations/{scopes[0].id}/appeals',
                         {**inspector_metadata(scopes[0], addresses[0]), 'description': 'Только проверяющему'}).status_code == 201
        first_id = int(first.json()['number'].split('-')[-1])
        second_id = int(second.json()['number'].split('-')[-1])
        with control_session() as db:
            one, two = db.get(CitizenAppeal, first_id), db.get(CitizenAppeal, second_id)
            # UTC evening is already the next day in the configured organization timezone.
            one.created_at = datetime(2026, 10, 20, 22, 30, tzinfo=UTC)
            two.created_at = datetime(2026, 10, 22, 7, 30, tzinfo=UTC)
            one.owner_note, one.contact, one.public_response = 'Служебныйсекрет', 'Личныйконтакт', 'Неопубликованныйответ'
            db.commit()
        def search(q, **params):
            response = citizen.get('/api/public/appeals/wall', params={'city': 'Сургут', 'q': q, **params})
            assert response.status_code == 200, response.text
            return response.json()
        for query in ('МУСОР фонаря', '21 10 2026', '21.10.2026', '2026-10-21'):
            assert [item['id'] for item in search(query)['items']] == [first_id]
        assert search('22.10.2026')['items'][0]['id'] == second_id
        for query in ('20.10.2026', 'Служебныйсекрет', 'Личныйконтакт', 'Неопубликованныйответ', 'Только проверяющему', '%', '_'):
            assert search(query)['total'] == 0
        assert search('фонаря', organization_id=scopes[1].id)['total'] == 0
        assert search('фонаря', city='Тюмень')['total'] == 0
        assert search('   ')['total'] == 2
        assert multipart(owner, scopes[0].prefix + f'/api/appeals/{first_id}/close',
                         {'comment': 'Очистили площадку', 'expected_version': 1}).status_code == 200
        assert search('Очистили')['total'] == 1


def test_spam_can_be_archived_and_restored_without_reappearing_publicly(workflow):
    owner, scopes, _, _, addresses, _ = workflow
    with TestClient(public_app) as citizen:
        created = submit(citizen, metadata(scopes[0], addresses[0]))
        assert created.status_code == 201
        id = int(created.json()['number'].split('-')[-1])
        endpoint = scopes[0].prefix + f'/api/appeals/{id}'
        assert owner.patch(endpoint, json={'status': 'SPAM', 'owner_note': '', 'expected_version': 1}).status_code == 200
        assert owner.post(endpoint + '/archive', json={'archived': True, 'expected_version': 2}).status_code == 200
        archived = owner.get(scopes[0].prefix + '/api/appeals', params={'archived': True}).json()
        assert archived['total'] == 1 and archived['items'][0]['status'] == 'SPAM'
        assert owner.post(endpoint + '/archive', json={'archived': False, 'expected_version': 3}).status_code == 200
        assert owner.get(endpoint).json()['status'] == 'SPAM'
        assert citizen.get(f'/api/public/appeals/wall/{id}').status_code == 404
        assert citizen.get('/api/public/appeals/wall', params={'city': 'Сургут', 'q': 'Урна'}).json()['total'] == 0


def test_message_notifications_are_personal_and_clear_only_after_reply(workflow):
    owner, scopes, operators, operator_ids, addresses, inspectors = workflow
    inbox = scopes[0].prefix + '/api/appeals'
    inspection = f'/api/inspection/organizations/{scopes[0].id}/appeals'
    created = multipart(inspectors[0], inspection, inspector_metadata(scopes[0], addresses[0]))
    id = created.json()['id']
    endpoint, checked = inbox + f'/{id}', inspection + f'/{id}'
    inspector_message = {'client_id': str(uuid4()), 'comment': 'Проверьте урну'}
    assert inspectors[0].post(checked + '/comments', json=inspector_message).status_code == 201
    assert owner.post(endpoint + '/assign', json={'operator_id': operator_ids[0], 'expected_version': 1}).status_code == 200
    def count(client, path):
        detail = client.get(path + f'/{id}').json()
        listing = client.get(path).json()['items'][0]
        assert detail['unanswered_comments'] == listing['unanswered_comments']
        return listing['unanswered_comments']
    assert count(inspectors[0], inspection) == 0
    assert count(owner, inbox) == 1 and count(operators[0], inbox) == 0
    # Merely reading the card, history and pictures must not clear the notification.
    assert owner.get(endpoint + '/events').status_code == 200
    assert count(owner, inbox) == 1
    admin_message = {'client_id': str(uuid4()), 'comment': 'Приняли в работу'}
    assert owner.post(endpoint + '/comments', json=admin_message).status_code == 201
    assert count(owner, inbox) == 0
    assert count(inspectors[0], inspection) == 1 and count(operators[0], inbox) == 0
    assert operators[0].post(endpoint + '/comments', json={'client_id': str(uuid4()), 'comment': 'Выезжаю'}).status_code == 201
    assert count(operators[0], inbox) == 0 and count(owner, inbox) == 1
    assert count(inspectors[0], inspection) == 1
    # An idempotent retry of an older reply does not acknowledge newer messages.
    assert owner.post(endpoint + '/comments', json=admin_message).status_code == 201
    assert count(owner, inbox) == 1
    assert inspectors[0].post(checked + '/comments', json={'client_id': str(uuid4()), 'comment': 'Жду результат'}).status_code == 201
    assert count(inspectors[0], inspection) == 0
    assert count(owner, inbox) == 2 and count(operators[0], inbox) == 0
    assert inspectors[1].get(inspection).status_code == 404


def test_inspector_changes_task_status_without_managing_or_publishing_an_appeal(workflow):
    owner, scopes, operators, operator_ids, addresses, inspectors = workflow
    inbox = scopes[0].prefix + '/api/appeals'
    inspection = f'/api/inspection/organizations/{scopes[0].id}/appeals'
    id = multipart(inspectors[0], inspection, inspector_metadata(scopes[0], addresses[0])).json()['id']
    endpoint, checked = inbox + f'/{id}', inspection + f'/{id}'
    assert owner.post(endpoint + '/assign', json={'operator_id': operator_ids[0], 'expected_version': 1}).status_code == 200
    detail = inspectors[0].get(checked).json()
    assert detail['version'] == 2 and detail['can_set_task_status']
    assert not detail['can_manage'] and not detail['can_execute']
    assert inspectors[1].post(checked + '/task-status', json={'status': 'COMPLETED', 'expected_version': 2}).status_code == 404
    assert inspectors[0].post(checked + '/task-status', json={'status': 'RESOLVED', 'expected_version': 2}).status_code == 422
    for status, version in [('COMPLETED', 2), ('CANCELLED', 3)]:
        result = inspectors[0].post(checked + '/task-status', json={'status': status, 'expected_version': version})
        assert result.status_code == 200, result.text
        task = operators[0].get(endpoint).json()
        assert task['status'] == task['task']['status'] == status
    assert inspectors[0].post(checked + '/task-status', json={'status': 'COMPLETED', 'expected_version': 2}).status_code == 409
    events = owner.get(endpoint + '/events').json()['items']
    changes = [item for item in events if item['kind'] == 'STATUS']
    assert [(item['status'], item['actor_role']) for item in changes] == [('COMPLETED', 'INSPECTOR'), ('CANCELLED', 'INSPECTOR')]
    assert owner.get(endpoint).json()['cancelled_by_inspector']
    assert owner.post(endpoint + '/archive', json={'archived': True, 'expected_version': 4}).status_code == 200
    assert owner.get(inbox, params={'archived': True}).json()['items'][0]['id'] == id
    assert owner.post(endpoint + '/archive', json={'archived': False, 'expected_version': 5}).status_code == 200
    closed = multipart(owner, endpoint + '/close', {'comment': 'Принято решение', 'expected_version': 4}, False)
    assert closed.status_code == 200, closed.text
    assert not inspectors[0].get(checked).json()['can_set_task_status']
    assert inspectors[0].post(checked + '/task-status', json={'status': 'COMPLETED', 'expected_version': 7}).status_code == 409
    # A new complaint need not have an operator assignment to receive the inspector's decision.
    other = multipart(inspectors[0], inspection, inspector_metadata(scopes[0], addresses[0])).json()['id']
    result = inspectors[0].post(inspection + f'/{other}/task-status', json={'status': 'COMPLETED', 'expected_version': 1})
    assert result.status_code == 200, result.text


def test_admin_closes_or_refuses_without_photos_and_publishes_only_the_response(workflow):
    owner, scopes, operators, operator_ids, addresses, inspectors = workflow
    inbox = scopes[0].prefix + '/api/appeals'
    with TestClient(public_app) as citizen:
        for status in ('RESOLVED', 'DECLINED', 'CANCELLED', 'REJECTED'):
            created = submit(citizen, metadata(scopes[0], addresses[0]))
            id = int(created.json()['number'].split('-')[-1])
            endpoint = inbox + f'/{id}'
            version = 1
            if status != 'RESOLVED':
                assert owner.post(endpoint + '/assign', json={'operator_id': operator_ids[0], 'expected_version': 1}).status_code == 200
                version = 2
            assert multipart(owner, endpoint + '/close', {'status': status, 'comment': '  ', 'expected_version': version}, False).status_code == 422
            result = multipart(owner, endpoint + '/close', {'status': status, 'comment': 'Ответ по обращению', 'expected_version': version}, False)
            assert result.status_code == 200, result.text
            public = citizen.get(f'/api/public/appeals/wall/{id}').json()
            assert public['status'] == status and public['response']['photos'] == []
            assert public['response']['comment'] == 'Ответ по обращению'
            assert 'unanswered_comments' not in public
            if status != 'RESOLVED':
                assert operators[0].get(endpoint).json()['task']['status'] == 'CANCELLED'
            checked = f'/api/inspection/organizations/{scopes[0].id}/appeals/{id}'
            assert not inspectors[0].get(checked).json()['can_set_task_status']
            assert owner.post(endpoint + '/archive', json={'archived': True, 'expected_version': version + 1}).status_code == 200
            assert citizen.get(f'/api/public/appeals/wall/{id}').json()['response'] == public['response']
            assert owner.post(endpoint + '/archive', json={'archived': False, 'expected_version': version + 2}).status_code == 200


@pytest.mark.parametrize('status,label', [('CANCELLED', 'Задача отменена'), ('REJECTED', 'Исполнитель отклонил')])
@pytest.mark.parametrize('public', [True, False])
def test_final_cancel_or_reject_stops_task_preserves_visibility_and_can_reopen(workflow, status, label, public):
    owner, scopes, operators, operator_ids, addresses, inspectors = workflow
    inbox = scopes[0].prefix + '/api/appeals'
    inspection = f'/api/inspection/organizations/{scopes[0].id}/appeals'
    with TestClient(public_app) as citizen:
        created = (submit(citizen, metadata(scopes[0], addresses[0])) if public else
                   multipart(inspectors[0], inspection, inspector_metadata(scopes[0], addresses[0])))
        assert created.status_code == 201, created.text
        id = int(created.json()['number'].split('-')[-1])
        endpoint, checked = inbox + f'/{id}', inspection + f'/{id}'
        assert owner.post(endpoint + '/assign', json={'operator_id': operator_ids[0], 'expected_version': 1}).status_code == 200
        decision = {'status': status, 'comment': 'Уникальное объяснение решения', 'expected_version': 2}
        # Final decisions require the close action and the administrator's role.
        assert owner.patch(endpoint, json={'status': status, 'owner_note': '', 'expected_version': 2}).status_code == 422
        assert multipart(operators[0], endpoint + '/close', decision).status_code == 403
        closed = multipart(owner, endpoint + '/close', decision)
        assert closed.status_code == 200, closed.text
        detail = owner.get(endpoint).json()
        assert detail['status'] == status and detail['resolved_at'] and detail['is_final']
        assert detail['task']['status'] == 'CANCELLED' and len(detail['response_photos']) == 1
        assert owner.get(inbox, params={'status': status, 'q': 'Уникальное объяснение'}).json()['total'] == 1
        assert inspectors[0].get(inspection, params={'status': status}).json()['total'] == 1
        assert not inspectors[0].get(checked).json()['can_set_task_status']
        assert inspectors[0].post(checked + '/task-status', json={'status': 'COMPLETED', 'expected_version': 3}).status_code == (403 if public else 409)
        assert multipart(operators[0], endpoint + '/result', {'status': 'COMPLETED', 'comment': 'Поздний отчёт', 'expected_version': 3}).status_code == 409
        assert owner.post(endpoint + '/assign', json={'operator_id': operator_ids[0], 'expected_version': 3}).status_code == 409
        assert multipart(owner, endpoint + '/close', {**decision, 'expected_version': 3}, False).status_code == 409
        assert owner.get(inbox + '/notifications').json()['new_count'] == 0
        assert operators[0].get(inbox + '/notifications').json()['new_count'] == 0
        wall_url = f'/api/public/appeals/wall/{id}'
        if public:
            wall = citizen.get(wall_url).json()
            assert wall['status'] == status and wall['response']['comment'] == decision['comment']
            photo_url = wall['response']['photos'][0]['url']
            assert citizen.get(photo_url).status_code == 200
            assert label in citizen.get(f'/a/{id}').text
        else:
            assert citizen.get(wall_url).status_code == 404
            assert citizen.get(f'/a/{id}').status_code == 404
        assert owner.post(endpoint + '/archive', json={'archived': True, 'expected_version': 3}).status_code == 200
        archived = owner.get(inbox, params={'archived': True, 'status': status}).json()
        assert archived['total'] == 1 and archived['items'][0]['status'] == status
        assert owner.post(endpoint + '/archive', json={'archived': False, 'expected_version': 4}).status_code == 200
        assert owner.get(endpoint).json()['status'] == status
        assert owner.patch(endpoint, json={'status': 'IN_REVIEW', 'owner_note': '', 'expected_version': 3}).status_code == 200
        assert owner.post(endpoint + '/assign', json={'operator_id': operator_ids[0], 'expected_version': 4}).status_code == 200
        if public:
            assert citizen.get(wall_url).json()['response'] is None
            assert citizen.get(photo_url).status_code == 404


def test_executor_result_can_be_finalized_with_same_status_and_reopened_without_old_answer(workflow):
    owner, scopes, operators, operator_ids, addresses, _ = workflow
    inbox = scopes[0].prefix + '/api/appeals'
    with TestClient(public_app) as citizen:
        for status in ('CANCELLED', 'REJECTED'):
            created = submit(citizen, metadata(scopes[0], addresses[0]))
            id = int(created.json()['number'].split('-')[-1])
            endpoint = inbox + f'/{id}'
            assign = {'operator_id': operator_ids[0], 'expected_version': 1}
            assert owner.post(endpoint + '/assign', json=assign).status_code == 200
            report = {'status': status, 'comment': 'Служебный отчёт исполнителя', 'expected_version': 2}
            assert multipart(operators[0], endpoint + '/result', report).status_code == 200
            assert not owner.get(endpoint).json()['is_final']
            wall_url = f'/api/public/appeals/wall/{id}'
            wall = citizen.get(wall_url).json()
            assert wall['status'] == status and wall['response'] is None and not wall['is_final']
            assert owner.post(endpoint + '/archive', json={'archived': True, 'expected_version': 3}).status_code == 409
            closed = multipart(owner, endpoint + '/close', {'status': status, 'comment': 'Публичное объяснение организации', 'expected_version': 3}, False)
            assert closed.status_code == 200, closed.text
            wall = citizen.get(wall_url).json()
            assert wall['status'] == status and wall['is_final']
            assert wall['response']['comment'] == 'Публичное объяснение организации'
            assert 'Служебный отчёт исполнителя' not in citizen.get(wall_url).text
            assert owner.patch(endpoint, json={'status': 'IN_REVIEW', 'owner_note': '', 'expected_version': 4}).status_code == 200
            assert owner.get(endpoint).json()['resolved_at'] is None
            assert owner.post(endpoint + '/assign', json={**assign, 'expected_version': 5}).status_code == 200
            assert multipart(operators[0], endpoint + '/result', {**report, 'expected_version': 6}).status_code == 200
            wall = citizen.get(wall_url).json()
            assert wall['status'] == status and not wall['is_final'] and wall['response'] is None


def test_operator_updates_only_their_current_assignment_and_loses_access_after_reassignment(workflow):
    from sqlalchemy.orm import Session

    from app.db import engine
    from app.models import User
    from app.organization_context import organization_scope

    owner, scopes, operators, operator_ids, addresses, inspectors = workflow
    scope = scopes[0]
    with organization_scope(scope), Session(engine()) as tenant:
        other = User(login='another-operator', name='Другой оператор', role='OPERATOR', active=True,
                     password_hash=tenant.get(User, operator_ids[0]).password_hash)
        tenant.add(other)
        tenant.flush()
        other_id = other.id
        tenant.commit()
    inbox = scope.prefix + '/api/appeals'
    inspection = f'/api/inspection/organizations/{scope.id}/appeals'
    ids = [multipart(inspectors[0], inspection, inspector_metadata(scope, addresses[0])).json()['id'] for _ in range(2)]
    for id, operator_id in zip(ids, [operator_ids[0], other_id], strict=True):
        assert owner.post(inbox + f'/{id}/assign', json={'operator_id': operator_id, 'expected_version': 1}).status_code == 200
    mine, foreign = [inbox + f'/{id}' for id in ids]
    assert operators[0].post(mine + '/task-status', json={'status': 'IN_PROGRESS', 'expected_version': 2}).status_code == 200
    assert [item['id'] for item in operators[0].get(inbox).json()['items']] == [ids[0]]
    assert operators[0].post(foreign + '/task-status', json={'status': 'ASSIGNED', 'expected_version': 2}).status_code == 404
    assert multipart(operators[0], foreign + '/result', {'status': 'COMPLETED', 'comment': 'Чужая задача', 'expected_version': 2}).status_code == 404
    assert operators[0].post(inspection + f'/{ids[0]}/task-status', json={'status': 'COMPLETED', 'expected_version': 3}).status_code in (401, 403)
    assert owner.post(mine + '/assign', json={'operator_id': other_id, 'expected_version': 3}).status_code == 200
    assert operators[0].get(mine).status_code == 404
    assert operators[0].get(inbox).json()['total'] == 0
    assert operators[0].post(mine + '/task-status', json={'status': 'IN_PROGRESS', 'expected_version': 4}).status_code == 404
    assert multipart(operators[0], mine + '/result', {'status': 'CANCELLED', 'comment': 'Уже переназначено', 'expected_version': 4}).status_code == 404


def test_read_checks_and_personal_forwarding_do_not_grant_task_chat_access(workflow):
    owner, scopes, operators, operator_ids, addresses, inspectors = workflow
    scope = scopes[0]
    inspection_base = f"/api/inspection/organizations/{scope.id}/appeals"
    created = multipart(inspectors[0], inspection_base, inspector_metadata(scope, addresses[0]))
    appeal_id = created.json()["id"]
    inspection_endpoint = f"{inspection_base}/{appeal_id}"
    endpoint = scope.prefix + f"/api/appeals/{appeal_id}"
    sent = inspectors[0].post(inspection_endpoint + "/comments",
                             json={"client_id": str(uuid4()), "comment": "Важное уточнение"})
    message_id = sent.json()["id"]
    through = {"through_id": message_id, "channel": "inspector"}
    assert owner.get(endpoint + "/events?channel=inspector").json()["unanswered_comments"] == 1
    assert operators[0].post(endpoint + "/events/read", json=through).status_code == 404
    assert owner.post(endpoint + "/events/read", json=through).status_code == 200
    assert owner.get(endpoint + "/events?channel=inspector").json()["unanswered_comments"] == 1
    inspector_history = inspectors[0].get(inspection_endpoint + "/events", params={"after": message_id}).json()
    assert inspector_history["items"] == [] and inspector_history["read_ids"] == [message_id]
    path = scope.prefix + f"/api/operator-chats/{operator_ids[0]}/messages"
    payload = {"client_id": str(uuid4()), "forward_task_message_id": message_id}
    forwarded = owner.post(path, json=payload)
    assert forwarded.status_code == 201, forwarded.text
    assert forwarded.json()["forwarded_name"] == "Проверяющий 0"
    assert forwarded.json()["body"] == "Важное уточнение"
    assert owner.post(path, json=payload).json()["id"] == forwarded.json()["id"]
    assert operators[0].get(endpoint + "/events?channel=inspector").status_code == 404
    assert owner.post(scopes[1].prefix + f"/api/operator-chats/{operator_ids[1]}/messages", json=payload).status_code == 404


def test_task_edits_and_archive_photo_reply_are_recorded(workflow):
    from PIL import Image
    from sqlalchemy.orm import Session

    from app.db import engine
    from app.media import media_path
    from app.models import ExchangeState, Inbox, Photo
    from app.organization_context import organization_scope

    owner, scopes, operators, operator_ids, addresses, inspectors = workflow
    scope = scopes[0]
    created = multipart(inspectors[0], f'/api/inspection/organizations/{scope.id}/appeals',
                        inspector_metadata(scope, addresses[0]))
    assert created.status_code == 201, created.text
    endpoint = scope.prefix + f'/api/appeals/{created.json()["id"]}'
    before = owner.get(endpoint).json()
    edit = {'expected_version': before['version'], 'status': before['status'], 'owner_note': '',
            'subject': 'Уточнённая задача', 'description': 'Обновлённое описание'}
    assert owner.patch(endpoint, json=edit).status_code == 200
    assert owner.patch(endpoint, json=edit).status_code == 409
    history = owner.get(endpoint + '/changes').json()
    assert history[0]['changes']['description'] == [before['description'], edit['description']]
    assert history[0]['actor'] and history[0]['at']

    assert owner.post(endpoint + '/assign', json={'operator_id': operator_ids[0],
                      'expected_version': before['version'] + 1}).status_code == 200
    with organization_scope(scope), Session(engine()) as db:
        db.get(ExchangeState, 1).intake_cohort = 'production'
        for photo_id in (10, 20):
            db.add(Inbox(id=photo_id, max_chat_id=100, message_id=str(photo_id), payload={}))
            db.flush()
            db.add(Photo(id=photo_id, inbox_id=photo_id, attachment_index=0, cohort='production',
                         max_chat_id=100, chat_name='Чат', max_message_id=str(photo_id),
                         status='ACCEPTED', sha256=f'{photo_id:064x}'))
            Image.new('RGB', (320, 240), 'green').save(media_path(photo_id, preview=True))
        db.commit()
    body = {'client_id': str(uuid4()), 'photo_ids': [10, 20], 'channel': 'executor'}
    missing = owner.post(endpoint + '/photo-comments', json={**body, 'photo_ids': [10, 999]})
    assert missing.status_code == 404
    sent = owner.post(endpoint + '/photo-comments', json=body)
    assert sent.status_code == 201, sent.text
    assert owner.post(endpoint + '/photo-comments', json=body).json() == sent.json()
    events = operators[0].get(endpoint + '/events').json()['items']
    replies = [item for item in events if item['kind'] == 'COMMENT']
    assert len(replies) == 1 and len(replies[0]['files']) == 2
    for file in replies[0]['files']:
        assert operators[0].get(file['url']).status_code == 200

    offered = owner.get(endpoint + '/close-chat-photos')
    assert offered.status_code == 200, offered.text
    chat_ids = [item['id'] for item in offered.json()['items']]
    assert set(chat_ids) == {item['id'] for item in replies[0]['files']}
    assert operators[0].get(endpoint + '/close-chat-photos').status_code == 403
    version = owner.get(endpoint).json()['version']
    close = {'comment': 'Результат принят', 'expected_version': version, 'chat_photo_ids': [chat_ids[0]],
             'photo_ids': [20]}
    assert multipart(owner, endpoint + '/close', {**close, 'photo_ids': [999]}, False).status_code == 404
    assert multipart(owner, endpoint + '/close', {**close, 'chat_photo_ids': [str(uuid4())]}, False).status_code == 404
    result = multipart(owner, endpoint + '/close', close, False)
    assert result.status_code == 200, result.text
    assert len(owner.get(endpoint).json()['response_photos']) == 2


def test_publish_chat_photos_without_copying_files(workflow):
    from base64 import b64encode
    from io import BytesIO
    from zipfile import ZipFile

    from sqlalchemy import func, select
    from test_appeal_images import frame

    from app.models import AppealAttachment, AppealFile

    owner, scopes, operators, operator_ids, addresses, _ = workflow
    scope = scopes[0]
    with TestClient(public_app) as citizen:
        receipt = submit(citizen, metadata(scope, addresses[0]))
        assert receipt.status_code == 201
        appeal_id = owner.get(scope.prefix + "/api/appeals").json()["items"][0]["id"]
        path = scope.prefix + f"/api/appeals/{appeal_id}"
        wall = f"/api/public/appeals/wall/{appeal_id}"
        assert owner.post(path + "/assign", json={"operator_id": operator_ids[0], "expected_version": 1}).is_success
        jpeg = b64encode(frame(size=(300, 240))).decode()
        for count in (7, 6):
            sent = operators[0].post(path + "/comments", json={"client_id": str(uuid4()), "screenshots": [jpeg] * count})
            assert sent.status_code == 201, sent.text
        available = owner.get(path + "/close-chat-photos").json()["items"]
        ids = [file["id"] for file in available]
        assert len(ids) == 13
        chosen, private = ids[:-1], ids[-1]
        assert citizen.get(wall + "/results/" + chosen[0]).status_code == 404
        version = owner.get(path).json()["version"]
        close = {"comment": "Готово", "expected_version": version, "chat_photo_ids": chosen + [chosen[0]]}
        assert multipart(operators[0], path + "/close", close, False).status_code == 403
        assert submit(citizen, metadata(scopes[1], addresses[1])).is_success
        other = scopes[1].prefix + "/api/appeals"
        other += "/" + str(owner.get(other).json()["items"][0]["id"])
        assert owner.post(other + "/comments", json={"client_id": str(uuid4()), "screenshots": [jpeg]}).is_success
        foreign_id = owner.get(other + "/close-chat-photos").json()["items"][0]["id"]
        assert multipart(owner, path + "/close", {**close, "chat_photo_ids": chosen + [foreign_id]}, False).status_code == 404
        assert multipart(owner, path + "/close", close, False).is_success
        assert {item["id"] for item in citizen.get(wall).json()["response"]["photos"]} == set(chosen)
        assert citizen.get(wall + "/results/" + private).status_code == 404
        assert owner.get(path + "/attachments/" + private).status_code == 404
        with control_session() as db:
            assert db.scalar(select(func.count()).select_from(AppealAttachment)
                             .where(AppealAttachment.appeal_id == appeal_id)) == 0
            source = db.get(AppealFile, chosen[0]).content
        assert citizen.get(wall + "/results/" + chosen[0]).content == source
        assert owner.get(path + "/response-photos/download", params={"photo_id": chosen[0]}).content == source
        archive = owner.get(path + "/response-photos/download", params={"photo_id": chosen})
        assert archive.is_success
        with ZipFile(BytesIO(archive.content)) as files:
            assert len(files.namelist()) == len(chosen)
        assert owner.get(path + "/response-photos/download", params={"photo_id": private}).status_code == 404
        assert owner.patch(path, json={"status": "IN_REVIEW", "owner_note": "", "expected_version": version + 1}).is_success
        assert citizen.get(wall + "/results/" + chosen[0]).status_code == 404
        assert multipart(owner, path + "/close", {**close, "expected_version": version + 2, "chat_photo_ids": [private]}, False).is_success
        assert citizen.get(wall + "/results/" + chosen[0]).status_code == 404
        assert citizen.get(wall + "/results/" + private).is_success
