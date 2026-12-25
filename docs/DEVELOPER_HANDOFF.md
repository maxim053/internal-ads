# Технический гайд разработчика (`basework-internal-ads`)

Документ описывает архитектуру, контракты интеграции, схему базы данных, устройство Chrome-расширения и сценарии локальной разработки модуля **BaseWork — Сравнение карточек WB (`internal-ads`)**.

> **Примечание о пакете передачи:** архив подготовлен для локальной разработки и не содержит `.git`, `.env`, продовых IP/доменов, секретов, реальных брендов/юрлиц и боевых выгрузок. Все демонстрационные данные в `tests/fixtures/sample_compare.csv`, `tests/test_app.py`, `.env.example` и `deploy/` обезличены.

---

## 1. Назначение и стек

Модуль принимает выгрузки Wildberries **«Сравнение карточек»** (`.xlsx`, `.csv`, `.zip`), обогащает карточки публичными данными с WB CDN (`wbbasket.ru`), хранит историю и контекст разборов в PostgreSQL, строит автоматический регламентный разбор карточек (`Точка А` / `А → Б`), агрегирует статистику РК, снимает ежедневные автоснимки и встраивается в портал **BaseWork** через iframe-контракт `embed.v1`.

| Слой | Технологии | Примечание |
|---|---|---|
| Backend | Python 3.12, FastAPI, Uvicorn, Pydantic | Factory-паттерн `app.main:create_app` |
| База данных | PostgreSQL 15, `psycopg[binary,pool]` 3.x | Без ORM и Alembic: чистый SQL + идемпотентный `app/schema.sql` |
| Парсинг и HTTP | `openpyxl`, `csv`, `zipfile`, `httpx`, `urllib` | Лимит загрузки 25 МБ, защита от zip-бомб (50 МБ распакованных) |
| Frontend | Vanilla HTML/CSS/JS (`public/`) | Без Node.js, бандлеров и фреймворков; шаблон `__CONFIG__` в `index.html` |
| Расширение | Chrome Extension Manifest V3 (`extension/`) | Перехват выгрузок в `seller.wildberries.ru`, пересборка в `downloads/*.zip` |
| Тесты | `pytest`, `fastapi.testclient` | Интеграционные тесты на отдельной тестовой БД `wb_compare_test` |

---

## 2. Карта файлов репозитория

```text
.
├── app/
│   ├── main.py              # FastAPI-приложение, create_app(), lifespan, все HTTP-маршруты, CORS/CSP
│   ├── config.py            # Settings и load_settings() из переменных окружения
│   ├── db.py                # ConnectionPool (psycopg_pool) и init_schema()
│   ├── schema.sql           # Идемпотентная DDL-схема PostgreSQL (9 таблиц + индексы + alter-дополнения)
│   ├── parser.py            # Парсер выгрузок WB «Сравнение карточек» (.csv, .xlsx, .zip) -> payload
│   ├── wb_cards.py          # Загрузка метаданных карточек и юрлица с wbbasket.ru + кэш wb_card_cache
│   ├── repository.py        # CRUD отчётов, профили разбора SKU, наборы, реестр наших брендов/ИП, история
│   ├── analysis.py          # Движок регламентного разбора карточки (build_card_review, статистика Уилсона/z-тест, SEO-сверка)
│   ├── ads_stats.py         # Парсер выгрузок РК (.csv/.xlsx/.zip) и клиент API /report_by_advert_budget
│   ├── daily_sync.py        # Ежедневные автоснимки (wbbasket.ru + внешний API /report_by_funnel)
│   ├── basework_auth.py     # Серверный мост BaseWork (handoff.v1 / permissions.v1) и проверка X-Ingest-Token
│   └── extension_bundle.py  # Сборка basework-wb-compare-extension.zip с динамической подстановкой serverUrl
├── public/
│   ├── index.html           # SPA-оболочка (7 рабочих вкладок + «Инструкция»), конфиг <script id="bwConfig">__CONFIG__</script>
│   ├── embed-bridge.js      # Клиентский мост BaseWork (embed.v1 / draft.v1 / Presence v1)
│   ├── app.js               # Основная клиентская логика, рендер таблиц/графиков/разбора/модалок
│   └── styles.css           # Светлая и тёмная темы ([data-theme="dark"]), адаптив, стили для embedded-режима
├── extension/
│   ├── manifest.json        # Manifest V3, host_permissions и content_scripts
│   ├── page-hook.js         # Инжект в MAIN world страницы ЛК WB: перехват Blob/fetch/XHR/anchor download
│   ├── content.js           # Плавающий виджет на seller.wildberries.ru, чтение ИП/ООО из шапки ЛК
│   ├── content.css          # Стили виджета
│   ├── background.js        # Service Worker: /health, /api/presets, /api/reports/upload с X-Ingest-Token
│   └── popup.{html,js,css}  # Popup-окно настроек URL/токена, список наборов и ручная отправка файла
├── deploy/
│   ├── basework-manifest.json          # Манифест регистрации приложения в портале BaseWork
│   └── internal-ads-web.service.example # Обезличенный шаблон systemd-юнита
├── docs/
│   ├── DEVELOPER_HANDOFF.md # Этот документ
│   └── USER_GUIDE.md        # Руководство пользователя (дублируется в UI во вкладке «Инструкция»)
├── downloads/
│   └── basework-wb-compare-extension.zip # Статический архив расширения (должен быть синхронен с extension/)
├── tests/
│   ├── fixtures/sample_compare.csv # Обезличенный пример выгрузки WB (5 артикулов, 51 запрос, 24 склада)
│   └── test_app.py                 # Полный набор модульных и интеграционных тестов
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── .env.example
├── CONTRIBUTING.md
└── README.md
```

