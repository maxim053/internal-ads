# Правила разработки и чеклист перед сдачей (`basework-internal-ads`)

Этот документ фиксирует технические инварианты модуля. Перед отправкой изменений (патча / PR / архива) убедитесь, что все пункты ниже соблюдены.

---

## 1. Что строго нельзя ломать

### 1.1. Контракт встраивания BaseWork (`embed.v1` / `handoff.v1` / `permissions.v1` / `draft.v1`)
- Не менять `APP_ID = "internal-ads"`, `contract = 1` и структуру `deploy/basework-manifest.json` (`actions`, `delegable_actions`, `routes`, `roles`, `capabilities`, `embed_path`) без явного согласования с сопровождающим портала BaseWork.
- Сохранять маршруты `/embed/`, `/embed/{subpath}`, `/basework/attempt`, `/basework/exchange`, `/basework/check` и редирект прямых заходов (`/`, `/overview`, `/history`, `/guide`) в `shell_origin` при активном `BASEWORK_CONFIG_PATH`.
- Сохранять заголовок `Content-Security-Policy: frame-ancestors 'self' {shell_origin}` и строгую валидацию `ev.origin` / `ev.source` / `channel` в `public/embed-bridge.js`.
- Сохранять `<script id="bwConfig" type="application/json">__CONFIG__</script>` в `public/index.html` и объект `window.BwCompareApp` (`openTab`, `reloadData`, `flushDraft`) в `public/app.js`.
- Каждый новый `/api/*` эндпоинт обязан проходить через `_guard(request, "<action>")` с существующим `action` из манифеста (`open`, `reports.read`, `reports.upload`, `reports.delete`).

### 1.2. База данных и обратная совместимость (`app/schema.sql`)
- Схема в `app/schema.sql` запускается на каждом старте сервиса — все DDL-операции должны быть **строго идемпотентными** (`create table if not exists`, `create index if not exists`, `alter table ... add column if not exists`).
- Запрещены разрушающие изменения существующих таблиц/колонок (`drop column`, смена типа без безопасного приведения, `not null` без `default` или backfill-блока).
- Изменения в JSONB-полях (`payload`, `review_context`, `ads_stats`) должны быть обратно совместимы со старыми записями, уже лежащими в PostgreSQL (всегда обрабатывать отсутствующие ключи).

### 1.3. Расширение Chrome и `X-Ingest-Token`
- Не нарушать работу `X-Ingest-Token` (и `allow_ingest=True`) на `/health`, `GET/POST /api/presets`, `POST /api/reports/upload` — расширение работает без сессии BaseWork.
- Никогда не вшивать `INGEST_API_TOKEN` или любые другие секреты в `downloads/basework-wb-compare-extension.zip` и в ответ `/downloads/basework-wb-compare-extension.zip`.
- Не менять `DEFAULT_EXTENSION_URL = "http://127.0.0.1:8000"` в исходниках `extension/` (`background.js`, `popup.js`, `popup.html`) — на эту константу завязана динамическая подстановка URL в `app/extension_bundle.py`.
- После любых правок в `extension/` обязательно пересобирать архив:
  ```bash
  python -m app.extension_bundle
  ```

### 1.4. Интеграция с внешним WB API и DI для тестов
- Сохранять работоспособность приложения при пустых `WB_API_BASE_URL` / `WB_API_TOKEN` и пустом `BASEWORK_CONFIG_PATH`.
- Сохранять сигнатуру `create_app(settings=..., card_fetcher=..., funnel_fetcher=..., ads_fetcher=..., center_caller=...)` — на ней построены офлайн-тесты и фабрика Uvicorn `app.main:create_app --factory`.
- Не менять метку источника `"wbToPostgre"` и контракты `/report_by_funnel` / `/report_by_advert_budget` без согласования.

### 1.5. Безопасность и отсутствие хардкода
- Никаких секретов, токенов, паролей, IP-адресов, продовых доменов, реальных брендов, юрлиц (ИП/ООО), реальных артикулов клиентов и личных данных в коде, тестах, фикстурах и документации.
- Все параметры окружения задаются через `Settings` в `app/config.py` и документируются в `.env.example`.
- Не добавлять внешние JS-сборщики, фреймворки или тяжёлые зависимости в `requirements.txt` без предварительного согласования (фронт остаётся на чистом HTML/CSS/JS).

---

## 2. Стандарты кода и архитектуры

- **Язык:** интерфейс, сообщения об ошибках API, комментарии в коде (только к неочевидной логике) и документация — на русском языке.
- **Минимальный дифф:** править только то, что относится к задаче; не переформатировать нетронутые файлы целиком.
- **SQL-запросы:** только параметризованные запросы `psycopg` (`%s`), без строковой интерполяции пользовательских значений; транзакции держать короткими (не делать сетевые запросы к WB CDN внутри открытой транзакции БД).
- **Обработка ошибок:** валидационные ошибки возвращать как `ValueError` (глобальный обработчик отдаёт `422`) или `HTTPException` с понятным `detail`.
- **Фронтенд:** любые пользовательские строки и данные из файлов/WB при вставке в HTML обязательно экранировать (`esc(...)` или `textContent`).

---

## 3. Чеклист перед сдачей изменений

1. **Автотесты зелёные:**
   ```bash
   pytest -v tests/test_app.py
   ```
   При добавлении новой логики/эндпоинта/фикса бага — добавить соответствующий тест в `tests/test_app.py` (на синтетических данных, без обращений в интернет).
2. **Архив расширения актуален (если менялся `extension/`):**
   ```bash
   python -m app.extension_bundle
   ```
3. **Чистый запуск в Docker Compose проверен:**
   ```bash
   docker compose up -d --build --wait
   ```
   - `GET http://127.0.0.1:8000/health` возвращает `{"status":"ok","db":"ok",...}`.
   - Главная страница `http://127.0.0.1:8000/` и `/guide` открываются без ошибок в консоли браузера.
4. **Проверка диффа и чистоты пакета:**
   - В передаваемых изменениях нет `.env`, `.venv/`, `__pycache__/`, `.pytest_cache/`, рабочих `.xlsx` файлов, IP-адресов и секретов.
   - Обновлены `docs/DEVELOPER_HANDOFF.md` / `docs/USER_GUIDE.md` / `.env.example`, если добавились новые переменные окружения, маршруты или пользовательские функции.
