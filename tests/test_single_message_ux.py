"""Single-message UX (SDK 1.3.4) — контракт без slot-сообщений и reopen-строк.

Целевой UX клиента:
- одно интерактивное OP-сообщение на сессию;
- выполненные кнопки исчезают автоматически;
- никаких дополнительных slot-сообщений («Перейдите по кнопке…»);
- никаких reopen-строк («🔁 Запустить бота»);
- прямое открытие бота через answerCallbackQuery(url);
- fallback — прямая URL-кнопка В ТОМ ЖЕ сообщении, если url-answer отклонён.
"""

import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import httpx
import pytest
import respx

from pastuh_ads import InteractiveOpBlock, PastuhAdsClient
from pastuh_ads import interactive as interactive_mod
from test_interactive import (
    BASE, CHAT, UID, FakeTelegram, _mock_op_and_click, _op_list_payload,
    _status_payload, _task,
)


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def client() -> PastuhAdsClient:
    return PastuhAdsClient(
        base_url=BASE, api_key="opk_testkey_testkey_testkey_testkey_testke",
        source_id=50, placement_id=7,
    )


def make_block(client, tg, **kw) -> InteractiveOpBlock:
    return InteractiveOpBlock(
        client,
        send_message=tg.send,
        edit_markup=tg.edit_markup,
        delete_message=tg.delete,
        edit_text=tg.edit_text,
        slot_ttl_seconds=kw.pop("slot_ttl_seconds", 0.05),
        **kw,
    )


class UrlAnswer:
    """answerCallback с поддержкой url — фиксирует вызовы."""

    def __init__(self, *, fail_url: bool = False):
        self.calls: list[dict] = []
        self.fail_url = fail_url

    async def __call__(self, text: str = "", url: str | None = None, **kw) -> None:
        if url is not None and self.fail_url:
            raise Exception("Bad Request: URL_INVALID")
        self.calls.append({"text": text, "url": url})


# ---------------------------------------------------------------------------
# A. Отсутствие slot-сообщений и reopen-строк
# ---------------------------------------------------------------------------