---

## 3. Локальный запуск и тестирование

### Вариант А: Docker Compose (весь стек)

```bash
cp .env.example .env
docker compose up -d --build --wait
```

Сервис доступен на `http://127.0.0.1:8000` (PostgreSQL 15 на `127.0.0.1:5435`).
В Docker-образ каталог `tests/` не копируется, поэтому база стартует пустой — загрузите обезличенный пример `tests/fixtures/sample_compare.csv` через UI (при локальном запуске из `.venv` с `SEED_SAMPLE_ON_EMPTY=1` он засевается автоматически; демо-бренд `DEMO_BRAND`, артикул `900100028` определяется как «наш»).

> **Важно:** для синтетических артикулов из `sample_compare.csv` запросы к реальному `wbbasket.ru` не найдут карточек — это штатное поведение при автосиде (приложение открывается без ошибок, но фото/описания будут пустыми, пока не загружена реальная выгрузка WB).

### Вариант Б: Python `.venv` + PostgreSQL в Docker

```bash
docker compose up -d postgres --wait
python -m venv .venv
# Windows:
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --reload
# Linux / macOS:
# .venv/bin/pip install -r requirements.txt
# .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Запуск автотестов

Тесты создают и очищают отдельную базу `wb_compare_test` (не трогая основную `wb_compare`).

```bash
# Windows:
.\.venv\Scripts\pytest.exe -v tests\test_app.py
# Linux / macOS:
# .venv/bin/pytest -v tests/test_app.py
```

Если PostgreSQL поднят на нестандартном порту/хосте, передайте переменные:
- `TEST_ADMIN_DATABASE_URL` (по умолчанию `postgresql://basework:basework@127.0.0.1:5435/wb_compare`)
- `TEST_DATABASE_NAME` (по умолчанию `wb_compare_test`)
- `TEST_DATABASE_URL` (по умолчанию `postgresql://basework:basework@127.0.0.1:5435/wb_compare_test`)

Все сетевые вызовы (WB CDN, внешний WB API, центр BaseWork) в тестах заменены через DI-параметры `create_app(...)`, поэтому тесты работают полностью офлайн.

