from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import json
import pytest
from fastapi import HTTPException
from Mojing.api.routes.task_actions import perform_task_action
from Mojing.delivery.cards import task_card
from Mojing.storage.subagent_store import SubagentStore
from simpleclaw.core.messages import ToolResultMessage
from simpleclaw.runtime.task_protocol import TaskEnvelope


class DB:
    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        yield self

    async def execute(self, *_args):
        return None


def container():
    rows = {'old': SimpleNamespace(task_id='old', tenant_key='u1', status='failed',
        task_type='skin_diary_generation', session_key='skin_diary:u1',
        input_json={'diary_date': '2026-09-05'}, tool_name='generate_skin_diary')}
    async def get(key): return rows.get(key)
    async def submit(task, **_kwargs):
        rows[task.task_id] = SimpleNamespace(status='queued')
    return SimpleNamespace(db=DB(), runtime_task_repo=SimpleNamespace(get=get, mark_cancelled=AsyncMock(),
        get_retry_envelope=AsyncMock(side_effect=lambda _id: TaskEnvelope(task_type='skin_diary_generation',
            stream='skin_diary', tenant_key='u1', session_key='skin_diary:u1',
            scope_key='skin_diary_generation:u1', service_role='mojing:skin-diary',
            payload={'diary_date': '2026-09-05'}))),
        runtime=SimpleNamespace(submit_task=AsyncMock(side_effect=submit))), rows


@pytest.mark.asyncio
async def test_retry_reuses_stable_id_and_saved_payload():
    c, _ = container()
    args = dict(tenant_key='u1', task_id='old', action='retry', idempotency_key='once')
    first = await perform_task_action(c, **args)
    second = await perform_task_action(c, **args)
    assert first['task_id'] == second['task_id'] != 'old'
    assert second['replay']
    assert c.runtime.submit_task.await_count == 1
    submitted = c.runtime.submit_task.await_args.args[0]
    assert submitted.payload == {'diary_date': '2026-09-05'}
    assert submitted.stream == 'skin_diary'


@pytest.mark.asyncio
async def test_cross_user_task_is_not_disclosed_or_executed():
    c, _ = container()
    with pytest.raises(HTTPException) as caught:
        await perform_task_action(c, tenant_key='other', task_id='old', action='retry', idempotency_key='once')
    assert caught.value.status_code == 404
    c.runtime.submit_task.assert_not_awaited()


@pytest.mark.asyncio
async def test_active_task_cannot_retry_but_can_cancel():
    c, rows = container()
    rows['old'].status = 'running'
    with pytest.raises(HTTPException):
        await perform_task_action(c, tenant_key='u1', task_id='old', action='retry', idempotency_key='once')
    result = await perform_task_action(c, tenant_key='u1', task_id='old', action='cancel', idempotency_key='cancel')
    assert result['status'] == 'cancelled'
    c.runtime_task_repo.mark_cancelled.assert_awaited_once()


def test_background_subagent_cards_target_origin_and_dedupe_snapshots():
    store = object.__new__(SubagentStore)
    store._card_delivery = Mock()
    card = task_card(card_id='diary:1', source_kind='skin_diary', title='日记', body='处理中', task_id='t1')
    message = ToolResultMessage(call_id='call', content=json.dumps({'card': card}))
    store._project_tool_cards([message, message], tenant_key='u1', origin_session_key='main:chat1')
    store._card_delivery.schedule_activation_reply.assert_called_once()
    kwargs = store._card_delivery.schedule_activation_reply.call_args.kwargs
    assert kwargs['internal_session_key'] == 'main:chat1'
    assert kwargs['card']['task']['task_id'] == 't1'
    store._card_delivery.reset_mock()
    store._project_tool_cards([message], tenant_key='u1', origin_session_key=None)
    store._card_delivery.schedule_activation_reply.assert_not_called()

@pytest.mark.asyncio
async def test_retry_recovers_from_enqueue_failure_without_new_identity():
    c, rows = container()
    args = dict(tenant_key='u1', task_id='old', action='retry', idempotency_key='once')
    first = await perform_task_action(c, **args)
    rows[first['task_id']] = SimpleNamespace(status='failed', summary='runtime task enqueue failed', queue_message_id=None)
    second = await perform_task_action(c, **args)
    assert first['task_id'] == second['task_id']
    assert c.runtime.submit_task.await_count == 2


@pytest.mark.asyncio
async def test_cancelled_worker_does_not_execute_or_requeue():
    from Mojing.runtime.hosting.task_worker import TaskWorker
    queue = SimpleNamespace(ack=AsyncMock(), enqueue=AsyncMock())
    executor = AsyncMock()
    state = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(status='cancelled')))
    worker = TaskWorker(queue, 'skin_diary', executors={'skin_diary_generation': executor}, task_state_store=state)
    task = TaskEnvelope(task_type='skin_diary_generation', stream='skin_diary', payload={})
    msg = SimpleNamespace(task=task)
    await worker._handle(msg)
    await worker._handle_failure(msg, RuntimeError('late failure'))
    executor.assert_not_awaited()
    queue.enqueue.assert_not_awaited()
    assert queue.ack.await_count == 2


@pytest.mark.asyncio
async def test_action_route_rejects_missing_auth_and_malformed_payload(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from Mojing.api.routes.task_actions import router
    app = FastAPI()
    app.include_router(router)
    monkeypatch.setenv('MOJING_AGENT_PROJECTION_TOKEN', 'local-test-token')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.post('/internal/tasks/t/retry', json={})).status_code == 401
        assert (await client.post('/internal/tasks/t/retry', json=[], headers={'Authorization': 'Bearer local-test-token'})).status_code == 400