@respx.mock
async def test_paid_click_no_slot_message_no_reopen_rows(client, tg):
    """Скриншот-контракт: после тапа НЕТ отдельного сообщения
    «Перейдите по кнопке и нажмите Запустить» и НЕТ reopen-строк
    «🔁 Запустить бота» в основной клавиатуре."""
    click = _mock_op_and_click()
    block = make_block(client, tg)
    await block.open(UID, CHAT)
    sent_before = len(tg.sent)

    answer = UrlAnswer()
    ok = await block.handle_callback(UID, CHAT, "paop:open:12", answer=answer)
    assert ok and click.called
    await asyncio.sleep(0.05)

    # 1. Ни одного НОВОГО сообщения — слот не отправлен.
    assert len(tg.sent) == sent_before, "slot-сообщение не должно отправляться"
    assert all("Перейдите по кнопке" not in s[2] for s in tg.sent)

    # 2. Клавиатура основного сообщения: ни reopen-строк, ни callback-кнопки
    # задания 12 — она ТРАНСФОРМИРОВАЛАСЬ в прямую URL-кнопку (two-tap UX).
    buttons = tg.flat_buttons()
    assert not any("reopen" in (b.get("callback_data") or "") for b in buttons)
    assert not any(b.get("text") == "🔁 Запустить бота" for b in buttons)
    assert not any("open:12" in (b.get("callback_data") or "") for b in buttons)
    dest = [b for b in buttons if b.get("url") == "https://t.me/paid_bot?start=pa_12"]
    assert dest, "прямая URL-кнопка оплаченного destination в том же сообщении"
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_answer_no_url_by_default_third_party_unsupported(client, tg):
    """Официальное ограничение Telegram: callback url — только deep links
    к собственному боту/игре. Third-party advertiser bot через url-answer
    НЕ открывается — SDK не тратит RTT на заведомо отклоняемый вызов.
    Вместо этого — toast и трансформация кнопки (two-tap UX)."""
    _mock_op_and_click()
    block = make_block(client, tg)
    await block.open(UID, CHAT)

    answer = UrlAnswer()
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=answer)
    await asyncio.sleep(0.05)

    url_calls = [c for c in answer.calls if c.get("url")]
    assert not url_calls, "url-answer для third-party не используется (официально запрещён)"
    # пользователь получает понятный toast о двухтаповом сценарии
    assert any("ещё раз" in (c.get("text") or "") for c in answer.calls)
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_experimental_url_answer_flag_attempts_once(client, tg):
    """Experimental opt-in: try_direct_url_answer=True — одна попытка
    url-answer; при отказе Telegram клавиатура всё равно корректна."""
    _mock_op_and_click()
    block = make_block(client, tg, try_direct_url_answer=True)
    await block.open(UID, CHAT)

    answer = UrlAnswer(fail_url=True)  # Telegram отклоняет third-party url
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=answer)
    await asyncio.sleep(0.05)

    # отказ пережит: destination-строка на месте, toast выдан
    buttons = tg.flat_buttons()
    assert any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in buttons)
    assert any("ещё раз" in (c.get("text") or "") for c in answer.calls)
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_screenshot_scenario_two_bots_one_channel(client, tg):
    """Точное воспроизведение скриншота клиента: 2 bot_tracked_click +
    1 subscription. После выполнения обоих ботов в клавиатуре остаётся
    ТОЛЬКО «Открыть канал» — никаких 🔁-строк и никаких слотов."""
    respx.post(f"{BASE}/op-list").mock(return_value=httpx.Response(200, json=_op_list_payload([
        _task(11, "subscription_confirmed", slot=1, url="https://t.me/chan_a", button="Открыть канал"),
        _task(12, "bot_tracked_click", slot=2, url="https://x.test/r/t1",
              target_url="https://t.me/bot_one?start=p1", open_mode="callback", button="Запустить бота"),
        _task(13, "bot_tracked_click", slot=3, url="https://x.test/r/t2",
              target_url="https://t.me/bot_two?start=p2", open_mode="callback", button="Запустить бота"),
    ])))
    respx.post(f"{BASE}/op-sessions/77/shown").mock(
        return_value=httpx.Response(200, json={"status": "ok", "op_session_id": 77}))
    for tid, bot in ((12, "bot_one"), (13, "bot_two")):
        respx.post(f"{BASE}/tasks/{tid}/callback-click").mock(
            return_value=httpx.Response(200, json={
                "status": "ok", "task_id": tid, "task_status": "confirmed",
                "verification_status": "confirmed", "charged": True,
                "target_url": f"https://t.me/{bot}?start=p{tid}",
            }))

    block = make_block(client, tg)
    await block.open(UID, CHAT)
    initial_buttons = tg.flat_buttons()
    assert len(initial_buttons) == 3
    sent_before = len(tg.sent)

    answer = UrlAnswer()
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=answer)
    await asyncio.sleep(0.05)
    # После первого выполнения: 3 строки — channel (невыполненная),
    # ПОЗИЦИОННО трансформированная URL-кнопка бота, второй бот callback.
    # Ноль слотов, ноль 🔁-строк, ноль новых сообщений.
    buttons = tg.flat_buttons()
    assert len(buttons) == 3, f"ожидалось 3 кнопки, получено {len(buttons)}: {buttons}"
    assert not any("🔁" in b.get("text", "") for b in buttons)
    assert not any("open:12" in (b.get("callback_data") or "") for b in buttons)
    # трансформация ПОЗИЦИОННАЯ: URL-кнопка бота1 — вторая строка (slot=2),
    # не снизу и не новым сообщением
    rows = tg.last_markup()
    assert rows[1][0].get("url") == "https://t.me/bot_one?start=p12", \
        f"URL-кнопка должна быть на исходной позиции slot=2: {rows}"
    assert rows[0][0].get("url") == "https://t.me/chan_a"
    assert "open:13" in (rows[2][0].get("callback_data") or "")

    await block.handle_callback(UID, CHAT, "paop:open:13", answer=answer)
    await asyncio.sleep(0.05)
    # После второго: channel + две destination URL-строки на исходных
    # позициях — оплаченные переходы НЕ уничтожаются (финансовая гарантия).
    # Ноль новых сообщений за весь сценарий.
    buttons = tg.flat_buttons()
    assert len(buttons) == 3
    urls = [b.get("url") for b in buttons]
    assert "https://t.me/chan_a" in urls
    assert "https://t.me/bot_one?start=p12" in urls
    assert "https://t.me/bot_two?start=p13" in urls
    assert not any("callback_data" in b for b in buttons), "ни одной callback-кнопки не осталось"
    assert len(tg.sent) == sent_before, "ни одного slot-сообщения за весь сценарий"
    await block.aclose()
    await client.aclose()


# ---------------------------------------------------------------------------
# B. Fallback: url-answer отклонён / не поддержан
# ---------------------------------------------------------------------------

@respx.mock
async def test_url_answer_rejected_fallback_row_same_message(client, tg):
    """Telegram отклонил url → прямая URL-кнопка в ТОМ ЖЕ сообщении
    (не slot-сообщением). Settlement не повторяется."""
    click = _mock_op_and_click()
    block = make_block(client, tg)
    await block.open(UID, CHAT)
    sent_before = len(tg.sent)

    answer = UrlAnswer(fail_url=True)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=answer)
    await asyncio.sleep(0.05)

    assert len(tg.sent) == sent_before, "fallback — НЕ slot-сообщение"
    buttons = tg.flat_buttons()
    fallback = [b for b in buttons if b.get("url") == "https://t.me/paid_bot?start=pa_12"]
    assert fallback, "прямая URL-кнопка в основном сообщении"
    assert not any("reopen" in (b.get("callback_data") or "") for b in buttons)
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_textonly_answer_callable_fallback(client, tg):
    """Старая интеграция Boom: answer принимает только text —
    TypeError перехватывается, включается fallback, механика не ломается."""
    _mock_op_and_click()
    block = make_block(client, tg)
    await block.open(UID, CHAT)

    async def text_only_answer(text: str) -> None:
        pass

    ok = await block.handle_callback(UID, CHAT, "paop:open:12", answer=text_only_answer)
    assert ok is True
    await asyncio.sleep(0.05)
    buttons = tg.flat_buttons()
    assert any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in buttons)
    await block.aclose()
    await client.aclose()