### Переменные окружения (`.env.example`)

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `DATABASE_URL` | `postgresql://basework:basework@127.0.0.1:5435/wb_compare` | DSN PostgreSQL |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` / `POSTGRES_PORT` | `basework` / `basework` / `wb_compare` / `5435` | Параметры контейнера PostgreSQL в `docker-compose.yml` |
| `APP_PORT` | `8000` | Внешний порт `web` в `docker-compose.yml` |
| `APP_VERSION` | `0.2.0` | Версия в `/health`, OpenAPI и `embed-bridge.js` |
| `BASEWORK_CONFIG_PATH` | *(пусто)* | Путь к JSON-конфигу центрального моста BaseWork. Если пусто — автономный локальный режим без авторизации |
| `BASEWORK_ISSUER` / `BASEWORK_ORIGIN` | *(пусто)* | Origin портала BaseWork для CORS и CSP `frame-ancestors` (при работе без `BASEWORK_CONFIG_PATH`) |
| `INGEST_API_TOKEN` | *(пусто)* | Общий секрет заголовка `X-Ingest-Token` для расширения Chrome. Пустое значение отключает проверку токена |
| `WB_API_BASE_URL` / `WB_API_TOKEN` | *(пусто)* | Адрес и Bearer-токен внешнего API статистики WB (опционально) |
| `DAILY_SYNC_INTERVAL_MINUTES` | `0` | Период фонового автоснимка в минутах (`0` = отключён) |
| `SEED_SAMPLE_ON_EMPTY` | `0` (`1` в `.env.example`) | Автозагрузка `sample_compare.csv` при пустой таблице `compare_reports` |
| `OUR_BRANDS` | `DEMO_BRAND` | Стартовые «наши» бренды через запятую (засеваются один раз, не перетирают удалённые пользователем) |
| `OUR_SELLERS` | *(пусто)* | Стартовые фамилии ИП / названия юрлиц через запятую для автоопределения наших карточек |
| `PG_POOL_MIN_SIZE` / `PG_POOL_MAX_SIZE` | `1` / `10` | Размеры пула `psycopg_pool` |

---

## 4. Архитектура данных и PostgreSQL (`app/schema.sql`)

Схема применяется автоматически и идемпотентно при каждом запуске приложения в `lifespan` (`app/db.py:init_schema`).

### Таблицы

1. **`compare_reports`** — головная запись каждого загруженного отчёта:
   - `content_hash` (`UNIQUE`, SHA-256 от содержимого файла) — обеспечивает идемпотентную загрузку без дублей (`ON CONFLICT` обновляет запись и возвращает `already_existed: true`).
   - `our_article_id` — закреплённый «наш» артикул WB в этом отчёте.
   - `payload` (`JSONB`) — нормализованная структура парсера:
     ```json
     {
       "meta": { "period": "...", "prev_period": "...", "period_start": "YYYY-MM-DD", "period_end": "YYYY-MM-DD", "prev_period_start": "...", "prev_period_end": "..." },
       "articles": [{ "id": "900100028", "name": "...", "category": "...", "subject": "...", "created": "...", "brand": "...", "promo": "..." }],
       "metrics": [{ "name": "Показы", "cur": {"900100028": 42354}, "prev": {...}, "cur_raw": {...}, "prev_raw": {...} }],
       "queries": [{ "query": "...", "article": "...", "brand": "...", "freq": 13356, "pos": 46, "clicks": 58, "carts": 2, "orders": 0, ... }],
       "warehouses": [{ "article": "...", "region": "...", "warehouse": "...", "stock": 3, "to_client": 6, "from_client": 8, "avg_orders": 0.6, "days_left": 5.0 }],
       "cards": { "900100028": { "basket": "35", "vol": 9001, "part": 900100, "photo_count": 6, "has_video": false, "desc_len": 1200, "title_text": "...", "description_text": "...", "options": [...], "cover_signature": "...", "brand_name": "...", "supplier_id": 1000001, "supplier_name": "..." } }
     }
     ```
   - `review_context` (`JSONB`) — сохранённый паспорт контекста и правок конкретного отчёта (`owner`, `role_profile`, `analysis_mode`, `benchmark_mode`, `baseline_report_id`, `change_date`, `target_drr_pct`, `wallet_price`, `changes_note`, `photo_confirmed_ok`, `excluded_queries` и др.).
   - `ads_stats` (`JSONB`) — агрегированная статистика РК по отчёту (`source`, `source_label`, `period_mismatch`, `data_period`, `cur`, `prev`, `campaigns`, `by_query`).
2. **`compare_report_articles`** — нормализованные строки метрик каждого артикула в отчёте (`ON DELETE CASCADE` на `compare_reports`). Используется для быстрой выдачи списков (`/api/reports`, `/api/products`) и графиков истории (`/api/history`) без чтения тяжёлого `payload` JSONB.
3. **`article_review_profiles`** — долгосрочный профиль SKU (`nm_id` PK): `owner`, `role_profile`, `photo_confirmed_ok`, `target_drr_pct`, `excluded_queries`. Автоматически подставляется в пустые поля `review_context` новых отчётов (`merge_context_with_profile`).
4. **`wb_card_cache`** — 72-часовой кэш публичных карточек с `wbbasket.ru` (включая `cover_signature`, `title_text`, `description_text`, `options_json`, `supplier_id`, `supplier_name`).
5. **`our_brands`** — реестр наших брендов и правил ИП/ООО (`brand_key` PK, `brand_name`, `supplier_id`, `active`). Удаление мягкое (`active = false`), чтобы стартовый `seed_default_our_rules` при рестарте не воскрешал удалённое пользователем правило.
6. **`compare_presets`** — сохранённые наборы артикулов (`our_article_id`, `competitor_ids bigint[]`, `auto_track_daily`). Используются в UI, расширении Chrome и ежедневных автоснимках.
7. **`daily_article_snapshots`** — ежедневная история по `(nm_id, metric_date)`: фото/видео/длина описания/число характеристик + флаги изменений (`cover_changed`, `desc_delta`, `specs_delta`) с `wbbasket.ru` и опциональная дневная воронка из внешнего WB API.
8. **`bw_attempts`** — одноразовые PKCE-подобные попытки рукопожатия BaseWork (TTL 30 сек, лимит 512 активных записей).
9. **`bw_sessions`** — короткоживущие сессии BaseWork (хранится только SHA-256 `token_hash`, `subject`, `identity_json`, `expires_at`).

---

## 5. Сквозной поток обработки и бизнес-логика

1. **Загрузка выгрузки (`POST /api/reports/upload`):**
   - `app/parser.py:parse_wb_compare_bytes` распаковывает `.zip` (если WB отдал архив), определяет `.xlsx` / `.csv`, парсит 4 секции (метаданные, показатели, поисковые запросы, склады) и вычисляет `content_hash`.
   - `app/wb_cards.py:load_or_fetch_cards` читает свежий кэш `wb_card_cache` (≤ 72 ч и непустое описание), недостающие артикулы добирает параллельно с `https://basket-XX.wbbasket.ru/.../card.json`, снимает HEAD-сигнатуру 1-го фото (`cover_signature`) и подтягивает имя продавца (`static-basket-01.wbbasket.ru/vol0/data/supplier-by-id/{id}.json`).
   - `app/wb_cards.py:inject_card_metrics` добавляет 4 контентные строки (*Фотографий*, *Видео*, *Длина описания, симв.*, *Заполнено характеристик*) в начало `payload["metrics"]`.
   - `app/repository.py:resolve_known_our_article` определяет «наш» артикул по приоритету: явный `our_article_id` → `seller_hint` (из шапки ЛК WB в расширении; при совпадении бренд автоматически добавляется в `our_brands`) → активный реестр `our_brands` (по бренду, `supplier_id` или подстроке `supplier_name`) → сохранённые наборы/прошлые отчёты → 1-й артикул в файле.
   - `app/repository.py:save_report` сохраняет отчёт и нормализованные строки `compare_report_articles`.
