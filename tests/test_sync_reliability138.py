"""Fault-injection тесты надёжности sync-loop (SDK 1.3.8).

Покрытие инцидента session133: фоновый цикл умер silently, completion
не дошёл до клавиатуры. 1.3.8: supervised loop — любое исключение
итерации логируется и не убивает цикл; активная OP не считается idle.
"""

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import httpx
import pytest
import respx

from pastuh_ads import interactive as interactive_mod
from pastuh_ads import InteractiveOpBlock

from test_interactive import BASE, API_KEY, FakeTelegram, _task
from test_auto_sync import (
    UID, CHAT, TWO_CHANNELS, make_block, _snap, _wait, _mock_open, _sync_body,
    client, tg,  # fixtures регистрируются импортом
)


@pytest.fixture(autouse=True)
def fast_schedule(monkeypatch):
    monkeypatch.setattr(interactive_mod, "_SYNC_PHASES", ((0.6, 0.03), (1.2, 0.06), (1.8, 0.1)))
    monkeypatch.setattr(interactive_mod, "_SYNC_IDLE_INTERVAL", 0.15)
    monkeypatch.setattr(interactive_mod, "_SYNC_IDLE_GIVEUP", 3.0)
    monkeypatch.setattr(interactive_mod, "_SYNC_JITTER", 0.0)
    monkeypatch.setattr(interactive_mod, "_SYNC_FIRST_DELAY", 0.01)
    monkeypatch.setattr(interactive_mod, "_SYNC_MIN_INTERVAL_FLOOR", 0.01)
    monkeypatch.setattr(interactive_mod, "_SYNC_FALLBACK_MIN_INTERVAL", 0.03)


@respx.mock
async def test_loop_survives_unexpected_iteration_exception(client, tg, monkeypatch):
    """Исключение ВНЕ _sync_due (state parsing / merge / expired) —
    цикл логирует и продолжает работу, не умирая silently."""
    _mock_open(TWO_CHANNELS)
    sync = respx.post(f"{BASE}/op-sessions/sync").mock(return_value=httpx.Response(
        200, json=_sync_body(_snap(77, [], [11, 12], access=True))))

    block = make_block(client, tg)
    errors: list[tuple[str, BaseException]] = []
    block._on_error = lambda ctx, exc: errors.append((ctx, exc))

    # Ломаем _expired однократно — TypeError в теле итерации, а не в _sync_due.
    original_expired = block._expired
    state = {"calls": 0, "broken": False}

    def flaky_expired(st):
        # Первые вызовы — из open() critical path: пропускаем. Ломаем
        # однократно ПОЗДНИЙ вызов — тот, что приходится на итерацию цикла.
        state["calls"] += 1
        if state["calls"] > 2 and not state["broken"]:
            state["broken"] = True
            raise TypeError("simulated naive/aware datetime comparison")
        return original_expired(st)

    monkeypatch.setattr(block, "_expired", flaky_expired)

    await block.open(UID, CHAT)
    assert await _wait(lambda: tg.text_edits, timeout=3.0), "completion render не дошёл — цикл умер"
    assert tg.text_edits[-1][2] == interactive_mod._COMPLETED_TEXT
    assert any(ctx == "sync_loop_iteration" for ctx, _ in errors), "исключение итерации не залогировано"
    await client.aclose()


@respx.mock
async def test_loop_recovers_after_network_loss(client, tg, monkeypatch):
    """Временная потеря сети: ошибки транспорта → backoff → восстановление."""
    _mock_open(TWO_CHANNELS)
    attempts = {"n": 0}

    def flaky_sync(req):
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise httpx.ConnectError("network unreachable")
        return httpx.Response(200, json=_sync_body(_snap(77, [], [11, 12], access=True)))

    respx.post(f"{BASE}/op-sessions/sync").mock(side_effect=flaky_sync)
    # backoff base 2с в бою — ускоряем через pause window
    orig_backoff = InteractiveOpBlock._sync_backoff

    def fast_backoff(self, exc, *, base, cap):
        orig_backoff(self, exc, base=base, cap=cap)
        self._sync_pause_until = min(self._sync_pause_until, __import__("time").monotonic() + 0.05)

    monkeypatch.setattr(InteractiveOpBlock, "_sync_backoff", fast_backoff)

    block = make_block(client, tg, sync_active_interval_seconds=0.02)
    await block.open(UID, CHAT)
    assert await _wait(lambda: tg.text_edits, timeout=3.0), "нет восстановления после потери сети"
    assert attempts["n"] >= 3
    await client.aclose()