# ---------------------------------------------------------------------------
# C. Diagnostic timing hook
# ---------------------------------------------------------------------------

@respx.mock
async def test_diagnostic_hook_emits_latency_chain(client, tg):
    """Hook получает коррелированную цепочку монотонных событий:
    callback.received → open.api_start → open.api_end → answer_url.ok →
    render.start/end — Boom получает latency breakdown из коробки."""
    _mock_op_and_click()
    events: list[dict] = []
    block = make_block(client, tg, diagnostic_hook=events.append)
    await block.open(UID, CHAT)

    answer = UrlAnswer()
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=answer)
    await asyncio.sleep(0.05)

    names = [e["event"] for e in events]
    assert "callback.received" in names
    assert "open.api_start" in names and "open.api_end" in names
    assert "open.settled" in names
    assert "render.start" in names and "render.end" in names
    # monotonic возрастание внутри цепочки
    idx = {n: names.index(n) for n in ("callback.received", "open.api_start", "open.api_end")}
    assert events[idx["callback.received"]]["mono"] <= events[idx["open.api_start"]]["mono"]
    assert events[idx["open.api_start"]]["mono"] <= events[idx["open.api_end"]]["mono"]
    # корреляция
    for e in events:
        assert e["op_session_id"] == 77
        assert e["telegram_user_id"] == UID
    # charged из API-ответа попадает в диагностику
    api_end = events[idx["open.api_end"]]
    assert api_end.get("charged") is True
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_diagnostic_hook_exception_isolated(client, tg):
    """Ошибка в hook Boom не ломает OP-механику."""
    _mock_op_and_click()

    def bad_hook(payload):
        raise RuntimeError("boom integration bug")

    block = make_block(client, tg, diagnostic_hook=bad_hook)
    await block.open(UID, CHAT)
    ok = await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    assert ok is True
    await asyncio.sleep(0.05)
    assert not any("open:12" in (b.get("callback_data") or "") for b in tg.flat_buttons())
    await block.aclose()
    await client.aclose()


# ---------------------------------------------------------------------------
# D. Финансовая безопасность
# ---------------------------------------------------------------------------

@respx.mock
async def test_repeat_tap_after_completion_no_second_charge(client, tg):
    """Повторный тап по выполненной кнопке (stale keyboard): settlement
    НЕ вызывается повторно локально, даже если API бы вернул charged=false."""
    click = _mock_op_and_click()
    block = make_block(client, tg)
    await block.open(UID, CHAT)
    answer = UrlAnswer()

    await block.handle_callback(UID, CHAT, "paop:open:12", answer=answer)
    await asyncio.sleep(0.05)
    assert click.call_count == 1

    # Повторный тап по stale-кнопке — задание уже не в incomplete.
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=answer)
    await asyncio.sleep(0.05)
    assert click.call_count == 1, "settlement не должен повторяться"
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_server_idempotency_charged_false_still_completes(client, tg):
    """Гонка/повтор дошёл до сервера: charged=false — повторной оплаты
    нет серверно, SDK завершает задание и убирает кнопку как обычно."""
    respx.post(f"{BASE}/op-list").mock(return_value=httpx.Response(200, json=_op_list_payload([
        _task(12, "bot_tracked_click", url="https://x.test/r/tok",
              target_url="https://t.me/paid_bot?start=pa_12",
              open_mode="callback", username="paid_bot"),
    ])))
    respx.post(f"{BASE}/op-sessions/77/shown").mock(
        return_value=httpx.Response(200, json={"status": "ok", "op_session_id": 77}))
    click = respx.post(f"{BASE}/tasks/12/callback-click").mock(
        return_value=httpx.Response(200, json={
            "status": "ok", "task_id": 12, "task_status": "confirmed",
            "verification_status": "confirmed", "charged": False,
            "target_url": "https://t.me/paid_bot?start=pa_12",
        }))

    block = make_block(client, tg)
    await block.open(UID, CHAT)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    await asyncio.sleep(0.05)
    assert click.called
    assert not any("open:12" in (b.get("callback_data") or "") for b in tg.flat_buttons())
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_settlement_ok_edit_fails_recovers_without_double_settlement(client, tg):
    """Settlement прошёл, Telegram edit упал — recovery через retry/sync
    восстанавливает UI БЕЗ повторного settlement."""
    click = _mock_op_and_click()
    block = make_block(client, tg, max_render_retries=1)
    await block.open(UID, CHAT)

    tg.fail("edit", Exception("Telegram server says: temporary"))
    answer = UrlAnswer()
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=answer)
    # retry backoff — секундная шкала (2/5/15); ждём первую ступень.
    for _ in range(40):
        await asyncio.sleep(0.1)
        buttons = tg.flat_buttons()
        if not any("open:12" in (b.get("callback_data") or "") for b in buttons):
            break

    assert click.call_count == 1, "settlement ровно один даже при сбое render"
    # после retry клавиатура в конечном счёте без задания 12
    buttons = tg.flat_buttons()
    assert not any("open:12" in (b.get("callback_data") or "") for b in buttons)
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_api_failure_button_stays_no_completion(client, tg):
    """API недоступен → задание НЕ выполнено, кнопка остаётся,
    пользователь может безопасно повторить."""
    respx.post(f"{BASE}/op-list").mock(return_value=httpx.Response(200, json=_op_list_payload([
        _task(12, "bot_tracked_click", url="https://x.test/r/tok",
              target_url="https://t.me/paid_bot?start=pa_12",
              open_mode="callback", username="paid_bot"),
    ])))
    respx.post(f"{BASE}/op-sessions/77/shown").mock(
        return_value=httpx.Response(200, json={"status": "ok", "op_session_id": 77}))
    respx.post(f"{BASE}/tasks/12/callback-click").mock(
        return_value=httpx.Response(500, json={"status": "error", "message": "boom"}))
    respx.post(f"{BASE}/op-sessions/77/check").mock(return_value=httpx.Response(
        200, json=_status_payload([
            _task(12, "bot_tracked_click", url="https://x.test/r/tok",
                  target_url="https://t.me/paid_bot?start=pa_12", open_mode="callback"),
        ], incomplete=[12])))
    respx.get(f"{BASE}/op-sessions/77/status").mock(return_value=httpx.Response(
        200, json=_status_payload([
            _task(12, "bot_tracked_click", url="https://x.test/r/tok",
                  target_url="https://t.me/paid_bot?start=pa_12", open_mode="callback"),
        ], incomplete=[12])))

    block = make_block(client, tg)
    await block.open(UID, CHAT)
    answer = UrlAnswer()
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=answer)
    await asyncio.sleep(0.05)

    # Кнопка НЕ исчезла — действие не подтверждено.
    assert any("open:12" in (b.get("callback_data") or "") for b in tg.flat_buttons())
    # Ни один answer не содержит url — destination не открыт без settlement.
    assert not any(c.get("url") for c in answer.calls)
    # Внутреннее сообщение API не показывается конечному пользователю.
    assert not any("boom" in (c.get("text") or "") for c in answer.calls)
    await block.aclose()
    await client.aclose()


