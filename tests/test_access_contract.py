"""P0 access-contract regression: backend access_allowed is authoritative."""

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import httpx
import pytest
import respx

from pastuh_ads import ApiTimeoutError, InteractiveOpBlock, PastuhAdsClient
from pastuh_ads.interactive import _BlockState
from pastuh_ads.models import OpTask

from test_interactive import API_KEY, BASE, FakeTelegram, _op_list_payload, _status_payload

UID = 555_101
CHAT = 555_101


def make_client() -> PastuhAdsClient:
    return PastuhAdsClient(base_url=BASE, api_key=API_KEY, source_id=50, placement_id=7, max_retries=0)


def make_block(client: PastuhAdsClient, tg: FakeTelegram, **kw) -> InteractiveOpBlock:
    return InteractiveOpBlock(
        client,
        send_message=tg.send,
        edit_markup=tg.edit_markup,
        delete_message=tg.delete,
        edit_text=tg.edit_text,
        auto_sync=False,
        **kw,
    )


def make_task(task_id: int = 11) -> OpTask:
    return OpTask(
        task_id=task_id,
        slot=1,
        advertised_resource_id=1,
        target_type="public_channel",
        action_type="subscription_confirmed",
        title="Task",
        username="chan",
        url="https://t.me/chan",
        instruction_text=None,
        action_button_text="Открыть канал",
        verification_hint=None,
    )


def fresh_state() -> _BlockState:
    return _BlockState(op_session_id=77, telegram_user_id=UID, chat_id=CHAT)


@pytest.mark.parametrize(("access", "completed"), [(True, True), (False, False)])
def test_empty_op_completion_requires_backend_access(access: bool, completed: bool):
    """A/B: пустой OP завершён только при access_allowed=true; пустой
    incomplete_ids при false не является доказательством доступа."""
    client = make_client(); tg = FakeTelegram(); block = make_block(client, tg)
    state = fresh_state()
    block._merge_tasks(state, [], access)
    assert state.completed is completed
    assert state.access_allowed is completed


def test_incomplete_tasks_do_not_complete():
    """C: невыполненные задания всегда блокируют completion."""
    client = make_client(); tg = FakeTelegram(); block = make_block(client, tg)
    state = fresh_state()
    block._merge_tasks(state, [make_task()], False)
    assert state.incomplete_ids == {11}
    assert not state.completed and not state.access_allowed


@pytest.mark.parametrize(("access", "completed"), [(True, True), (False, False)])
def test_all_tasks_confirmed_still_requires_backend_access(access: bool, completed: bool):
    """D/E: даже если все задания сервером подтверждены, SDK не выдаёт
    доступ самостоятельно при authoritative access_allowed=false."""
    client = make_client(); tg = FakeTelegram(); block = make_block(client, tg)
    state = fresh_state()
    task = make_task()
    block._merge_tasks(state, [task], False)
    block._merge_tasks(state, [task], access, incomplete_ids=set())
    assert state.incomplete_ids == set()
    assert 11 in state.server_done_ids
    assert state.completed is completed
    assert state.access_allowed is completed


def test_access_until_backend_decision_is_sticky_only_after_grant():
    """F/G: access_until обрабатывается backend'ом в access_allowed. После
    серверного grant он монотонен; истёкший/непредоставленный доступ не
    синтезируется SDK локально."""
    client = make_client(); tg = FakeTelegram(); block = make_block(client, tg)
    state = fresh_state()
    block._merge_tasks(state, [], False)
    assert not state.completed
    block._merge_tasks(state, [], True)
    assert state.completed and state.access_allowed
    block._merge_tasks(state, [], False)
    assert state.completed and state.access_allowed


def test_local_task_completion_is_not_access_decision():
    """Settlement/verification задания убирает кнопку, но completion ждёт
    серверного access_allowed — нельзя выдать доступ при backend mismatch."""
    client = make_client(); tg = FakeTelegram(); block = make_block(client, tg)
    state = fresh_state()
    task = make_task()
    block._merge_tasks(state, [task], False)
    block._complete_task(state, task)
    assert 11 in state.paid_done_ids
    assert state.incomplete_ids == set()
    assert not state.completed and not state.access_allowed


def test_sync_empty_incomplete_false_does_not_complete():
    """Sync/snapshot path: пустой incomplete при access=false не завершает OP."""
    client = make_client(); tg = FakeTelegram(); block = make_block(client, tg)
    state = fresh_state()
    state.incomplete_ids = set()
    changed = block._apply_snapshot(
        state, [], False,
        (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(), "passed",
    )
    assert not state.completed and not state.access_allowed
    assert changed in (True, False)


@respx.mock
async def test_timeout_or_api_unavailable_does_not_grant_access():
    """H: timeout/API unavailable — ошибка наружу/в retry, но не доступ."""
    respx.post(f"{BASE}/op-list").mock(side_effect=httpx.ConnectTimeout("timeout"))
    client = make_client(); tg = FakeTelegram(); block = make_block(client, tg)
    with pytest.raises(ApiTimeoutError):
        await block.open(UID, CHAT)
    assert UID not in block._states
    assert not tg.text_edits
    await client.aclose()


@respx.mock
async def test_repeated_start_and_callback_fire_on_completed_once():
    """I/J/regression on_completed: повторный /start и повторный callback не
    создают второй partner-handler вызов в пределах той же OP session."""
    events: list[tuple[int, int]] = []

    async def hook(uid: int, sid: int) -> None:
        events.append((uid, sid))

    empty_true = _op_list_payload([], session_id=77, access=True)
    respx.post(f"{BASE}/op-list").mock(return_value=httpx.Response(200, json=empty_true))
    respx.post(f"{BASE}/op-sessions/77/shown").mock(return_value=httpx.Response(
        200, json={"status": "ok", "op_session_id": 77, "session_status": "completed"}))
    respx.post(f"{BASE}/op-sessions/77/check").mock(return_value=httpx.Response(
        200, json=_status_payload([], [], session_id=77, access=True)))

    client = make_client(); tg = FakeTelegram(); block = make_block(client, tg, on_completed=hook)
    await block.open(UID, CHAT)
    await asyncio.sleep(0.02)
    await block.open(UID, CHAT)          # повторный /start
    await block.handle_callback(UID, CHAT, "paop:check")
    await block.handle_callback(UID, CHAT, "paop:check")
    await asyncio.sleep(0.05)

    assert events == [(UID, 77)]
    await block.aclose(); await client.aclose()