@respx.mock
async def test_active_op_never_decays_to_idle_polling(client, tg, monkeypatch):
    monkeypatch.setattr(interactive_mod, "_SYNC_IDLE_GIVEUP", 7200.0)  # боевое значение
    """1.3.8: активная OP на минутах 15/20/29 — НЕ 120-секундный idle-poll.

    Пользователь в других ботах/каналах — не idle. Интервал активной
    сессии ограничен sync_active_interval_seconds независимо от давности
    последнего действия пользователя.
    """
    block = make_block(client, tg)
    now = 1_000_000.0

    class FakeState:
        last_activity_mono = 0.0  # действие было очень давно

    st = FakeState()
    for minute in (15, 20, 29):
        st.last_activity_mono = now - minute * 60
        interval = block._sync_interval(st, now)
        assert interval is not None, f"минута {minute}: опрос остановлен"
        assert interval <= block._sync_active_interval, (
            f"минута {minute}: интервал {interval}s превышает активный {block._sync_active_interval}s")
    await client.aclose()


@respx.mock
async def test_completion_exactly_once(client, tg):
    """on_completed — ровно один раз даже при дублировании снимков."""
    _mock_open(TWO_CHANNELS)
    respx.post(f"{BASE}/op-sessions/sync").mock(return_value=httpx.Response(
        200, json=_sync_body(_snap(77, [], [11, 12], access=True))))
    completions: list[tuple[int, int]] = []

    block = make_block(client, tg, on_completed=lambda uid, sid: completions.append((uid, sid)))
    await block.open(UID, CHAT)
    assert await _wait(lambda: completions, timeout=2.0)
    await asyncio.sleep(0.3)
    assert len(completions) == 1, f"completion вызван {len(completions)} раз"
    await client.aclose()


@respx.mock
async def test_no_duplicate_loops_on_repeated_activity(client, tg):
    """Повторные open/callback не плодят параллельные циклы."""
    _mock_open(TWO_CHANNELS)
    respx.post(f"{BASE}/op-sessions/sync").mock(return_value=httpx.Response(
        200, json=_sync_body(_snap(77, [11, 12], []))))

    block = make_block(client, tg, sync_active_interval_seconds=0.02)
    await block.open(UID, CHAT)
    first_task = block._sync_task
    assert first_task is not None
    await block.open(UID, CHAT)
    await asyncio.sleep(0.05)
    assert block._sync_task is first_task, "создан дублирующий цикл"
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_resume_completed_session_cleans_keyboard(client, tg):
    """Resume после рестарта: серверная completion подхватывается,
    клавиатура зачищается, доступ открывается — без действий пользователя."""
    _mock_open(TWO_CHANNELS)
    respx.post(f"{BASE}/op-sessions/sync").mock(return_value=httpx.Response(
        200, json=_sync_body(_snap(77, [11, 12], []))))

    block = make_block(client, tg, sync_active_interval_seconds=0.02)
    await block.open(UID, CHAT)
    assert await _wait(lambda: tg.edits or tg.sent, timeout=1.0)
    dump = block.dump_state()
    await block.aclose()

    # «Процесс перезапущен»: сервер уже завершил сессию.
    respx.post(f"{BASE}/op-sessions/sync").mock(return_value=httpx.Response(
        200, json=_sync_body(_snap(77, [], [11, 12], access=True))))
    respx.get(f"{BASE}/op-sessions/77/status").mock(return_value=httpx.Response(
        200, json={
            "op_session_id": 77, "session_status": "completed", "access_allowed": True,
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            "tasks": [], "incomplete_tasks": [], "missing_channels": [],
        }))

    block2 = make_block(client, tg)
    block2.restore_state(dump)
    completions: list = []
    block2._on_completed = lambda uid, sid: completions.append(uid)
    await block2.resume()
    assert await _wait(lambda: tg.text_edits, timeout=2.0), "completed-клавиатура не зачищена после resume"
    assert tg.text_edits[-1][2] == interactive_mod._COMPLETED_TEXT
    await client.aclose()


@respx.mock
async def test_expiry_without_completion_grants_no_access(client, tg):
    """Истёкшая незавершённая сессия: доступ НЕ открывается автоматически."""
    _mock_open(TWO_CHANNELS)
    expired_body = {
        "sessions": [{
            "op_session_id": 77, "session_status": "expired", "access_allowed": False,
            "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
            "completed_task_ids": [], "incomplete_task_ids": [11, 12],
        }],
        "unknown_session_ids": [],
    }
    respx.post(f"{BASE}/op-sessions/sync").mock(return_value=httpx.Response(200, json=expired_body))

    completions: list = []
    block = make_block(client, tg, on_completed=lambda uid, sid: completions.append(uid))
    await block.open(UID, CHAT)
    await asyncio.sleep(0.4)
    assert not completions, "expiry открыло доступ — недопустимо"
    assert not any(t[2] == interactive_mod._COMPLETED_TEXT for t in tg.text_edits)
    await client.aclose()
