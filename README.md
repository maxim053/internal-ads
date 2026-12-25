# BaseWork — Сравнение карточек WB (`internal-ads`)

Внутренний модуль BaseWork для анализа выгрузок «Сравнение карточек» Wildberries (`.xlsx` / `.csv` / `.zip`), регламентного разбора карточек, учёта статистики РК, хранения истории отчётов и ежедневного мониторинга в PostgreSQL.

## Документация

- **Для разработчика (архитектура, БД, контракты BaseWork и WB API, расширение):** [docs/DEVELOPER_HANDOFF.md](docs/DEVELOPER_HANDOFF.md)
- **Правила разработки и чеклист (что нельзя ломать):** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Руководство пользователя и настройка расширения Chrome:** [docs/USER_GUIDE.md](docs/USER_GUIDE.md) (также встроено в интерфейс во вкладке **«Инструкция»** и по маршруту `/guide`)

---

## Локальный запуск

### Через Docker Compose (рекомендуется)

```bash
cp .env.example .env
docker compose up -d --build --wait
```

Поднимает PostgreSQL 15 (`127.0.0.1:5435`) и веб-сервис (`http://127.0.0.1:8000/`, `/health`).
Для проверки интерфейса можно загрузить обезличенный пример `tests/fixtures/sample_compare.csv` через кнопку **«Загрузить CSV/XLSX/ZIP»** (при запуске из `.venv` с `SEED_SAMPLE_ON_EMPTY=1` он подгружается в пустую БД автоматически).

### Из `.venv` для разработки

1. Поднять PostgreSQL 15:
   ```bash
   docker compose up -d postgres --wait
   ```
2. Подготовить виртуальное окружение и зависимости (Python 3.12+):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip.exe install -r requirements.txt
   ```
3. Скопировать `.env.example` в `.env` при необходимости и запустить сервер:
   ```powershell
   .\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --reload
   ```

---

## Основные переменные окружения

Полное описание см. в [docs/DEVELOPER_HANDOFF.md](docs/DEVELOPER_HANDOFF.md#3-локальный-запуск-и-тестирование) и [.env.example](.env.example).

- `DATABASE_URL` — строка подключения к PostgreSQL (по умолчанию `postgresql://basework:basework@127.0.0.1:5435/wb_compare`).
- `BASEWORK_CONFIG_PATH` — путь к JSON-конфигу центрального контура BaseWork (`embed.v1` / `handoff.v1`); если не задан, сервис работает в автономном локальном режиме без проверки сессии.
- `BASEWORK_ISSUER`, `BASEWORK_ORIGIN` — origin центрального контура BaseWork для CORS и CSP `frame-ancestors`.
- `INGEST_API_TOKEN` — токен заголовка `X-Ingest-Token` для автозагрузки отчётов из расширения Chrome (пусто = без токена).
- `WB_API_BASE_URL`, `WB_API_TOKEN` — опциональный внешний сервис статистики WB (`/report_by_funnel`, `/report_by_advert_budget`).
- `OUR_BRANDS`, `OUR_SELLERS` — стартовые списки наших брендов и юрлиц (через запятую) для автоопределения наших карточек.
- `DAILY_SYNC_INTERVAL_MINUTES` — интервал фонового ежедневного автоснимка в минутах (`0` отключает фоновый цикл).
- `SEED_SAMPLE_ON_EMPTY` — `1` для автозагрузки `tests/fixtures/sample_compare.csv` в пустую локальную БД.

---

## Расширение Chrome (`extension/`)

- Статический архив: [downloads/basework-wb-compare-extension.zip](downloads/basework-wb-compare-extension.zip)
- Динамическое скачивание с работающего сервера с автоподстановкой актуального URL: `GET /downloads/basework-wb-compare-extension.zip`
- Пересборка архива после правок в `extension/`:
  ```powershell
  .\.venv\Scripts\python.exe -m app.extension_bundle
  ```

---

## Тестирование

```powershell
.\.venv\Scripts\pytest.exe -v tests\test_app.py
```

Тесты используют отдельную тестовую базу `wb_compare_test` (параметры `TEST_ADMIN_DATABASE_URL`, `TEST_DATABASE_NAME`, `TEST_DATABASE_URL`) и не требуют доступа в интернет.