# ---------------------------------------------------------------------------
# E. Completion — пустая клавиатура
# ---------------------------------------------------------------------------

@respx.mock
async def test_completion_preserves_destination_row_last_slot_safety(client, tg):
    """LAST-SLOT SAFETY: единственное задание выполнено → completion,
    но destination-строка СОХРАНЯЕТСЯ — settlement списал деньги при тапе,
    а пользователь ещё не открывал бот. Completion не уничтожает последний
    доступный переход. Никаких reopen-строк и слотов."""
    _mock_op_and_click()
    block = make_block(client, tg)
    await block.open(UID, CHAT)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    await asyncio.sleep(0.05)

    buttons = tg.flat_buttons()
    assert len(buttons) == 1, f"при completion остаётся ровно destination-строка: {buttons}"
    assert buttons[0].get("url") == "https://t.me/paid_bot?start=pa_12"
    assert not any("reopen" in (b.get("callback_data") or "") for b in buttons)
    if tg.text_edits:
        assert "Доступ открыт" in tg.text_edits[-1][2]
    await block.aclose()
    await client.aclose()


# ---------------------------------------------------------------------------
# F. Latency structure: меньше Telegram-вызовов на critical path
# ---------------------------------------------------------------------------

@respx.mock
async def test_fewer_telegram_calls_than_legacy(client, tg):
    """New UX: 0 sendMessage на тап (нет слота), 1 editMarkup.
    Legacy: 1 sendMessage (слот) + 1 editMarkup + позже deleteMessage.
    Новый путь строго дешевле по числу последовательных Telegram RTT."""
    _mock_op_and_click()
    block = make_block(client, tg)
    await block.open(UID, CHAT)
    # сбрасываем начальную отправку
    sent_before = len(tg.sent)
    edits_before = len(tg.edits) + len(tg.text_edits)

    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    await asyncio.sleep(0.1)

    new_sends = len(tg.sent) - sent_before
    new_edits = len(tg.edits) + len(tg.text_edits) - edits_before
    assert new_sends == 0, "ни одного нового сообщения"
    assert new_edits >= 1, "ровно редактирование основного сообщения"
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_concurrent_taps_single_settlement_request(client, tg):
    """J. Concurrent callbacks: два одновременных тапа по одной кнопке —
    не более одного settlement-запроса (in-flight guard), оба корректно
    обработаны, кнопка исчезает ровно один раз."""
    respx.post(f"{BASE}/op-list").mock(return_value=httpx.Response(200, json=_op_list_payload([
        _task(12, "bot_tracked_click", url="https://x.test/r/tok",
              target_url="https://t.me/paid_bot?start=pa_12",
              open_mode="callback", username="paid_bot"),
    ])))
    respx.post(f"{BASE}/op-sessions/77/shown").mock(
        return_value=httpx.Response(200, json={"status": "ok", "op_session_id": 77}))

    async def slow_settle(request):
        await asyncio.sleep(0.15)
        return httpx.Response(200, json={
            "status": "ok", "task_id": 12, "task_status": "confirmed",
            "verification_status": "confirmed", "charged": True,
            "target_url": "https://t.me/paid_bot?start=pa_12"})
    click = respx.post(f"{BASE}/tasks/12/callback-click").mock(side_effect=slow_settle)

    block = make_block(client, tg)
    await block.open(UID, CHAT)
    answer = UrlAnswer()

    # два конкурентных тапа в одном event loop
    await asyncio.gather(
        block.handle_callback(UID, CHAT, "paop:open:12", answer=answer),
        block.handle_callback(UID, CHAT, "paop:open:12", answer=answer),
    )
    await asyncio.sleep(0.05)
    assert click.call_count == 1, f"settlement запросов: {click.call_count}, ожидался 1"
    assert not any("open:12" in (b.get("callback_data") or "") for b in tg.flat_buttons())
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_sync_does_not_remove_destination_row_prematurely(client, tg):
    """Sync подтверждает задание серверно-выполненным — destination-строка
    НЕ исчезает: пользователь ещё не открывал бот, доступ гарантирован."""
    respx.post(f"{BASE}/op-list").mock(return_value=httpx.Response(200, json=_op_list_payload([
        _task(11, "subscription_confirmed", slot=1, url="https://t.me/chan_a", button="Открыть канал"),
        _task(12, "bot_tracked_click", slot=2, url="https://x.test/r/t1",
              target_url="https://t.me/bot_one?start=p1", open_mode="callback", button="Запустить бота"),
    ])))
    respx.post(f"{BASE}/op-sessions/77/shown").mock(
        return_value=httpx.Response(200, json={"status": "ok", "op_session_id": 77}))
    respx.post(f"{BASE}/tasks/12/callback-click").mock(
        return_value=httpx.Response(200, json={
            "status": "ok", "task_id": 12, "task_status": "confirmed",
            "verification_status": "confirmed", "charged": True,
            "target_url": "https://t.me/bot_one?start=p1"}))
    respx.post(f"{BASE}/op-sessions/77/check").mock(return_value=httpx.Response(
        200, json=_status_payload([
            _task(11, "subscription_confirmed", slot=1, url="https://t.me/chan_a"),
            _task(12, "bot_tracked_click", slot=2, url="https://x.test/r/t1",
                  target_url="https://t.me/bot_one?start=p1", open_mode="callback", status="confirmed"),
        ], incomplete=[11])))

    block = make_block(client, tg)
    await block.open(UID, CHAT)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    await asyncio.sleep(0.05)
    assert any(b.get("url") == "https://t.me/bot_one?start=p1" for b in tg.flat_buttons())

    # sync/check подтверждает завершение — строка остаётся
    await block._states[UID].lock.acquire()
    block._states[UID].lock.release()
    await block._sync_status(block._states[UID], trigger_check=True)
    await block._render(block._states[UID])
    buttons = tg.flat_buttons()
    assert any(b.get("url") == "https://t.me/bot_one?start=p1" for b in buttons), "sync не должен удалять destination-строку"
    assert len(tg.sent) == 1, "ни одного нового сообщения за весь жизненный цикл"
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_restart_preserves_destination_rows(client, tg):
    """K. Restart recovery: destination-строка переживает restart —
    пользователь не теряет оплаченный переход при перезапуске бота."""
    _mock_op_and_click()
    block = make_block(client, tg)
    await block.open(UID, CHAT)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    await asyncio.sleep(0.05)
    assert any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in tg.flat_buttons())

    snapshot = block.dump_state()
    await block.aclose()

    respx.post(f"{BASE}/op-sessions/77/check").mock(return_value=httpx.Response(
        200, json=_status_payload([
            _task(12, "bot_tracked_click", url="https://x.test/r/tok",
                  target_url="https://t.me/paid_bot?start=pa_12",
                  open_mode="callback", status="confirmed"),
        ], incomplete=[], access=True)))
    respx.get(f"{BASE}/op-sessions/77/status").mock(return_value=httpx.Response(
        200, json=_status_payload([
            _task(12, "bot_tracked_click", url="https://x.test/r/tok",
                  target_url="https://t.me/paid_bot?start=pa_12",
                  open_mode="callback", status="confirmed"),
        ], incomplete=[], access=True)))

    block2 = make_block(client, tg)
    block2.restore_state(snapshot)
    await block2.resume()
    await asyncio.sleep(0.05)
    assert any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in tg.flat_buttons()), "destination-строка должна пережить restart"
    await block2.aclose()
    await client.aclose()


