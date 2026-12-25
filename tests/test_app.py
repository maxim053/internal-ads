"""Интеграционные и модульные тесты парсера WB и FastAPI + PostgreSQL API."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import uuid

from fastapi.testclient import TestClient
from openpyxl import Workbook
import psycopg
import pytest

from app.analysis import build_card_review
from app.config import Settings
from app.main import create_app
from app.parser import parse_wb_compare_bytes

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CSV = ROOT / "tests" / "fixtures" / "sample_compare.csv"
ADMIN_DSN = os.getenv(
    "TEST_ADMIN_DATABASE_URL",
    "postgresql://basework:basework@127.0.0.1:5435/wb_compare",
)
TEST_DB_NAME = os.getenv("TEST_DATABASE_NAME", "wb_compare_test")
TEST_DSN = os.getenv(
    "TEST_DATABASE_URL",
    f"postgresql://basework:basework@127.0.0.1:5435/{TEST_DB_NAME}",
)


def _fake_card_fetcher(nm_id: str) -> dict:
    idx = int(nm_id) % 5 + 3
    sid_str = str(nm_id)
    is_demo_our = sid_str in {"900200009", "900100028"}
    is_demo_second = sid_str == "555666777"
    return {
        "basket": "35",
        "vol": int(nm_id) // 100000,
        "part": int(nm_id) // 1000,
        "photo_count": idx,
        "has_video": (int(nm_id) % 2 == 1),
        "desc_len": 900 + idx * 50,
        "title_text": "Брюки вельветовые широкие мужские" if str(nm_id) == "900200009" else f"Худи оверсайз с капюшоном {nm_id}",
        "description_text": "Удобные широкие вельветовые брюки на резинке для мужчин." if str(nm_id) == "900200009" else "Худи оверсайз зипка мужская из мягкого футера.",
        "cover_signature": f"etag-{nm_id}-v1",
        "brand_name": "DEMO_BRAND" if is_demo_our else ("DEMO_BRAND_2" if is_demo_second else f"Brand{idx}"),
        "supplier_id": 1000001 if is_demo_our else (777888 if is_demo_second else (10000 + int(nm_id) % 5000)),
        "supplier_name": "ИП Иванов И. И." if is_demo_our else ("ИП Петрова А. С." if is_demo_second else "ИП Конкурент Тестовый"),
        "options": [
            {"name": "Состав", "value": "хлопок 80%, полиэстер 20%"},
            {"name": "Сезон", "value": "круглогодичный"} if idx % 2 == 0 else {"name": "Покрой", "value": "оверсайз"},
        ],
    }


def _reset_test_db(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            """
            drop table if exists public.our_brands cascade;
            drop table if exists public.article_review_profiles cascade;
            drop table if exists public.compare_report_articles cascade;
            drop table if exists public.compare_reports cascade;
            drop table if exists public.wb_card_cache cascade;
            drop table if exists public.compare_presets cascade;
            drop table if exists public.daily_article_snapshots cascade;
            drop table if exists public.bw_attempts cascade;
            drop table if exists public.bw_sessions cascade;
            """
        )


def _make_sample_xlsx(
    period: str = "С 2026-11-16 по 2026-11-22",
    orders_1: int = 62,
    price_1: int = 4390,
    art_1: int = 900100009,
    art_2: int = 900100002,
    orders_2: int = 90,
    brand_1: str = "CompAlpha",
    brand_2: str = "CompBeta",
) -> bytes:
    wb = Workbook()
    ws_info = wb.active
    ws_info.title = "Общая информация"
    ws_info.append(["Сравнение карточек", ""])
    ws_info.append(["Выбранный период", period])
    ws_info.append(["Предыдущий период", "С 2026-11-09 по 2026-11-15"])
    ws_info.append(["Выбранная номенклатура 1", art_1])
    ws_info.append(["Выбранная номенклатура 2", art_2])

    ws_m = wb.create_sheet("Показатели")
    ws_m.append(["Отчёт «Сравнение карточек»: Показатели"])
    ws_m.append([
        "Показатели",
        f"Артикул WB {art_1}",
        f"Артикул WB {art_2}",
        f"Артикул WB {art_1} (предыдущий период)",
        f"Артикул WB {art_2} (предыдущий период)",
    ])
    ws_m.append(["Название", f"Товар {art_1}", f"Товар {art_2}", "-", "-"])
    ws_m.append(["Предмет", "Худи", "Худи", "-", "-"])
    ws_m.append(["Бренд", brand_1, brand_2, "-", "-"])
    ws_m.append(["Медианная цена покупателя, ₽", price_1, 3990, 4430, 3913])
    ws_m.append(["Средняя позиция", 41, 22, 55, 25])
    ws_m.append(["Показы", 160000, 145000, 141846, 142698])
    ws_m.append(["Переходы в карточку, шт", 6200, 7900, 5414, 8103])
    ws_m.append(["CTR", 3.9, 5.4, 4, 6])
    ws_m.append(["Заказы, шт", orders_1, orders_2, 45, 96])
    ws_m.append(["Количество отзывов", 129, 1105, 117, 1083])
    ws_m.append(["Среднее время доставки", "1д 12ч", "1д 18ч", "1д 15ч", "1д 18ч"])

    ws_q = wb.create_sheet("Поисковые запросы")
    ws_q.append(["Отчёт «Сравнение карточек»: Поисковые запросы"])
    ws_q.append([
        "Поисковый запрос", "Название", "Предмет", "Бренд", "Артикул WB",
        "Количество запросов", "Средняя позиция по запросу", "Переходы в карточку",
        "Конверсия в корзину из поиска, (%)", "Положили в корзину",
        "Конверсия в заказ из поиска, (%)", "Заказы", "Заказы (предыдущий период)",
    ])
    ws_q.append(["зипка", f"Товар {art_1}", "Худи", brand_1, art_1, 25000, 50, 120, 6, 7, 15, 3, 2])
    ws_q.append(["худи мужское", f"Товар {art_2}", "Худи", brand_2, art_2, 41000, 95, 40, 5, 2, 10, 2, 0])

    ws_w = wb.create_sheet("Склады и регионы")
    ws_w.append(["Отчёт «Сравнение карточек»: Склады и регионы"])
    ws_w.append([
        "Название", "Артикул WB", "Предмет", "Бренд", "Регион", "Склад",
        "Остатки, шт", "В пути к покупателю, шт", "В пути от покупателя, шт",
        "Среднее количество заказов в день, шт",
    ])
    ws_w.append([f"Товар {art_1}", art_1, "Худи", brand_1, "Россия", "Склад WB РФ", 21, 10, 2, 5.0])
    ws_w.append([f"Товар {art_2}", art_2, "Худи", brand_2, "Россия", "Склад WB РФ", 140, 25, 4, 10.0])

    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


@pytest.fixture(scope="module")
def pg_test_dsn() -> str:
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        exists = conn.execute(
            "select 1 from pg_database where datname = %s", (TEST_DB_NAME,)
        ).fetchone()
        if not exists:
            conn.execute(f'create database "{TEST_DB_NAME}"')
    yield TEST_DSN


@pytest.fixture()
def client(pg_test_dsn: str):
    # Чистим таблицы перед каждым тестом внутри изолированной тестовой БД.
    _reset_test_db(pg_test_dsn)

    settings = Settings(
        app_root=ROOT,
        database_url=pg_test_dsn,
        app_version="0.2.0-test",
        basework_issuer="https://basework.local",
        basework_origin="https://basework.local",
        seed_sample_on_empty=False,
        pool_min_size=1,
        pool_max_size=4,
    )
    app = create_app(settings, card_fetcher=_fake_card_fetcher)
    with TestClient(app) as tc:
        yield tc


def test_parser_csv_and_xlsx():
    payload_csv, fmt_csv, hash_csv = parse_wb_compare_bytes(SAMPLE_CSV.name, SAMPLE_CSV.read_bytes())
    assert fmt_csv == "csv"
    assert len(hash_csv) == 64
    assert len(payload_csv["articles"]) == 5
    assert payload_csv["meta"]["period_start"] == "2026-11-09"
    assert payload_csv["meta"]["period_end"] == "2026-11-15"
    assert len(payload_csv["queries"]) == 51
    assert len(payload_csv["warehouses"]) == 24

    xlsx_bytes = _make_sample_xlsx()
    payload_xlsx, fmt_xlsx, _ = parse_wb_compare_bytes("wb_next.xlsx", xlsx_bytes)
    assert fmt_xlsx == "xlsx"
    assert [a["id"] for a in payload_xlsx["articles"]] == ["900100009", "900100002"]
    assert payload_xlsx["meta"]["period_start"] == "2026-11-16"
    assert payload_xlsx["meta"]["period_end"] == "2026-11-22"
    pos_metric = next(m for m in payload_xlsx["metrics"] if m["name"] == "Средняя позиция")
    assert pos_metric["cur"]["900100009"] == 41
    assert len(payload_xlsx["warehouses"]) == 2
    assert payload_xlsx["warehouses"][0]["days_left"] == 4.2


def test_parser_rejects_invalid_file():
    with pytest.raises(ValueError):
        parse_wb_compare_bytes("bad.csv", b"col1,col2\n1,2\n")


def test_postgres_reports_crud_dedup_history_and_embed(client: TestClient):
    assert client.get("/health").json()["db"] == "ok"

    r_embed = client.get("/embed/")
    assert r_embed.status_code == 200
    assert "frame-ancestors 'self' https://basework.local" in r_embed.headers.get("content-security-policy", "")
    assert "/assets/app.js" in r_embed.text

    # 1. Загружаем CSV (неделя 1)
    up1 = client.post(
        "/api/reports/upload",
        files={"file": ("sample_compare.csv", SAMPLE_CSV.read_bytes(), "text/csv")},
    )
    assert up1.status_code == 200
    body1 = up1.json()
    rep1_id = body1["report"]["id"]
    assert body1["report"]["already_existed"] is False
    assert len(body1["payload"]["cards"]) == 5

    # Повторная загрузка идентичного файла не создаёт дубликат.
    up_dup = client.post(
        "/api/reports/upload",
        files={"file": ("sample_compare_copy.csv", SAMPLE_CSV.read_bytes(), "text/csv")},
    )
    assert up_dup.status_code == 200
    assert up_dup.json()["report"]["id"] == rep1_id
    assert up_dup.json()["report"]["already_existed"] is True

    # 2. Загружаем XLSX (неделя 2)
    xlsx_bytes = _make_sample_xlsx(period="С 2026-11-16 по 2026-11-22", orders_1=62, price_1=4390)
    up2 = client.post(
        "/api/reports/upload",
        files={
            "file": (
                "week2.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert up2.status_code == 200
    rep2_id = up2.json()["report"]["id"]
    assert rep2_id != rep1_id

    # 3. Список отчётов отсортирован по свежести (сначала неделя 2) и содержит сводку артикулов.
    lst = client.get("/api/reports").json()
    assert len(lst["items"]) == 2
    assert lst["items"][0]["id"] == rep2_id
    assert lst["items"][1]["id"] == rep1_id
    assert len(lst["items"][0]["articles"]) == 2

    # 4. PATCH меняет «наш» артикул и синхронизирует is_our в БД.
    patch_res = client.patch(f"/api/reports/{rep2_id}", json={"our_article_id": 900100002})
    assert patch_res.status_code == 200
    assert patch_res.json()["report"]["our_article_id"] == 900100002

    # 5. Обновление карточек WB сохраняется в кэше и отчёте.
    ref_res = client.post(f"/api/reports/{rep2_id}/refresh-cards")
    assert ref_res.status_code == 200
    assert ref_res.json()["cards_loaded"] == 2

    # 6. Прямо в таблице compare_report_articles хранятся и артикул (nm_id), и даты.
    with psycopg.connect(TEST_DSN) as conn:
        db_rows = conn.execute(
            """
            select nm_id, report_date::text, period_start::text, period_end::text, orders
            from public.compare_report_articles
            where nm_id = 900100009
            order by report_date asc
            """
        ).fetchall()
    assert db_rows == [
        (900100009, "2026-11-15", "2026-11-09", "2026-11-15", 45),
        (900100009, "2026-11-22", "2026-11-16", "2026-11-22", 62),
    ]

    # 7. История (/api/history) отдаёт оба снимка хронологически.
    hist = client.get("/api/history?articles=900100009").json()["items"]
    assert len(hist) == 2
    assert hist[0]["report_id"] == rep1_id
    assert hist[0]["report_date"] == "2026-11-15"
    assert hist[0]["orders"] == 45
    assert hist[1]["report_id"] == rep2_id
    assert hist[1]["report_date"] == "2026-11-22"
    assert hist[1]["orders"] == 62

    # 8. Удаление отчёта работает и каскадно убирает его точки из истории.
    del_res = client.delete(f"/api/reports/{rep1_id}")
    assert del_res.status_code == 200
    assert len(client.get("/api/history?articles=900100009").json()["items"]) == 1


def test_parser_handles_broken_xlsx_dimension_tag():
    """Некоторые выгрузки WB имеют ref='A1' в sheet1.xml — read_only=False должен читать все строки."""
    import zipfile

    raw_xlsx = _make_sample_xlsx(period="С 2026-11-23 по 2026-11-29", orders_1=77, price_1=4100)
    patched = BytesIO()
    with zipfile.ZipFile(BytesIO(raw_xlsx), "r") as zin, zipfile.ZipFile(patched, "w") as zout:
        for item in zin.infolist():
            content = zin.read(item.filename)
            if item.filename.startswith("xl/worksheets/sheet") and item.filename.endswith(".xml"):
                import re
                content = re.sub(rb'<dimension ref="[^"]+"', rb'<dimension ref="A1"', content)
            zout.writestr(item, content)

    payload, fmt, _ = parse_wb_compare_bytes("broken_dim.xlsx", patched.getvalue())
    assert fmt == "xlsx"
    assert len(payload["articles"]) == 2
    orders = next(m for m in payload["metrics"] if m["name"] == "Заказы, шт")
    assert orders["cur"]["900100009"] == 77


def test_zip_wrapped_xlsx_upload_and_dedup(client: TestClient):
    """WB может отдавать выгрузку в .zip с .xlsx внутри; архив распаковывается и дедуплицируется по внутреннему .xlsx."""
    import zipfile

    inner_xlsx = _make_sample_xlsx(period="С 2026-11-11 по 2026-11-17", orders_1=88, price_1=4300)
    archive_buf = BytesIO()
    with zipfile.ZipFile(archive_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr("__MACOSX/._17-11-2026 вельвет неделя.xlsx", b"junk")
        zout.writestr("17-11-2026 вельвет неделя.xlsx", inner_xlsx)
    zip_bytes = archive_buf.getvalue()

    res_zip = client.post(
        "/api/reports/upload",
        files={"file": ("export.zip", zip_bytes, "application/zip")},
    )
    assert res_zip.status_code == 200
    rep_zip = res_zip.json()["report"]
    assert rep_zip["source_format"] == "xlsx"
    assert rep_zip["already_existed"] is False

    # Даже если клиент прислал ZIP под ошибочным именем .xlsx — распаковка и дедупликация срабатывают.
    res_misnamed = client.post(
        "/api/reports/upload",
        files={"file": ("wb_compare.xlsx", zip_bytes, "application/octet-stream")},
    )
    assert res_misnamed.status_code == 200
    assert res_misnamed.json()["report"]["id"] == rep_zip["id"]
    assert res_misnamed.json()["report"]["already_existed"] is True

    # Повторная отправка распакованного внутреннего .xlsx даёт тот же отчёт без дубля.
    res_inner = client.post(
        "/api/reports/upload",
        files={"file": ("17-11-2026 вельвет неделя.xlsx", inner_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert res_inner.status_code == 200
    assert res_inner.json()["report"]["id"] == rep_zip["id"]
    assert res_inner.json()["report"]["already_existed"] is True


def test_products_catalog_and_auto_our_article_across_competitors(client: TestClient):
    """Сквозная история по нашему товару сохраняется и автоопределяется даже при смене конкурентов и порядка столбцов."""
    rep1_bytes = _make_sample_xlsx(
        period="С 2026-11-09 по 2026-11-15",
        orders_1=45,
        art_1=900100009,
        art_2=900100002,
    )
    r1 = client.post(
        "/api/reports/upload",
        files={"file": ("prodA_w1.xlsx", rep1_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r1.status_code == 200
    rep1_id = r1.json()["report"]["id"]
    assert r1.json()["report"]["our_article_id"] == 900100009

    rep2_bytes = _make_sample_xlsx(
        period="С 2026-11-10 по 2026-11-16",
        orders_1=30,
        art_1=900200006,
        art_2=900200001,
    )
    r2 = client.post(
        "/api/reports/upload",
        files={"file": ("prodB_w1.xlsx", rep2_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r2.status_code == 200
    assert r2.json()["report"]["our_article_id"] == 900200006

    # Новая выгрузка по товару A, где в первом столбце стоит новый конкурент 999888777, а наш 900100009 — вторым.
    rep3_bytes = _make_sample_xlsx(
        period="С 2026-11-16 по 2026-11-22",
        orders_1=19,
        orders_2=68,
        art_1=999888777,
        art_2=900100009,
    )
    r3 = client.post(
        "/api/reports/upload",
        files={"file": ("prodA_w2_other_comps.xlsx", rep3_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r3.status_code == 200
    rep3 = r3.json()["report"]
    rep3_id = rep3["id"]
    assert rep3["our_article_id"] == 900100009

    prods = client.get("/api/products")
    assert prods.status_code == 200
    items = prods.json()["items"]
    assert [p["nm_id"] for p in items] == [900100009, 900200006]

    prod_a = items[0]
    assert prod_a["reports_count"] == 2
    assert prod_a["report_ids"] == [rep3_id, rep1_id]
    assert prod_a["latest_orders"] == 68
    assert prod_a["prev_orders"] == 45
    assert prod_a["orders_delta"] == 23


def test_our_brands_auto_detection_and_reconcile(client: TestClient):
    """Регистрация нашего бренда исправляет уже загруженные отчёты и определяет новый артикул бренда в следующих выгрузках."""
    r1 = client.post(
        "/api/reports/upload",
        files={
            "file": (
                "velvet.xlsx",
                _make_sample_xlsx(
                    period="С 2026-11-11 по 2026-11-17",
                    art_1=900200008,
                    art_2=900200009,
                    brand_1="RIVALX",
                    brand_2="DEMO_BRAND",
                    orders_1=157,
                    orders_2=44,
                ),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r1.status_code == 200
    rep1 = r1.json()["report"]
    assert rep1["our_article_id"] == 900200008
    assert rep1["title"].startswith("RIVALX (2 арт.)")

    # Добавление бренда DEMO_BRAND сразу пересчитывает существующий отчёт №1.
    br = client.post("/api/brands", json={"brand": "DEMO_BRAND"})
    assert br.status_code == 200
    assert br.json()["brand"]["brand_key"] == "demo_brand"
    assert br.json()["brand"]["supplier_id"] == 1000001
    assert br.json()["reconciled_reports"] == 1

    rep1_after = client.get(f"/api/reports/{rep1['id']}").json()
    assert rep1_after["our_article_id"] == 900200009
    assert rep1_after["title"].startswith("DEMO_BRAND (2 арт.)")

    # Вторая выгрузка уже содержит другой товар DEMO_BRAND (900100028) на 2-м месте — выбирается автоматически.
    r2 = client.post(
        "/api/reports/upload",
        files={
            "file": (
                "zipka.xlsx",
                _make_sample_xlsx(
                    period="С 2026-11-12 по 2026-11-18",
                    art_1=900200006,
                    art_2=900100028,
                    brand_1="Altidor",
                    brand_2="DEMO_BRAND",
                    orders_1=70,
                    orders_2=95,
                ),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r2.status_code == 200
    rep2 = r2.json()["report"]
    assert rep2["our_article_id"] == 900100028
    assert rep2["title"].startswith("DEMO_BRAND (2 арт.)")

    prods = client.get("/api/products").json()["items"]
    assert [p["nm_id"] for p in prods] == [900100028, 900200009]
    assert all(p["brand"] == "DEMO_BRAND" for p in prods)


def test_seller_hint_and_multi_cabinet_seller_rules(client: TestClient):
    """Автоопределение нового бренда по seller_hint из шапки ЛК WB и по правилу ИП/ООО с мягким удалением."""
    from app.repository import seed_default_our_rules

    # Кейс 1: расширение передаёт seller_hint активного кабинета WB, а новый бренд DEMO_BRAND_2 стоит во 2-м столбце.
    r1 = client.post(
        "/api/reports/upload",
        data={"seller_hint": "ИП Петрова А. С."},
        files={
            "file": (
                "mast.xlsx",
                _make_sample_xlsx(
                    period="С 2026-11-11 по 2026-11-17",
                    art_1=900200008,
                    art_2=555666777,
                    brand_1="RIVALX",
                    brand_2="DEMO_BRAND_2",
                    orders_1=120,
                    orders_2=65,
                ),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r1.status_code == 200
    rep1 = r1.json()["report"]
    assert rep1["our_article_id"] == 555666777
    assert rep1["title"].startswith("DEMO_BRAND_2 (2 арт.)")

    brands_after_hint = client.get("/api/brands").json()["items"]
    assert any(b["brand_key"] == "demo_brand_2" and b["supplier_id"] == 777888 for b in brands_after_hint)

    # Кейс 2: добавляем правило по фамилии ИП ("Иванов") и загружаем новый бренд NEW_DEMO_BRAND без seller_hint.
    br = client.post("/api/brands", json={"brand": "Иванов"})
    assert br.status_code == 200

    r2 = client.post(
        "/api/reports/upload",
        files={
            "file": (
                "new_demo_brand.xlsx",
                _make_sample_xlsx(
                    period="С 2026-11-12 по 2026-11-18",
                    art_1=900200006,
                    art_2=900200009,
                    brand_1="Altidor",
                    brand_2="NEW_DEMO_BRAND",
                    orders_1=70,
                    orders_2=88,
                ),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r2.status_code == 200
    rep2 = r2.json()["report"]
    assert rep2["our_article_id"] == 900200009
    assert rep2["title"].startswith("NEW_DEMO_BRAND (2 арт.)")

    # Мягкое удаление правила "Иванов": не возвращается при повторном seed_default_our_rules.
    del_res = client.delete("/api/brands/иванов")
    assert del_res.status_code == 200
    seed_default_our_rules(client.app.state.pool, ["Иванов"])
    active_keys = [b["brand_key"] for b in client.get("/api/brands").json()["items"]]
    assert "иванов" not in active_keys
    assert "demo_brand_2" in active_keys


def test_presets_and_daily_sync_cover_change_and_funnel(pg_test_dsn: str):
    from app.daily_sync import collect_tracked_articles

    _reset_test_db(pg_test_dsn)
    card_version = {"ver": 1}

    def dynamic_fetcher(nm_id: str) -> dict:
        base = _fake_card_fetcher(nm_id)
        if card_version["ver"] == 2 and nm_id == "900100002":
            base["cover_signature"] = "etag-900100002-v2"
            base["desc_len"] += 120
            base["options"].append({"name": "Декор", "value": "принт"})
        return base

    def mock_funnel(target_date: date) -> dict[int, dict]:
        return {
            900100009: {
                "nmid": 900100009,
                "brandname": "CompAlpha",
                "avg_price_rub": 4420,
                "open_card_count": 820,
                "add_to_cart_count": 48,
                "add_to_cart_conversion": 5.85,
                "orders_count": 11 if target_date.day == 17 else 15,
                "cart_to_order_conversion": 22.9,
                "buyouts_count": 5,
                "buyouts_percent": 45.0,
                "cancel_count": 2,
                "stocks_wb": 38,
                "stocks_mp": 10,
            }
        }

    settings = Settings(
        app_root=ROOT,
        database_url=pg_test_dsn,
        app_version="0.2.0-test",
        basework_issuer="",
        basework_origin="",
        seed_sample_on_empty=False,
        pool_min_size=1,
        pool_max_size=4,
    )
    app = create_app(settings, card_fetcher=dynamic_fetcher, funnel_fetcher=mock_funnel)
    with TestClient(app) as tc:
        # 1. Создаём и читаем пресеты
        p_res = tc.post(
            "/api/presets",
            json={
                "name": "Зипки тест",
                "our_article_id": 900100009,
                "competitor_ids": [900100002, 900100009],
                "auto_track_daily": True,
            },
        )
        assert p_res.status_code == 200
        preset = p_res.json()["preset"]
        assert preset["competitor_ids"] == [900100002]
        assert preset["all_article_ids"] == [900100009, 900100002]
        assert len(tc.get("/api/presets").json()["items"]) == 1

        tracked = collect_tracked_articles(app.state.pool)
        assert [(x["nm_id"], x["is_our"]) for x in tracked] == [(900100009, True), (900100002, False)]

        # 2. День 1: автоснимок контента + воронка wbToPostgre
        day1 = date.today() - timedelta(days=1)
        s1 = tc.post("/api/daily/sync", json={"target_date": day1.isoformat()})
        assert s1.status_code == 200
        assert s1.json()["synced_articles"] == 2
        assert s1.json()["funnel_updated"] == 1
        assert s1.json()["cover_changes"] == 0

        # 3. День 2: конкурент 900100002 поменял обложку, описание и характеристику
        card_version["ver"] = 2
        day2 = date.today()
        s2 = tc.post("/api/daily/sync", json={"target_date": day2.isoformat()})
        assert s2.status_code == 200
        assert s2.json()["cover_changes"] == 1

        daily_items = tc.get("/api/daily?articles=900100009,900100002").json()["items"]
        assert len(daily_items) == 4
        comp_day2 = next(x for x in daily_items if x["nm_id"] == 900100002 and x["metric_date"] == day2.isoformat())
        assert comp_day2["cover_changed"] is True
        assert comp_day2["desc_delta"] == 120
        assert comp_day2["specs_delta"] == 1
        assert comp_day2["sources"] == ["wbbasket"]

        our_day2 = next(x for x in daily_items if x["nm_id"] == 900100009 and x["metric_date"] == day2.isoformat())
        assert set(our_day2["sources"]) == {"wbToPostgre", "wbbasket"}
        assert our_day2["wb_stock_total"] == 38

        # 4. Удаление пресета
        assert tc.delete(f"/api/presets/{preset['id']}").status_code == 200
        assert tc.get("/api/presets").json()["items"] == []


def test_ingest_token_and_cors(pg_test_dsn: str, tmp_path: Path):
    _reset_test_db(pg_test_dsn)
    cred_id = str(uuid.uuid4())
    cred_secret = secrets.token_urlsafe(32)
    cfg_file = tmp_path / "basework.json"
    cfg_file.write_text(
        json.dumps(
            {
                "shell_origin": "http://127.0.0.1:9000",
                "app_origin": "http://127.0.0.1:8000",
                "center_origin": "http://127.0.0.1:9001",
                "issuer": "http://127.0.0.1:9000",
                "credential_id": cred_id,
                "credential_secret": cred_secret,
            }
        ),
        encoding="utf-8",
    )

    ingest_secret = "ext_ingest_secret_value_12345"
    settings = Settings(
        app_root=ROOT,
        database_url=pg_test_dsn,
        app_version="0.2.0-test",
        basework_issuer="",
        basework_origin="",
        seed_sample_on_empty=False,
        pool_min_size=1,
        pool_max_size=4,
        basework_config_path=str(cfg_file),
        ingest_api_token=ingest_secret,
    )
    app = create_app(settings, card_fetcher=_fake_card_fetcher)
    with TestClient(app) as tc:
        # CORS preflight от Chrome-расширения
        opt = tc.options(
            "/api/reports/upload",
            headers={
                "Origin": "chrome-extension://abcdefghijklmnop",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "X-Ingest-Token",
            },
        )
        assert opt.status_code == 200
        assert opt.headers.get("access-control-allow-origin") == "chrome-extension://abcdefghijklmnop"

        pna = tc.options(
            "/api/presets",
            headers={
                "Origin": "chrome-extension://abcdefghijklmnop",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        assert pna.status_code == 200
        assert pna.headers.get("access-control-allow-private-network") == "true"

        # Неверный токен -> 401
        bad = tc.post(
            "/api/reports/upload",
            headers={"X-Ingest-Token": "wrong"},
            files={"file": ("sample_compare.csv", SAMPLE_CSV.read_bytes(), "text/csv")},
        )
        assert bad.status_code == 401
        assert tc.get("/health", headers={"X-Ingest-Token": "wrong"}).status_code == 401
        assert tc.get("/health").status_code == 200

        # Верный токен -> 200 на загрузку отчёта и пресеты, 403 на удаление
        ok_up = tc.post(
            "/api/reports/upload",
            headers={"X-Ingest-Token": ingest_secret},
            files={"file": ("sample_compare.csv", SAMPLE_CSV.read_bytes(), "text/csv")},
        )
        assert ok_up.status_code == 200
        rep_id = ok_up.json()["report"]["id"]
        assert ok_up.json()["report"]["created_by"] == "extension"

        ok_preset = tc.get("/api/presets", headers={"X-Ingest-Token": ingest_secret})
        assert ok_preset.status_code == 200

        denied_del = tc.delete(f"/api/reports/{rep_id}", headers={"X-Ingest-Token": ingest_secret})
        assert denied_del.status_code == 403


def test_basework_bridge_auth_flow(pg_test_dsn: str, tmp_path: Path):
    _reset_test_db(pg_test_dsn)
    cred_id = str(uuid.uuid4())
    cred_secret = secrets.token_urlsafe(32)
    subject_id = str(uuid.uuid4())
    sid = secrets.token_urlsafe(32)
    browser_scope = hashlib.sha256(b"browser-scope").hexdigest()
    cfg_file = tmp_path / "basework.json"
    cfg_file.write_text(
        json.dumps(
            {
                "shell_origin": "http://127.0.0.1:9000",
                "app_origin": "http://127.0.0.1:8000",
                "center_origin": "http://127.0.0.1:9001",
                "issuer": "http://127.0.0.1:9000",
                "credential_id": cred_id,
                "credential_secret": cred_secret,
            }
        ),
        encoding="utf-8",
    )

    state = {"allow": True, "last_challenge": ""}

    def mock_center(op: str, payload: dict) -> dict:
        if op == "redeem":
            assert hashlib.sha256(payload["verifier"].encode()).hexdigest() == state["last_challenge"]
            return {
                "v": 1,
                "aud": "internal-ads",
                "iss": "http://127.0.0.1:9000",
                "sub": subject_id,
                "name": "Тестовый пользователь",
                "sid": sid,
                "browser_scope": browser_scope,
                "credential_id": cred_id,
                "assignment_revision": 1,
                "session_generation": 1,
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=90)).isoformat(),
            }
        if op == "authorize":
            assert payload["action"] in {"open", "reports.read", "reports.upload", "reports.delete", "permissions.assign"}
            return {
                "v": 1,
                "aud": "internal-ads",
                "iss": "http://127.0.0.1:9000",
                "allowed": state["allow"],
                "subject_uuid": subject_id,
                "assignment_revision": 1,
                "session_generation": 1,
                "application": "internal-ads",
                "action": payload["action"],
                "resource": {"type": payload["resource_type"], "id": payload["resource_id"]},
            }
        raise AssertionError(f"Unexpected center op: {op}")

    settings = Settings(
        app_root=ROOT,
        database_url=pg_test_dsn,
        app_version="0.2.0-test",
        basework_issuer="",
        basework_origin="",
        seed_sample_on_empty=False,
        pool_min_size=1,
        pool_max_size=4,
        basework_config_path=str(cfg_file),
    )
    app = create_app(settings, card_fetcher=_fake_card_fetcher, center_caller=mock_center)
    with TestClient(app) as tc:
        # Прямое открытие страниц перенаправляется в оболочку BaseWork, а /embed/ отдаётся для iframe
        r_root = tc.get("/", follow_redirects=False)
        assert r_root.status_code == 302
        assert r_root.headers.get("location") == "http://127.0.0.1:9000/apps/internal-ads/overview"

        r_hist = tc.get("/history", follow_redirects=False)
        assert r_hist.status_code == 302
        assert r_hist.headers.get("location") == "http://127.0.0.1:9000/apps/internal-ads/history"

        r_embed = tc.get("/embed/", follow_redirects=False)
        assert r_embed.status_code == 200
        assert r_embed.headers.get("content-security-policy") == "frame-ancestors 'self' http://127.0.0.1:9000"

        # Без сессии /api/* недоступен
        assert tc.get("/api/reports").status_code == 401
        assert tc.get("/api/daily").status_code == 401

        channel = "a" * 32
        att = tc.post("/basework/attempt", json={"channel": channel})
        assert att.status_code == 200
        att_data = att.json()
        state["last_challenge"] = att_data["challenge"]

        ex = tc.post(
            "/basework/exchange",
            json={
                "attempt": att_data["attempt"],
                "code": secrets.token_urlsafe(32),
                "channel": channel,
                "contract": 1,
            },
        )
        assert ex.status_code == 200
        token = ex.json()["token"]

        headers = {"Authorization": f"Bearer {token}"}
        assert tc.get("/basework/check", headers=headers).json()["user"] == subject_id
        assert tc.get("/api/reports", headers=headers).status_code == 200
        assert tc.post(
            "/api/presets",
            headers=headers,
            json={"name": "Набор тест", "our_article_id": 111111, "competitor_ids": [222222]},
        ).status_code == 200
        assert tc.get("/api/presets", headers=headers).status_code == 200

        state["allow"] = False
        assert tc.get("/api/reports", headers=headers).status_code == 403


def test_card_review_formulas_zero_denominators_and_stop_rules():
    base_report = {
        "id": 101,
        "our_article_id": 900200009,
        "created_at": "2026-11-17T14:00:00+03:00",
        "period_label": "С 2026-11-11 по 2026-11-17",
        "prev_period_label": "С 2026-10-12 по 2026-11-10",
        "review_context": {
            "owner": "Менеджер А",
            "photo_confirmed_ok": True,
        },
        "payload": {
            "meta": {
                "period": "С 2026-11-11 по 2026-11-17",
                "prev_period": "С 2026-10-12 по 2026-11-10",
                "period_start": "2026-11-11",
                "period_end": "2026-11-17",
                "prev_period_start": "2026-10-12",
                "prev_period_end": "2026-11-10",
            },
            "articles": [
                {"id": "900200009", "brand": "DEMO_BRAND", "name": "Брюки вельветовые широкие", "subject": "Брюки"},
                {"id": "900200008", "brand": "RIVALX", "name": "Брюки вельветовые", "subject": "Брюки"},
            ],
            "cards": {
                "900200009": {
                    "title_text": "Брюки вельветовые широкие",
                    "description_text": "Тёплые мужские вельветовые брюки свободного кроя.",
                    "options": [{"name": "Покрой", "value": "широкие"}],
                }
            },
            "metrics": [
                {"name": "Показы", "cur": {"900200009": 10000, "900200008": 40000}, "prev": {"900200009": 30000, "900200008": 90000}},
                {"name": "Переходы в карточку, шт", "cur": {"900200009": 400, "900200008": 3200}, "prev": {"900200009": 0, "900200008": 5000}},
                {"name": "Добавления в корзину, шт", "cur": {"900200009": 20, "900200008": 320}, "prev": {"900200009": 0, "900200008": 500}},
                {"name": "Заказы, шт", "cur": {"900200009": 25, "900200008": 80}, "prev": {"900200009": 0, "900200008": 100}},
                {"name": "Выкупы, шт", "cur": {"900200009": 10, "900200008": 40}, "prev": {}},
                {"name": "Отмены, шт", "cur": {"900200009": 10, "900200008": 40}, "prev": {}},
                {"name": "Минимальная цена со скидкой (по размерам), ₽", "cur": {"900200009": 6000, "900200008": 5000}, "prev": {}},
                {"name": "Максимальная цена со скидкой (по размерам), ₽", "cur": {"900200009": 6000, "900200008": 5000}, "prev": {}},
                {"name": "Медианная цена покупателя, ₽", "cur": {"900200009": 4200, "900200008": 3500}, "prev": {}},
                {"name": "Средняя позиция", "cur": {"900200009": 20, "900200008": 14}, "prev": {}},
                {"name": "Среднее время доставки", "cur": {"900200009": 72, "900200008": 36}, "prev": {}},
            ],
            "queries": [
                {"query": "брюки вельветовые мужские", "article": "900200008", "brand": "RIVALX", "freq": 1936, "pos": 12, "clicks": 100, "carts": 15, "orders": 5},
                {"query": "брюки мужские вельветовые классические", "article": "900200008", "brand": "RIVALX", "freq": 239, "pos": 7, "clicks": 54, "carts": 5, "orders": 3},
                {"query": "брюки женские вельветовые", "article": "900200008", "brand": "RIVALX", "freq": 1500, "pos": 9, "clicks": 80, "carts": 8, "orders": 4},
                {"query": "брюки rivalx", "article": "900200008", "brand": "RIVALX", "freq": 500, "pos": 2, "clicks": 60, "carts": 9, "orders": 4},
                {"query": "900200006", "article": "900200008", "brand": "RIVALX", "freq": 300, "pos": 1, "clicks": 40, "carts": 8, "orders": 5},
                {"query": "джинсы вельветовые мужские", "article": "900200008", "brand": "RIVALX", "freq": 638, "pos": 5, "clicks": 164, "carts": 16, "orders": 8},
            ],
            "warehouses": [
                {"article": "900200009", "warehouse": "Склад WB", "stock": 2, "to_client": 15, "from_client": 3},
                {"article": "900200009", "warehouse": "Свой склад", "stock": 273, "to_client": 0, "from_client": 0},
            ],
        },
    }

    rev_content = build_card_review(base_report, overrides={"role_profile": "content_ads"})
    our_cur = rev_content["metrics_summary"]["our_cur"]
    our_prev = rev_content["metrics_summary"]["our_prev"]

    assert round(our_cur["ctr"], 2) == 4.0
    assert round(our_cur["cr_cart"], 2) == 5.0
    # Некогортные заказы > корзин не обрезаются искусственно.
    assert round(our_cur["cr_order"], 2) == 125.0
    assert our_cur["non_cohort_orders_gt_carts"] is True
    assert round(our_cur["buyout_pct"], 2) == 50.0
    assert round(our_cur["spp_gap_pct"], 1) == 30.0
    # Нулевой знаменатель в предыдущем периоде не даёт 0%, а остаётся None.
    assert our_prev["cr_cart"] is None
    assert "неполным" in rev_content["fields"][1]["text"].lower()
    assert rev_content["meta"]["incomplete_end_day"] is True
    assert rev_content["meta"]["period_length_mismatch"] is True
    assert "в среднем за день" in rev_content["short_summary"]["our_dynamics"]
    # Стоп-правила и роль content_ads: не ставить пересъёмку, не ставить задачи на отгрузку/цену.
    what_do_content = next(f["text"] for f in rev_content["fields"] if f["key"] == "what_do")
    what_not = next(f["text"] for f in rev_content["fields"] if f["key"] == "what_not")
    price_field = next(f["text"] for f in rev_content["fields"] if f["key"] == "price_spp")
    assert "отгрузку" not in what_do_content.lower()
    assert "джинсы" not in what_do_content.lower()
    assert "rivalx" not in what_do_content.lower()
    assert "900200006" not in what_do_content.lower()
    assert "пересъёмку" in what_not.lower()
    assert "фактическую спп не подтверждает" in price_field.lower()

    # Проверка профиля full_owner: появляются задачи по складам WB / ценовой экономике.
    rev_owner = build_card_review(base_report, overrides={"role_profile": "full_owner"})
    what_do_owner = next(f["text"] for f in rev_owner["fields"] if f["key"] == "what_do")
    assert "отгрузку" in what_do_owner.lower()

    # Проверка запросов в режиме competitor_queries (наших строк нет) и SEO/конфликтов.
    q_data = rev_content["queries"]
    assert q_data["mode"] == "competitor_queries"
    assert q_data["irrelevant_count"] == 1  # женский запрос отсеян автоматически
    q_by_text = {q["query"]: q for q in q_data["items"]}
    assert q_by_text["брюки вельветовые мужские"]["seo_status"] in ("in_title", "in_body")
    assert q_by_text["брюки мужские вельветовые классические"]["fit_conflict"] is True
    assert q_by_text["джинсы вельветовые мужские"]["type_conflict"] is True

    # Проверка режима losses при наличии наших переходов/корзин по общим запросам.
    report_with_our_q = json.loads(json.dumps(base_report))
    report_with_our_q["payload"]["queries"].append({
        "query": "брюки вельветовые мужские",
        "article": "900200009",
        "brand": "DEMO_BRAND",
        "freq": 1936,
        "pos": 18,
        "clicks": 50,
        "carts": 2,
        "orders": 1,
    })
    rev_losses = build_card_review(report_with_our_q)
    assert rev_losses["queries"]["mode"] == "losses"
    top_q = rev_losses["queries"]["items"][0]
    assert top_q["query"] == "брюки вельветовые мужские"
    assert top_q["gap_pp"] == 11.0  # 15% у RIVALX - 4% у нас
    assert round(top_q["loss_score"], 2) == round(1936 * 11.0 / 100.0, 2)


def test_report_review_context_persistence_and_ab_comparison(client):
    xlsx_a = _make_sample_xlsx(
        period="С 2026-11-02 по 2026-11-08",
        orders_1=40,
        orders_2=80,
        art_1=900100028,
        art_2=900100009,
        brand_1="DEMO_BRAND",
        brand_2="CompAlpha",
    )
    xlsx_b = _make_sample_xlsx(
        period="С 2026-11-09 по 2026-11-15",
        orders_1=68,
        orders_2=95,
        art_1=900100028,
        art_2=900100002,
        brand_1="DEMO_BRAND",
        brand_2="CompBeta",
    )

    r_a = client.post("/api/reports/upload", files={"file": ("point_a.xlsx", xlsx_a, "application/octet-stream")})
    assert r_a.status_code == 200
    id_a = r_a.json()["report"]["id"]

    r_b = client.post("/api/reports/upload", files={"file": ("point_b.xlsx", xlsx_b, "application/octet-stream")})
    assert r_b.status_code == 200
    id_b = r_b.json()["report"]["id"]

    patch_res = client.patch(
        f"/api/reports/{id_b}",
        json={
            "review_context": {
                "owner": "Менеджер Б",
                "changes_summary": "Добавили SEO-ключи по зипке",
                "changes_date": "2026-11-09",
                "photo_confirmed_ok": True,
                "wallet_price_our": 3650,
                "excluded_queries": ["худи мужское"],
            }
        },
    )
    assert patch_res.status_code == 200
    saved_ctx = patch_res.json()["report"]["review_context"]
    assert saved_ctx["owner"] == "Менеджер Б"
    assert saved_ctx["excluded_queries"] == ["худи мужское"]

    get_b = client.get(f"/api/reports/{id_b}")
    assert get_b.status_code == 200
    assert get_b.json()["review_context"]["wallet_price_our"] == 3650.0

    an = client.get(f"/api/reports/{id_b}/analysis?baseline_report_id={id_a}")
    assert an.status_code == 200
    data = an.json()
    assert data["meta"]["analysis_mode"] == "point_ab"
    assert data["meta"]["peer_composition"]["common_peer_ids"] == []
    assert "сменился 1 конкурент" in data["meta"]["peer_composition"]["summary_text"].lower()
    assert "общих конкурентов между а и б нет" in data["fields"][0]["text"].lower()
    assert "менеджер б" in data["fields"][6]["text"].lower()
    assert "2026-11-12" in data["fields"][6]["text"]
    assert "2026-11-16" in data["fields"][6]["text"]
    assert data["queries"]["excluded_count"] == 1
    assert data["queries"]["excluded_items"][0]["query"] == "худи мужское"

    assert client.get("/api/reports/999999/analysis").status_code == 404


def test_article_profile_persistence_across_reports(client: TestClient):
    """Память по SKU (ответственный, профиль, ДРР, фото и исключённые запросы) наследуется новыми отчётами."""
    xlsx_a = _make_sample_xlsx(
        period="С 2026-11-02 по 2026-11-08",
        orders_1=40,
        art_1=900100028,
        art_2=900100009,
        brand_1="DEMO_BRAND",
        brand_2="CompAlpha",
    )
    xlsx_b = _make_sample_xlsx(
        period="С 2026-11-09 по 2026-11-15",
        orders_1=58,
        art_1=900100028,
        art_2=900100002,
        brand_1="DEMO_BRAND",
        brand_2="CompBeta",
    )
    xlsx_c = _make_sample_xlsx(
        period="С 2026-11-16 по 2026-11-22",
        orders_1=72,
        art_1=900100028,
        art_2=900100002,
        brand_1="DEMO_BRAND",
        brand_2="CompBeta",
    )

    id_a = client.post("/api/reports/upload", files={"file": ("a.xlsx", xlsx_a, "application/octet-stream")}).json()["report"]["id"]
    client.patch(
        f"/api/reports/{id_a}",
        json={
            "profile_nm_id": 900100028,
            "review_context": {
                "owner": "Менеджер А",
                "role_profile": "full_owner",
                "target_drr_pct": 14.5,
                "photo_confirmed_ok": True,
                "excluded_queries": ["худи мужское"],
            },
        },
    )

    rep_b = client.post("/api/reports/upload", files={"file": ("b.xlsx", xlsx_b, "application/octet-stream")}).json()["report"]
    id_b = rep_b["id"]
    assert rep_b["review_context"]["owner"] == "Менеджер А"
    assert rep_b["review_context"]["role_profile"] == "full_owner"
    assert rep_b["review_context"]["target_drr_pct"] == 14.5
    assert rep_b["review_context"]["photo_confirmed_ok"] is True
    assert rep_b["review_context"]["excluded_queries"] == ["худи мужское"]

    an_b = client.get(f"/api/reports/{id_b}/analysis").json()
    assert an_b["context"]["owner"] == "Менеджер А"
    assert an_b["queries"]["excluded_count"] == 1

    # Возврат запроса из исключённых очищает и отчёт Б, и долгосрочный профиль SKU.
    client.patch(
        f"/api/reports/{id_b}",
        json={"profile_nm_id": 900100028, "review_context": {"excluded_queries": []}},
    )
    rep_c = client.post("/api/reports/upload", files={"file": ("c.xlsx", xlsx_c, "application/octet-stream")}).json()["report"]
    assert rep_c["review_context"]["owner"] == "Менеджер А"
    assert rep_c["review_context"]["excluded_queries"] == []


def test_analysis_auto_refreshes_old_cache_and_reads_daily_content_events(pg_test_dsn: str):
    """Автодогрузка неполного кэша текста WB и включение событий daily_article_snapshots в диагноз."""
    _reset_test_db(pg_test_dsn)
    ver = {"step": 1}

    def dyn_fetcher(nm_id: str) -> dict:
        base = _fake_card_fetcher(nm_id)
        if ver["step"] == 2:
            if nm_id == "900100002":
                base["cover_signature"] = "etag-comp-v2"
            if nm_id == "900200009":
                base["desc_len"] += 140
        return base

    settings = Settings(
        app_root=ROOT,
        database_url=pg_test_dsn,
        app_version="0.2.0-test",
        basework_issuer="",
        basework_origin="",
        seed_sample_on_empty=False,
        pool_min_size=1,
        pool_max_size=4,
    )
    app = create_app(settings, card_fetcher=dyn_fetcher)
    with TestClient(app) as tc:
        rep_id = tc.post(
            "/api/reports/upload",
            files={
                "file": (
                    "velvet.xlsx",
                    _make_sample_xlsx(
                        period="С 2026-11-11 по 2026-11-17",
                        art_1=900200009,
                        art_2=900100002,
                        brand_1="DEMO_BRAND",
                        brand_2="CompBeta",
                    ),
                    "application/octet-stream",
                )
            },
        ).json()["report"]["id"]

        # Фиксируем 2 дня автоснимков в рамках периода отчёта: у нашего выросло описание, конкурент сменил обложку.
        tc.post("/api/daily/sync", json={"target_date": "2026-11-14"})
        ver["step"] = 2
        tc.post("/api/daily/sync", json={"target_date": "2026-11-15"})

        # Имитируем старый кэш до миграции (desc_len > 0, но description_text = '') и пустой текст в payload.
        with psycopg.connect(pg_test_dsn, autocommit=True) as conn:
            conn.execute(
                """
                update public.wb_card_cache
                set title_text = '', description_text = '', desc_len = 950, fetched_at = now()
                where nm_id = 900200009
                """
            )
            row = conn.execute("select payload from public.compare_reports where id = %s", (rep_id,)).fetchone()
            pl = row[0]
            pl["cards"]["900200009"]["title_text"] = ""
            pl["cards"]["900200009"]["description_text"] = ""
            conn.execute("update public.compare_reports set payload = %s where id = %s", (json.dumps(pl), rep_id))

        an = tc.get(f"/api/reports/{rep_id}/analysis").json()
        assert an["meta"]["card_text_loaded"] is True
        assert an["meta"]["card_desc_missing"] is False
        events_meta = an["meta"]["content_events"]
        assert len(events_meta["our"]) == 1
        assert events_meta["our"][0]["desc_delta"] == 140
        assert len(events_meta["peers"]) == 1
        assert events_meta["peers"][0]["cover_changed"] is True
        assert "автоснимк" in an["fields"][0]["text"].lower()
        assert "смена обложки" in an["fields"][0]["text"].lower()


def test_insulation_season_and_material_conflicts_in_review():
    """Сверка конфликтов утепления, сезона и эксклюзивного материала по характеристикам карточки."""
    report = {
        "id": 202,
        "our_article_id": 900200009,
        "created_at": "2026-11-16T12:00:00+03:00",
        "period_label": "С 2026-11-09 по 2026-11-15",
        "review_context": {},
        "payload": {
            "meta": {"period": "С 2026-11-09 по 2026-11-15", "period_start": "2026-11-09", "period_end": "2026-11-15"},
            "articles": [
                {"id": "900200009", "brand": "DEMO_BRAND", "name": "Брюки вельветовые широкие", "subject": "Брюки"},
                {"id": "900200008", "brand": "RIVALX", "name": "Брюки мужские", "subject": "Брюки"},
            ],
            "cards": {
                "900200009": {
                    "title_text": "Брюки вельветовые широкие мужские",
                    "description_text": "Демисезонные вельветовые брюки свободного кроя без начеса.",
                    "options": [
                        {"name": "Утеплитель", "value": "без утеплителя"},
                        {"name": "Состав", "value": "хлопок 98%, эластан 2%"},
                    ],
                }
            },
            "metrics": [
                {"name": "Показы", "cur": {"900200009": 12000, "900200008": 25000}, "prev": {}},
                {"name": "Переходы в карточку, шт", "cur": {"900200009": 600, "900200008": 1200}, "prev": {}},
                {"name": "Добавления в корзину, шт", "cur": {"900200009": 40, "900200008": 90}, "prev": {}},
                {"name": "Заказы, шт", "cur": {"900200009": 12, "900200008": 30}, "prev": {}},
            ],
            "queries": [
                {"query": "брюки вельветовые мужские", "article": "900200008", "brand": "RIVALX", "freq": 2000, "pos": 10, "clicks": 100, "carts": 12, "orders": 5},
                {"query": "брюки мужские зимние с начесом", "article": "900200008", "brand": "RIVALX", "freq": 3000, "pos": 8, "clicks": 150, "carts": 20, "orders": 9},
                {"query": "брюки кожаные мужские", "article": "900200008", "brand": "RIVALX", "freq": 1500, "pos": 12, "clicks": 90, "carts": 15, "orders": 6},
                {"query": "брюки льняные мужские", "article": "900200008", "brand": "RIVALX", "freq": 1100, "pos": 14, "clicks": 80, "carts": 12, "orders": 5},
            ],
            "warehouses": [],
        },
    }

    rev = build_card_review(report)
    by_q = {q["query"]: q for q in rev["queries"]["items"]}
    assert by_q["брюки вельветовые мужские"]["attr_conflict"] is False
    assert by_q["брюки вельветовые мужские"]["priority"] == 1
    assert by_q["брюки мужские зимние с начесом"]["attr_conflict"] is True
    assert by_q["брюки мужские зимние с начесом"]["priority"] == 2
    assert by_q["брюки кожаные мужские"]["attr_conflict"] is True
    assert by_q["брюки льняные мужские"]["attr_conflict"] is True

    what_do = next(f["text"] for f in rev["fields"] if f["key"] == "what_do").lower()
    assert "начес" not in what_do
    assert "кожан" not in what_do
    assert "льнян" not in what_do


def test_ads_stats_xlsx_csv_upload_sync_and_review_integration(pg_test_dsn: str):
    """Загрузка статистики РК (XLSX по кампаниям и фразам, CSV, синк wbToPostgre) перестраивает рекомендации и ДРР."""
    _reset_test_db(pg_test_dsn)

    def mock_ads_fetcher(nm_id: int, cur_range: tuple[date, date], prev_range: tuple[date, date] | None):
        return {
            "source": "wb_api",
            "source_label": "wbToPostgre (/report_by_advert_budget)",
            "updated_at": "2026-11-17T12:00:00Z",
            "period_mismatch": False,
            "data_period": {"start": cur_range[0].isoformat(), "end": cur_range[1].isoformat()},
            "cur": {"views": 8000, "clicks": 400, "spend": 2400.0, "carts": 30, "orders": 10, "orders_sum": 40000.0},
            "prev": None,
            "campaigns": [{"id": "991", "name": "Поиск Вельвет", "bid_type": "unified", "views": 8000, "clicks": 400, "spend": 2400.0, "carts": 30, "orders": 10, "orders_sum": 40000.0}],
            "by_query": [],
        }

    settings = Settings(
        app_root=ROOT,
        database_url=pg_test_dsn,
        app_version="0.2.0-test",
        basework_issuer="",
        basework_origin="",
        seed_sample_on_empty=False,
        pool_min_size=1,
        pool_max_size=4,
    )
    app = create_app(settings, card_fetcher=_fake_card_fetcher, ads_fetcher=mock_ads_fetcher)
    with TestClient(app) as tc:
        rep_id = tc.post(
            "/api/reports/upload",
            files={
                "file": (
                    "velvet.xlsx",
                    _make_sample_xlsx(
                        period="С 2026-11-11 по 2026-11-17",
                        art_1=900200009,
                        art_2=900200008,
                        brand_1="DEMO_BRAND",
                        brand_2="RIVALX",
                    ),
                    "application/octet-stream",
                )
            },
        ).json()["report"]["id"]

        tc.patch(
            f"/api/reports/{rep_id}",
            json={"profile_nm_id": 900200009, "review_context": {"target_drr_pct": 12.0}},
        )

        # Создаём XLSX статистики РК с 2 листами: кампании по дням + ключевые фразы (включая чужой артикул для проверки фильтрации).
        wb = Workbook()
        ws_c = wb.active
        ws_c.title = "Статистика по кампаниям"
        ws_c.append(["Отчёт по продвижению"])
        ws_c.append(["Дата", "Артикул WB", "ID кампании", "Название кампании", "Показы", "Клики", "Затраты, ₽", "Корзина", "Заказы", "Заказов на сумму"])
        ws_c.append(["2026-11-12", 900200009, 1001, "Поиск вельвет", 4000, 200, 1200, 20, 4, 16000])
        ws_c.append(["2026-11-13", 900200009, 1002, "Автокарточка", 3000, 150, 900, 0, 0, 0])
        ws_c.append(["2026-11-13", 999999999, 7777, "Чужая РК", 9000, 500, 5000, 10, 2, 8000])
        ws_c.append(["Итого", "", "", "", 16000, 850, 7100, 30, 6, 24000])

        ws_q = wb.create_sheet("Ключевые фразы")
        ws_q.append(["Артикул WB", "Поисковый кластер", "Показы", "Клики", "Затраты", "Добавления в корзину", "Заказы", "Сумма заказов"])
        ws_q.append([900200009, "зипка", 1500, 80, 600, 10, 3, 12000])
        ws_q.append([900200009, "сливной кластер без корзин", 2500, 40, 450, 0, 0, 0])
        buf = BytesIO()
        wb.save(buf)
        wb.close()

        up_ads = tc.post(
            f"/api/reports/{rep_id}/ads/upload",
            files={"file": ("rk_report.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert up_ads.status_code == 200

        an = tc.get(f"/api/reports/{rep_id}/analysis").json()
        assert an["meta"]["wb_ads_api_configured"] is True
        ads_cur = an["ads"]["cur"]
        assert ads_cur["spend"] == 2100.0
        assert ads_cur["clicks"] == 350
        assert round(ads_cur["cpc"], 2) == 6.0
        assert round(ads_cur["drr_ads"], 2) == round(2100.0 / 16000.0 * 100.0, 2)
        assert ads_cur["drr_status"] == "above_target"

        by_q = {q["query"]: q for q in an["queries"]["items"]}
        assert "сливной кластер без корзин" in by_q
        assert by_q["сливной кластер без корзин"]["ads"]["spend"] == 450.0
        assert by_q["сливной кластер без корзин"]["priority"] == 1
        assert by_q["зипка"]["ads"]["orders"] == 3

        what_do = next(f["text"] for f in an["fields"] if f["key"] == "what_do")
        who_when = next(f["text"] for f in an["fields"] if f["key"] == "who_when")
        assert "сливной кластер без корзин" in what_do
        assert "Выгрузить собственную статистику РК" not in what_do
        assert "статистика РК" not in who_when

        # Проверка отказа при файле РК от чужого артикула.
        bad_csv = "Артикул WB;Ключевая фраза;Клики;Затраты\n999999999;тест;10;100\n".encode("utf-8")
        bad_res = tc.post(
            f"/api/reports/{rep_id}/ads/upload",
            files={"file": ("other.csv", bad_csv, "text/csv")},
        )
        assert bad_res.status_code == 422

        # Загрузка CSV статистики РК по ключевым фразам без листа кампаний.
        csv_ads = (
            "Ключевая фраза;Показы;Клики;Затраты;Корзина;Заказы;Заказов на сумму\n"
            "брюки вельветовые мужские;2000;100;800;12;5;20000\n"
            "Итого;2000;100;800;12;5;20000\n"
        ).encode("utf-8-sig")
        up_csv = tc.post(
            f"/api/reports/{rep_id}/ads/upload",
            files={"file": ("rk.csv", csv_ads, "text/csv")},
        )
        assert up_csv.status_code == 200
        assert up_csv.json()["ads_stats"]["cur"]["spend"] == 800.0

        # Синхронизация через wbToPostgre mock и последующая очистка.
        sync_res = tc.post(f"/api/reports/{rep_id}/ads/sync", json={"our_article_id": 900200009})
        assert sync_res.status_code == 200
        assert sync_res.json()["ads_stats"]["cur"]["spend"] == 2400.0
        an_sync = tc.get(f"/api/reports/{rep_id}/analysis").json()
        assert round(an_sync["ads"]["cur"]["drr_ads"], 1) == 6.0
        assert an_sync["ads"]["cur"]["drr_status"] == "within_target"

        assert tc.delete(f"/api/reports/{rep_id}/ads").status_code == 200
        an_cleared = tc.get(f"/api/reports/{rep_id}/analysis").json()
        assert an_cleared["ads"] is None


def test_extension_download_guide_route_and_repo_archive(client: TestClient):
    import zipfile

    from app.extension_bundle import (
        EXTENSION_ARCHIVE_NAME,
        EXTENSION_FILES,
        build_extension_zip,
    )

    # 1. Страница /guide доступна напрямую и содержит валидный JSON-конфиг скачивания расширения.
    import re

    r_guide = client.get("/guide", headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "ads.basework.test"})
    assert r_guide.status_code == 200
    assert 'data-tab="guide"' in r_guide.text
    assert f"/downloads/{EXTENSION_ARCHIVE_NAME}" in r_guide.text
    m_cfg = re.search(r'<script id="bwConfig" type="application/json">(.*?)</script>', r_guide.text)
    assert m_cfg is not None
    parsed_cfg = json.loads(m_cfg.group(1))
    assert parsed_cfg["path"] == "/guide"
    assert parsed_cfg["appOrigin"] == "https://ads.basework.test"
    assert parsed_cfg["extensionDownloadUrl"] == f"/downloads/{EXTENSION_ARCHIVE_NAME}"

    # 2. Скачивание с прокси-заголовками подставляет актуальный HTTPS origin в копию файлов внутри ZIP.
    r_zip = client.get(
        f"/downloads/{EXTENSION_ARCHIVE_NAME}",
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "ads.basework.test"},
    )
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"] == "application/zip"
    assert EXTENSION_ARCHIVE_NAME in r_zip.headers.get("content-disposition", "")

    with zipfile.ZipFile(BytesIO(r_zip.content), "r") as zf:
        assert tuple(zf.namelist()) == EXTENSION_FILES
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["manifest_version"] == 3
        bg_js = zf.read("background.js").decode("utf-8")
        popup_js = zf.read("popup.js").decode("utf-8")
        popup_html = zf.read("popup.html").decode("utf-8")
        assert 'serverUrl: "https://ads.basework.test"' in bg_js
        assert '"https://ads.basework.test"' in popup_js
        assert 'placeholder="https://ads.basework.test"' in popup_html
        assert "127.0.0.1:8000" not in bg_js

    # Исходники в extension/ на диске остаются нетронутыми для локальной разработки.
    assert 'serverUrl: "http://127.0.0.1:8000"' in (ROOT / "extension" / "background.js").read_text(encoding="utf-8")

    # 3. Для нестандартного HTTP-хоста в локальной сети manifest.json получает нужный host_permission.
    r_lan = client.get(
        f"/downloads/{EXTENSION_ARCHIVE_NAME}",
        headers={"X-Forwarded-Proto": "http", "X-Forwarded-Host": "192.168.10.25:8080"},
    )
    assert r_lan.status_code == 200
    with zipfile.ZipFile(BytesIO(r_lan.content), "r") as zf:
        lan_manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert "http://192.168.10.25:8080/*" in lan_manifest["host_permissions"]

    # 4. Некорректный заголовок X-Forwarded-Host не допускает инъекцию в JS и откатывается к безопасному origin.
    r_evil = client.get(
        f"/downloads/{EXTENSION_ARCHIVE_NAME}",
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": 'evil.test");alert(1);//'},
    )
    assert r_evil.status_code == 200
    with zipfile.ZipFile(BytesIO(r_evil.content), "r") as zf:
        evil_bg = zf.read("background.js").decode("utf-8")
        assert "alert(1)" not in evil_bg
        assert "evil.test" not in evil_bg

    # 5. Файл в репозитории downloads/basework-wb-compare-extension.zip существует и синхронизирован с extension/.
    repo_zip = ROOT / "downloads" / EXTENSION_ARCHIVE_NAME
    assert repo_zip.is_file()
    assert repo_zip.read_bytes() == build_extension_zip(ROOT / "extension")