2. **Регламентный разбор (`GET /api/reports/{id}/analysis` → `app/analysis.py:build_card_review`):**
   - Поддерживает режимы `auto` / `point_a` / `a_to_b`, эталон `peer_avg` или конкретный `nm_id`, ролевые профили `content_ads` (только контент/SEO/РК) и `full_owner` (+ цена и склады).
   - Использует статистические оценки: доверительный интервал Уилсона (`wilson_interval`), двухвыборочный z-критерий (`proportion_z_stat`) и классификацию уровня уверенности (`assess_rate_level`).
   - Учитывает события изменения контента из `daily_article_snapshots` за период отчёта, статистику РК (`ads_stats`), некогортные аномалии (например, `orders > carts`), неполный последний день и разницу длин периодов.
   - Выполняет SEO-сверку поисковых запросов по заголовку/описанию, автоотсев нерелевантных запросов (по полу/крою/предмету/материалу/чужим брендам и артикулам) и ручные исключения из `article_review_profiles`.
3. **Статистика РК (`app/ads_stats.py`):**
   - `parse_ads_stats_bytes` разбирает CSV/XLSX/ZIP из рекламного кабинета WB (поддерживает русские и английские заголовки, фильтрацию по `our_article_id`, разбиение на текущий/предыдущий периоды, сводку по кампаниям и фразам).
   - `fetch_wb_ads_range` подтягивает дневную статистику РК из внешнего API (если настроены `WB_API_BASE_URL` и `WB_API_TOKEN`).

---

## 6. Карта HTTP API (`app/main.py`)

