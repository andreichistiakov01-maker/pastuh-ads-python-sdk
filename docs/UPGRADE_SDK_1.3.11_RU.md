# Upgrade Guide — Partner SDK 1.3.10 → 1.3.11 (B06-008)

Релиз-кандидат под B06-008: окно доступа после paid-click и очистка
завершённой клавиатуры. Ломающих изменений API нет.

## Что изменилось

1. **Окно доступа (access window).** Backend начиная с f4478fc после
   последнего paid-click держит OP в состоянии
   `session_status=completed` + `access_allowed=false` +
   `access_grant_at=<ISO8601 дедлайн>` примерно 5 секунд
   (`op_access_grant_delay_seconds`, default 5.0). Доступ открывается
   только после дедлайна — и в `/check`/`/status`, и в `/op-sessions/sync`.

2. **Автоматическое завершение.** Пользователю НЕ нужен ещё один клик:
   supervised sync-loop SDK продолжает опрос внутри окна, а 1.3.11
   дополнительно ставит точный пересинк на `access_grant_at + 0.5с`
   (по `server_time` ответа sync; на старых серверах без поля — обычный
   ~2с интервал). Неблокирующе, без дублирующих callback и всплесков
   polling; `on_completed` вызывается ровно один раз.

3. **Чистая завершённая клавиатура.** При `access_allowed=true` блок
   показывает «🎉 Все задания выполнены. Доступ открыт!» с пустой
   клавиатурой — рекламные кнопки (включая tokenless destination-строку)
   снимаются. Внутри окна destination-строки по-прежнему видны, пока
   блок не завершён.

4. **Новые поля моделей** (optional, backward compatible):
   `SessionStatusResponse.access_grant_at`,
   `SessionSyncItem.access_grant_at`.

## Обратная совместимость

- 1.3.11 на backend **до** f4478fc: `access_grant_at` отсутствует в
  ответах → поведение эквивалентно 1.3.10, кроме очистки завершённой
  клавиатуры (destination-строки на completed-блоке больше не держатся).
- 1.3.10 на backend f4478fc+: работает, но показывает устаревший
  визуальный контракт (destination-строка на завершённом блоке до ~5с
  cleanup) и завершает сессию только по исходному интервалу sync.
- `tokenless_cleanup_delay_seconds` / `cleanup_completed` сохранены
  как no-op для совместимости — удалять вызовы не обязательно.
- Идемпотентность повторных кликов (`charged=false`), монотонный merge
  заданий, exactly-once `on_completed` — без изменений.

## Процедура обновления

```bash
pip install -U pastuh-ads==1.3.11
python -c "import pastuh_ads; print(pastuh_ads.__version__)"  # → 1.3.11
```

Никаких изменений кода интеграции не требуется. После деплоя
проверьте один живой OP-flow: последний tokenless-тап → ~5с пауза →
автоматическое сообщение «Доступ открыт!» без кнопок.

## Откат

```bash
pip install pastuh-ads==1.3.10
```

Откат безопасен: 1.3.10 корректно обрабатывает `access_allowed=false`
внутри окна (блок остаётся активным, auto-sync дожидается доступа
обычным интервалом).