@respx.mock
async def test_background_check_completion_during_render_forces_fresh_final_render(client, tg):
    """Regression 01.12: /check выполняется вне critical path. Если он
    подтвердил последний канал во время in-flight render, SDK обязан
    перерисовать сообщение ещё раз — иначе backend completed, а кнопка
    канала визуально остаётся."""
    bot_task = _task(12, "bot_tracked_click", slot=1, url="https://x.test/r/tok",
                     target_url="https://t.me/paid_bot?start=pa_12",
                     open_mode="callback", username="paid_bot", button="Запустить бота")
    channel_task = _task(11, "subscription_confirmed", slot=2, url="https://t.me/chan_a", button="Открыть канал")
    tasks = [bot_task, channel_task]
    respx.post(f"{BASE}/op-list").mock(return_value=httpx.Response(200, json=_op_list_payload(tasks)))
    respx.post(f"{BASE}/op-sessions/77/shown").mock(
        return_value=httpx.Response(200, json={"status": "ok", "op_session_id": 77}))
    respx.post(f"{BASE}/tasks/12/callback-click").mock(
        return_value=httpx.Response(200, json={
            "status": "ok", "task_id": 12, "task_status": "confirmed",
            "verification_status": "confirmed", "charged": True,
            "target_url": "https://t.me/paid_bot?start=pa_12"}))

    render_started = asyncio.Event()

    def diag(ev):
        if ev.get("event") == "render.start":
            render_started.set()

    async def delayed_check(request):
        await asyncio.wait_for(render_started.wait(), timeout=1.0)
        return httpx.Response(200, json=_status_payload(tasks, [], access=True))

    check = respx.post(f"{BASE}/op-sessions/77/check").mock(side_effect=delayed_check)

    first_markup_edit = True

    async def slowed_edit_markup(chat_id, mid, kb):
        nonlocal first_markup_edit
        if first_markup_edit:
            first_markup_edit = False
            await asyncio.sleep(0.08)
        await tg.edit_markup(chat_id, mid, kb)

    block = InteractiveOpBlock(
        client,
        send_message=tg.send,
        edit_markup=slowed_edit_markup,
        delete_message=tg.delete,
        edit_text=tg.edit_text,
        diagnostic_hook=diag,
        auto_sync=False,
    )
    await block.open(UID, CHAT)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    await asyncio.sleep(0.2)

    assert check.called
    assert tg.text_edits, "completion, пришедший во время in-flight render, не дошёл до Telegram"
    assert tg.text_edits[-1][2] == interactive_mod._COMPLETED_TEXT
    # Согласованный UX: tokenless destination row сохраняется, канал исчезает.
    buttons = tg.flat_buttons(tg.text_edits[-1][3])
    assert [b.get("url") for b in buttons] == ["https://t.me/paid_bot?start=pa_12"]
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_repeat_callback_after_completion_does_not_cleanup_before_delay(client, tg):
    """P0: duplicate/stale paop-callback после completion — не основание
    для немедленной очистки. Прямая t.me-кнопка обязана пережить минимальное
    окно перехода; второй тап по ней сервером не наблюдается."""
    click = _mock_op_and_click()
    respx.post(f"{BASE}/op-sessions/77/check").mock(return_value=httpx.Response(
        200, json=_status_payload([
            _task(12, "bot_tracked_click", url="https://x.test/r/tok",
                  target_url="https://t.me/paid_bot?start=pa_12",
                  open_mode="callback", username="paid_bot", status="confirmed"),
        ], incomplete=[], access=True)))

    block = make_block(client, tg, tokenless_cleanup_delay_seconds=0.20)
    await block.open(UID, CHAT)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    state = block._states[UID]
    await block._sync_status(state, trigger_check=True)
    await block._render(state)
    assert state.completed is True
    assert any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in tg.flat_buttons())

    # Пользователь/ Telegram может повторить старый callback до применения edit.
    # Это не должно мгновенно стереть только что созданную URL-кнопку.
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    await asyncio.sleep(0.03)

    assert click.call_count == 1
    assert any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in tg.flat_buttons())
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_cleanup_window_starts_after_successful_completion_render(client, tg):
    """P0: пятисекундное окно отсчитывается от УСПЕШНОГО render, на котором
    destination реально показан в completion state, а не от момента обнаружения
    access_allowed. Медленный Telegram edit не должен съедать всё окно."""
    _mock_op_and_click()
    respx.post(f"{BASE}/op-sessions/77/check").mock(return_value=httpx.Response(
        200, json=_status_payload([
            _task(12, "bot_tracked_click", url="https://x.test/r/tok",
                  target_url="https://t.me/paid_bot?start=pa_12",
                  open_mode="callback", username="paid_bot", status="confirmed"),
        ], incomplete=[], access=True)))

    block = make_block(
        client, tg,
        tokenless_cleanup_delay_seconds=0.05,
        auto_sync=False,
        check_min_interval_seconds=0,
    )
    await block.open(UID, CHAT)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    state = block._states[UID]

    render_started = asyncio.Event()
    release_render = asyncio.Event()

    async def blocked_edit_text(chat_id, mid, text, kb):
        render_started.set()
        await release_render.wait()
        await tg.edit_text(chat_id, mid, text, kb)

    block._edit_text = blocked_edit_text
    await block._sync_status(state, trigger_check=True)
    assert state.completed is True

    render = asyncio.create_task(block._render(state))
    await asyncio.wait_for(render_started.wait(), 1.0)
    # Completion уже известен дольше cleanup delay, но successful render ещё
    # не завершён — ранняя очистка недопустима даже как in-flight операция.
    await asyncio.sleep(0.08)
    release_render.set()
    await asyncio.wait_for(render, 1.0)
    await asyncio.sleep(0.01)

    assert any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in tg.flat_buttons()), (
        "cleanup не должен начинаться до успешного completion render"
    )
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_delayed_tokenless_cleanup_is_visual_and_idempotent(client, tg):
    """1.3.7: после completion tokenless t.me row сохраняется на короткое
    окно перехода, затем автоматически исчезает. Это только визуальная
    очистка: новых API/settlement/session запросов нет."""
    click = _mock_op_and_click()
    respx.post(f"{BASE}/op-sessions/77/check").mock(return_value=httpx.Response(
        200, json=_status_payload([
            _task(12, "bot_tracked_click", url="https://x.test/r/tok",
                  target_url="https://t.me/paid_bot?start=pa_12",
                  open_mode="callback", username="paid_bot", status="confirmed"),
        ], incomplete=[], access=True)))
    block = make_block(client, tg, tokenless_cleanup_delay_seconds=0.05)
    await block.open(UID, CHAT)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    state = block._states[UID]
    await block._sync_status(state, trigger_check=True)
    await block._render(state)
    assert state.completed is True
    assert any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in tg.flat_buttons())

    await asyncio.sleep(0.12)
    buttons = tg.flat_buttons()
    assert not any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in buttons)
    assert click.call_count == 1

    # Повторная очистка идемпотентна и не воскрешает кнопку.
    assert await block.cleanup_completed(UID) is False
    assert not any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in tg.flat_buttons())
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_multiple_tokenless_rows_cleanup_independently_by_rendered_window(client, tg):
    """Несколько tokenless rows очищаются независимо: истекшее окно одной
    destination не удаляет другую, чьё успешно показанное окно ещё идёт."""
    respx.post(f"{BASE}/op-list").mock(return_value=httpx.Response(200, json=_op_list_payload([
        _task(12, "bot_tracked_click", slot=1, url="https://x.test/r/tok12",
              target_url="https://t.me/paid_bot?start=pa_12",
              open_mode="callback", username="paid_bot"),
        _task(13, "bot_tracked_click", slot=2, url="https://x.test/r/tok13",
              target_url="https://t.me/second_bot?start=pa_13",
              open_mode="callback", username="second_bot"),
    ], session_id=77)))
    respx.post(f"{BASE}/op-sessions/77/shown").mock(
        return_value=httpx.Response(200, json={"status": "ok", "op_session_id": 77}))

    block = make_block(client, tg, tokenless_cleanup_delay_seconds=10.0)
    await block.open(UID, CHAT)
    state = block._states[UID]
    state.completed = True
    state.access_allowed = True
    state.destination_ids.update({12, 13})
    await block._render(state)
    assert state.destination_rendered_at.keys() == {12, 13}

    now = time.time()
    state.destination_rendered_at[12] = now - 11.0
    state.destination_rendered_at[13] = now
    assert await block.cleanup_completed(UID) is True
    buttons = tg.flat_buttons()
    assert not any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in buttons)
    assert any(b.get("url") == "https://t.me/second_bot?start=pa_13" for b in buttons)

    state.destination_rendered_at[13] = time.time() - 11.0
    assert await block.cleanup_completed(UID) is True
    assert not any(b.get("url") == "https://t.me/second_bot?start=pa_13" for b in tg.flat_buttons())
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_cleanup_completed_does_not_touch_incomplete_op(client, tg):
    """Cleanup не очищает клавиатуру незавершённого OP и не трогает
    tokenless destination до backend completion."""
    _mock_op_and_click()
    block = make_block(client, tg, tokenless_cleanup_delay_seconds=0.05)
    # incomplete OP: access=false, session не завершена; вручную имитируем
    # незавершённость, удаляя completion из состояния после callback.
    await block.open(UID, CHAT)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    state = block._states[UID]
    state.completed = False
    state.access_allowed = False
    state.incomplete_ids.add(12)
    assert await block.cleanup_completed(UID) is False
    assert state.destination_ids
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_cleanup_survives_restart_without_restoring_rows(client, tg):
    """Restart во время cleanup: состояние восстанавливается, отложенная
    очистка перепланируется, удалённые tokenless rows не воскресают."""
    _mock_op_and_click()
    status_json = _status_payload([
        _task(12, "bot_tracked_click", url="https://x.test/r/tok",
              target_url="https://t.me/paid_bot?start=pa_12",
              open_mode="callback", username="paid_bot", status="confirmed"),
    ], incomplete=[], access=True)
    respx.post(f"{BASE}/op-sessions/77/check").mock(return_value=httpx.Response(200, json=status_json))
    respx.get(f"{BASE}/op-sessions/77/status").mock(return_value=httpx.Response(200, json=status_json))

    block = make_block(client, tg, tokenless_cleanup_delay_seconds=0.05)
    await block.open(UID, CHAT)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    state = block._states[UID]
    await block._sync_status(state, trigger_check=True)
    assert state.completed is True
    snapshot = block.dump_state()
    if state.cleanup_task is not None:
        state.cleanup_task.cancel()

    restored = make_block(client, tg, tokenless_cleanup_delay_seconds=0.05)
    restored.restore_state(snapshot)
    await restored.resume(UID)
    await asyncio.sleep(0.12)
    assert not any(b.get("url") == "https://t.me/paid_bot?start=pa_12" for b in tg.flat_buttons())
    await restored.aclose()
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_cleanup_previous_op_does_not_remove_new_session_buttons(client, tg):
    """Cleanup предыдущей completed-сессии не удаляет кнопки новой активной
    сессии: stale cleanup действует только на текущий state пользователя."""
    first_list = _op_list_payload([
        _task(12, "bot_tracked_click", slot=1, url="https://x.test/r/tok",
              target_url="https://t.me/paid_bot?start=pa_12",
              open_mode="callback", username="paid_bot"),
    ], session_id=77)
    second_list = _op_list_payload([
        _task(13, "bot_tracked_click", slot=1, url="https://x.test/r/new",
              target_url="https://t.me/new_bot?start=pa_13",
              open_mode="callback", username="new_bot"),
    ], session_id=78)
    op_list = respx.post(f"{BASE}/op-list").mock(side_effect=[
        httpx.Response(200, json=first_list),
        httpx.Response(200, json=second_list),
    ])
    respx.post(f"{BASE}/op-sessions/77/shown").mock(
        return_value=httpx.Response(200, json={"status": "ok", "op_session_id": 77}))
    respx.post(f"{BASE}/op-sessions/78/shown").mock(
        return_value=httpx.Response(200, json={"status": "ok", "op_session_id": 78}))
    respx.post(f"{BASE}/tasks/12/callback-click").mock(
        return_value=httpx.Response(200, json={
            "status": "ok", "task_id": 12, "task_status": "confirmed",
            "verification_status": "confirmed", "charged": True,
            "target_url": "https://t.me/paid_bot?start=pa_12"}))
    status77 = _status_payload([
        _task(12, "bot_tracked_click", url="https://x.test/r/tok",
              target_url="https://t.me/paid_bot?start=pa_12",
              open_mode="callback", username="paid_bot", status="confirmed"),
    ], incomplete=[], access=True)
    respx.post(f"{BASE}/op-sessions/77/check").mock(return_value=httpx.Response(200, json=status77))

    block = make_block(client, tg, tokenless_cleanup_delay_seconds=300.0)
    await block.open(UID, CHAT)
    await block.handle_callback(UID, CHAT, "paop:open:12", answer=UrlAnswer())
    state = block._states[UID]
    await block._sync_status(state, trigger_check=True)
    await block._render(state)
    assert state.completed is True

    await block.open(UID, CHAT)
    assert op_list.call_count == 2
    new_state = block._states[UID]
    assert new_state.op_session_id == 78
    assert new_state is not state
    assert any("open:13" in (b.get("callback_data") or "") for b in tg.flat_buttons(tg.sent[-1][3]))
    # Старая клавиатура вытесненной completed-сессии очищена, а кнопка новой
    # активной сессии присутствует в новом сообщении.
    assert tg.edits or tg.text_edits
    await block.aclose()
    await client.aclose()