| Метод и путь | Action (RBAC) | `X-Ingest-Token` | Назначение |
|---|---|---|---|
| `GET /health` | `open` *(если передан `X-Ingest-Token`)* | Да | Healthcheck сервиса и БД (`{"status":"ok","db":"ok","version":"..."}`) |
| `GET /`, `/overview`, `/history`, `/guide` | — | — | Рендер SPA (в режиме BaseWork редиректит `302` в `{shell_origin}/apps/internal-ads/...`) |
| `GET /embed/`, `/embed/{subpath}` | — | — | Рендер SPA для iframe с заголовком `Content-Security-Policy: frame-ancestors 'self' {shell_origin}` |
| `GET /assets/{styles.css,app.js,embed-bridge.js}` | — | — | Статика фронта |
| `GET /downloads/basework-wb-compare-extension.zip` | — | — | Динамическая сборка ZIP расширения с автоподстановкой публичного URL сервера |
| `POST /basework/attempt` | — | Нет | Создание попытки рукопожатия BaseWork (`attempt`, `challenge`) |
| `POST /basework/exchange` | — | Нет | Обмен `code` + `attempt` на Bearer-токен сессии через центр BaseWork |
| `GET /basework/check` | `open` | Нет | Проверка активной сессии BaseWork |
| `GET /api/reports` | `reports.read` | Нет | Список отчётов (`limit`, `offset`, `q`, `nm_id`) |
| `POST /api/reports/upload` | `reports.upload` | Да | Загрузка CSV/XLSX/ZIP (`file`, `title`, `our_article_id`, `seller_hint`) |
| `GET /api/reports/{id}` | `reports.read` | Нет | Полный отчёт (с `payload`, `review_context`, `ads_stats`) |
| `PATCH /api/reports/{id}` | `reports.upload` | Нет | Обновление `title`, `our_article_id`, `review_context`, `profile_nm_id` |
| `DELETE /api/reports/{id}` | `reports.delete` | Нет | Удаление отчёта |
| `GET /api/reports/{id}/analysis` | `reports.read` | Нет | Построение регламентного разбора карточки |
| `POST /api/reports/{id}/ads/upload` | `reports.upload` | Нет | Загрузка файла статистики РК (CSV/XLSX/ZIP) |
| `POST /api/reports/{id}/ads/sync` | `reports.upload` | Нет | Синхронизация статистики РК из внешнего WB API |
| `DELETE /api/reports/{id}/ads` | `reports.upload` | Нет | Очистка прикреплённой статистики РК |
| `POST /api/reports/{id}/refresh-cards` | `reports.upload` | Нет | Принудительное обновление карточек с `wbbasket.ru` + пересчёт брендов |
| `GET /api/products` | `reports.read` | Нет | Сводка по «нашим» товарам (число отчётов, дельта заказов) |
| `GET /api/brands` | `reports.read` | Нет | Список активных правил наших брендов/ИП |
| `POST /api/brands` | `reports.upload` | Нет | Добавление бренда/ИП + пересчёт существующих отчётов |
| `DELETE /api/brands/{brand_key}` | `reports.upload` | Нет | Мягкое отключение правила бренда/ИП |
| `GET /api/history` | `reports.read` | Нет | Динамика по сохранённым отчётам (`articles=id1,id2`) |
| `GET /api/presets` | `reports.read` | Да | Список сохранённых наборов артикулов |
| `POST /api/presets` | `reports.upload` | Да | Создание/обновление набора |
| `DELETE /api/presets/{id}` | `reports.delete` | Нет | Удаление набора |
| `GET /api/daily` | `reports.read` | Нет | Ежедневные автоснимки (`articles`, `days=1..365`) |
| `POST /api/daily/sync` | `reports.upload` | Нет | Ручной запуск ежедневного автоснимка (`target_date`, `article_ids`) |

---

## 7. Контракт интеграции с платформой BaseWork

Сервис поддерживает 2 режима работы:
- **Автономный локальный режим (`BASEWORK_CONFIG_PATH` не задан):** авторизация не требуется (`check_access` возвращает `"local"`), маршруты `/`, `/overview`, `/history`, `/guide` отдают SPA напрямую.
- **Встроенный режим BaseWork (`BASEWORK_CONFIG_PATH` указывает на JSON-файл доверия):** все `/api/*` требуют валидный `Authorization: Bearer <token>` (или `X-Ingest-Token` там, где разрешён `allow_ingest=True`), прямые HTML-страницы редиректят в оболочку портала, а iframe загружается по `/embed/`.

### 7.1. Формат файла `BASEWORK_CONFIG_PATH` (`app/basework_auth.py`)

```json
{
  "shell_origin": "https://portal.example.com",
  "app_origin": "https://internal-ads.example.com",
  "center_origin": "https://center.example.com",
  "issuer": "https://portal.example.com",
  "credential_id": "00000000-0000-4000-8000-000000000000",
  "credential_secret": "<43-char base64url secret>"
}
```
Опционально: `"ca_bundle": "/path/to/ca.pem"`. Для локального тестирования разрешены `http://127.0.0.1[:port]` и `http://localhost[:port]`; `shell_origin` и `app_origin` обязаны различаться.

### 7.2. Протокол iframe `embed.v1` / `draft.v1` / Presence (`public/embed-bridge.js`)

Обмен идёт через `window.postMessage` со строгой проверкой `ev.source === window.parent`, `ev.origin === expectedParentOrigin()`, `m.v === 1` и совпадения `m.channel`.

1. **Входящие сообщения от оболочки BaseWork:**
   - `init` `{ v: 1, type: "init", channel, path, theme }` → инициализация канала, применение темы (`light`/`dark`), переключение вкладки (`/history` → вкладка `daily`), запуск рукопожатия (`POST /basework/attempt`) или немедленная отправка `loaded` в автономном режиме.
   - `authorize` `{ v: 1, type: "authorize", channel, attempt, code }` → обмен на токен (`POST /basework/exchange`), первичная загрузка данных (`window.BwCompareApp.reloadData()`), отправка `loaded`.
   - `theme` `{ v: 1, type: "theme", channel, theme }` → переключение `data-theme="dark"`.
   - `flush` `{ v: 1, type: "flush", channel, request }` → сохранение несохранённого черновика формы контекста через `window.BwCompareApp.flushDraft()`, ответ `flushed` `{ request, ok }`.
   - `suspend` `{ v: 1, type: "suspend", channel }` → немедленный сброс `bearerToken` и остановка моста.
2. **Исходящие сообщения в оболочку BaseWork:**
   - `ready` `{ attempt, challenge, contract: 1 }`
   - `loaded` `{ version }`
   - `height` `{ height }` (через `ResizeObserver` по `#appRoot`, диапазон `200..6000` px)
   - `activity` `{ path }` (throttled раз в 25 сек при trusted-событиях и смене вкладки)
   - `dirty` `{ dirty: boolean }` (при наличии несохранённых правок в паспорте разбора)
   - `flushed` `{ request, ok }`
   - `error` `{ error: "center_unavailable" | "access_denied" }`
3. **Тихое продление сессии:** `embed-bridge.js` автоматически перезапускает `startHandshake({ background: true })` за 25 сек до истечения `expiresAtMs`, а `apiJson` в `app.js` при получении `401` вызывает `window.BwEmbedBridge.refreshAuth()` и повторяет запрос.

### 7.3. Серверный обмен с центром (`app/basework_auth.py`)

Бэкенд вызывает два внутренних эндпоинта центра:
- `POST {center_origin}/api/v1/central/internal/redeem` — обмен `attempt + code + verifier + channel + origin` на `{ v: 1, aud: "internal-ads", iss, sub, sid, browser_scope, credential_id, assignment_revision, session_generation, expires_at, name }`.
- `POST {center_origin}/api/v1/central/internal/authorize` — проверка права `action` (`open`, `reports.read`, `reports.upload`, `reports.delete`) с контролем `allowed: true`, `subject_uuid`, `assignment_revision`, `session_generation`, `application`, `action`, `resource`.

Заголовки к центру: `X-Application: internal-ads`, `X-Credential: <credential_id>`, `Authorization: Bearer <credential_secret>`.

### 7.4. Манифест приложения (`deploy/basework-manifest.json`)

Описывает `id: "internal-ads"`, `embed_path: "/embed/"`, `contract_major: 1`, `capabilities` (`registry.v1`, `handoff.v1`, `permissions.v1`, `identity.v1`, `embed.v1`, `draft.v1`), маршруты (`/overview`, `/history`), действия (`actions`, `delegable_actions`) и роли (`reader`, `editor`, `application_admin`). Пример валидации и полного auth-потока см. в `tests/test_app.py::test_basework_bridge_auth_flow`.

---

## 8. Контракт внешнего API статистики WB (`WB_API_BASE_URL` / `WB_API_TOKEN`)