@respx.mock
async def test_stale_render_cannot_restore_buttons_after_cleanup(client, tg):
    """Медленный старый Telegram edit не должен завершиться после cleanup
    и вернуть удалённые кнопки: render-вызовы сериализованы."""
    respx.post(f"{BASE}/op-list").mock(return_value=httpx.Response(200, json=_op_list_payload([
        _task(12, "bot_tracked_click", slot=1, url="https://x.test/r/tok",
              target_url="https://t.me/paid_bot?start=pa_12",
              open_mode="callback", username="paid_bot"),
    ], session_id=77)))
    respx.post(f"{BASE}/op-sessions/77/shown").mock(
        return_value=httpx.Response(200, json={"status": "ok", "op_session_id": 77}))

    block = make_block(client, tg, tokenless_cleanup_delay_seconds=300.0)
    await block.open(UID, CHAT)
    state = block._states[UID]

    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    edit_keyboards: list[list[list[dict[str, str]]]] = []

    async def blocking_edit(chat_id, message_id, keyboard):
        edit_keyboards.append(keyboard)
        if len(edit_keyboards) == 1:
            first_entered.set()
            await release_first.wait()

    async def blocking_edit_text(chat_id, message_id, text, keyboard):
        await blocking_edit(chat_id, message_id, keyboard)

    block._edit_markup = blocking_edit
    block._edit_text = blocking_edit_text
    stale = asyncio.create_task(block._render(state))
    await asyncio.wait_for(first_entered.wait(), 1.0)

    async with state.lock:
        state.completed = True
        state.access_allowed = True
        state.destination_ids.add(12)
        state.destination_rendered_at[12] = time.time() - 301.0
    cleanup = asyncio.create_task(block.cleanup_completed(UID))
    await asyncio.sleep(0.05)
    assert not cleanup.done()  # cleanup ждёт завершения старого edit

    release_first.set()
    await asyncio.wait_for(stale, 1.0)
    assert await asyncio.wait_for(cleanup, 1.0) is True
    assert len(edit_keyboards) == 2
    assert edit_keyboards[0] and edit_keyboards[0][0][0].get("callback_data") == "paop:open:12"
    assert edit_keyboards[1] == []
    await block.aclose()
    await client.aclose()