Интеграция полностью опциональна: без этих переменных работают все функции на основе загруженных вручную или через расширение файлов. В коде и базе этот источник маркируется меткой `wbToPostgre`.

Оба эндпоинта вызываются методом `GET` с заголовком `Authorization: Bearer <WB_API_TOKEN>` и query-параметром `date_param=YYYY-MM-DD`. Ответ может быть JSON-массивом либо объектом с массивом в одном из ключей `data` / `rows` / `items`.

### 8.1. Ежедневная воронка — `GET /report_by_funnel` (`app/daily_sync.py:fetch_wb_funnel_day`)

Ожидаемые поля элемента массива:
```json
{
  "nmid": 900100028,
  "brandname": "DEMO_BRAND",
  "avg_price_rub": 3950.0,
  "open_card_count": 280,
  "add_to_cart_count": 24,
  "add_to_cart_conversion": 8.57,
  "orders_count": 6,
  "cart_to_order_conversion": 25.0,
  "buyouts_count": 4,
  "buyouts_percent": 66.7,
  "cancel_count": 1,
  "stocks_wb": 42,
  "stocks_mp": 120
}
```
*(Допускаются альтернативные ключи `nmId` и `brandName`.)*

### 8.2. Дневная статистика РК — `GET /report_by_advert_budget` (`app/ads_stats.py:fetch_wb_ads_range`)

Запрашивается по дням (до 31 дня на период, до 4 параллельных потоков). Ожидаемые поля элемента массива (поддерживаются русские и английские алиасы):
```json
{
  "nmid": 900100028,
  "advertid": 123456,
  "advert_name": "Поиск / Каталог",
  "bid_type": "unified",
  "views": 4000,
  "clicks": 200,
  "sum": 1200.5,
  "atbs": 20,
  "orders": 4,
  "sum_price": 16000.0
}
```
Русские алиасы, которые также понимает парсер: `Показы`, `Клики`, `Затраты`, `Корзина`, `Заказы`, `Заказов на сумму`.

### 8.3. Локальное тестирование без доступа к внешнему WB API

- Для UI: используйте загрузку файлов CSV/XLSX/ZIP в «Разбор → Статистика РК» и загрузку отчётов «Сравнение карточек».
- Для автотестов и скриптов: передавайте моки в `create_app(settings, card_fetcher=..., funnel_fetcher=..., ads_fetcher=..., center_caller=...)` — образцы есть в `tests/test_app.py`.

---

## 9. Расширение Chrome (`extension/` + `app/extension_bundle.py`)

### Поток работы
1. `page-hook.js` (`run_at: "document_start"`, `world: "MAIN"`) на `https://seller.wildberries.ru/*` перехватывает скачивания `.xlsx`/`.csv`/`.zip` через `URL.createObjectURL`, `HTMLAnchorElement.prototype.click`, `fetch` и `XMLHttpRequest` (с дедупликацией по отпечатку за 8 сек и лимитом 25 МБ) и шлёт `window.postMessage({ source: "bw-wb-compare-hook", filename, mimeType, dataBase64 })`.
2. `content.js` рисует плавающий виджет, считывает юрлицо (`ИП …` / `ООО …`) из шапки ЛК WB (`detectCabinetSeller`) и передаёт файл + `sellerHint` в `background.js` через `chrome.runtime.sendMessage`.
3. `background.js` (Service Worker) обращается к `{serverUrl}/health`, `{serverUrl}/api/presets`, `{serverUrl}/api/reports/upload` с заголовком `X-Ingest-Token` (если токен задан в `popup`).
4. `app/extension_bundle.py`:
   - При запросе `GET /downloads/basework-wb-compare-extension.zip` собирает архив в памяти и подставляет актуальный `serverUrl` (из `app_origin` или `X-Forwarded-Proto`/`X-Forwarded-Host`) в `background.js`, `popup.js`, `popup.html` (и при HTTP-доступе по LAN дописывает `host_permissions` в `manifest.json`).
   - **`INGEST_API_TOKEN` никогда не вшивается в скачиваемый ZIP** — пользователь вводит токен в `popup` вручную.
   - После любых изменений в `extension/` необходимо пересобрать статический архив в репозитории:
     ```bash
     python -m app.extension_bundle
     ```
     Синхронность `downloads/basework-wb-compare-extension.zip` с исходниками `extension/` проверяется автотестом в `tests/test_app.py`.
