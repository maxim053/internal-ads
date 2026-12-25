"""Загрузка, парсинг и агрегация статистики рекламных кампаний WB (файлы РК и wbToPostgre)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, timedelta, timezone
from io import BytesIO, StringIO
from pathlib import Path
import re
from typing import Any
import zipfile

import httpx
from openpyxl import load_workbook

from app.parser import (
    MAX_UNPACKED_BYTES,
    _decode_csv_text,
    _detect_csv_delimiter,
    format_raw_and_number,
    unwrap_wb_archive,
)

MAX_SYNC_DAYS_PER_PERIOD = 31

_EXACT_ALIASES: dict[str, set[str]] = {
    "article": {"артикул wb", "nmid", "nm_id", "номенклатура", "артикул", "код wb"},
    "date": {"дата", "date", "dates", "день"},
    "campaign_id": {"id кампании", "advertid", "advert_id", "идентификатор компании", "идентификатор кампании", "id рк"},
    "campaign_name": {"кампания", "название кампании", "advert_name", "название рк", "рк"},
    "bid_type": {"bid_type", "тип ставки", "тип кампании", "вид рк"},
    "query": {"ключевая фраза", "поисковый запрос", "поисковый кластер", "кластер", "запрос", "фраза", "ключевое слово", "normquery", "поисковая фраза"},
    "views": {"показы", "views", "просмотры", "количество показов"},
    "clicks": {"клики", "clicks", "переходы", "переходы в карточку", "количество кликов"},
    "spend": {"затраты", "затраты, ₽", "затраты, руб", "затраты, руб.", "расход", "расход, ₽", "расход, руб", "расход, руб.", "сумма затрат", "sum", "потрачено", "расходы", "расходы, ₽", "расходы, руб."},
    "carts": {"корзина", "корзины", "добавления в корзину", "atbs", "положили в корзину", "добавлено в корзину", "в корзину"},
    "orders": {"заказы", "orders", "заказано товаров, шт.", "заказано товаров, шт", "заказано, шт", "заказы, шт", "количество заказов"},
    "orders_sum": {"заказов на сумму", "заказов на сумму, ₽", "заказов на сумму, руб.", "сумма заказов", "сумма заказов, ₽", "сумма заказов, руб.", "sum_price", "выручка", "заказано на сумму"},
}

_SUMMARY_PREFIXES = ("итого", "всего", "total")


def _norm_header(val: Any) -> str:
    return re.sub(r"\s+", " ", str(val or "").strip().lower().replace("ё", "е"))


def _map_columns(header: list[Any]) -> dict[str, int]:
    """Сопоставляет заголовки выгрузки РК со стандартными ключами полей."""
    mapping: dict[str, int] = {}
    normed = [_norm_header(h) for h in header]

    for idx, h in enumerate(normed):
        if not h:
            continue
        for field, aliases in _EXACT_ALIASES.items():
            if field not in mapping and h in aliases:
                mapping[field] = idx
                break

    # Резервное нечёткое сопоставление, не захватывающее процентные метрики и ставки.
    for idx, h in enumerate(normed):
        if not h or "%" in h or any(bad in h for bad in ("ctr", "cpc", "cpm", "cr", "дрр", "конверс")):
            continue
        if "article" not in mapping and ("артикул wb" in h or "номенклатур" in h):
            mapping["article"] = idx
        elif "query" not in mapping and ("ключев" in h or "кластер" in h or "поисков" in h):
            mapping["query"] = idx
        elif "orders_sum" not in mapping and ("заказов на сумму" in h or "сумма заказ" in h):
            mapping["orders_sum"] = idx
        elif "spend" not in mapping and ("затрат" in h or "расход" in h):
            mapping["spend"] = idx
        elif "carts" not in mapping and "корзин" in h:
            mapping["carts"] = idx
        elif "orders" not in mapping and "заказ" in h:
            mapping["orders"] = idx
        elif "views" not in mapping and "показ" in h:
            mapping["views"] = idx
        elif "clicks" not in mapping and ("клик" in h or "переход" in h):
            mapping["clicks"] = idx

    return mapping


def _parse_ads_date(val: Any) -> date | None:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val or "").strip()
    if not s:
        return None
    m_iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            return None
    m_ru = re.match(r"^(\d{2})\.(\d{2})\.(\d{2,4})", s)
    if m_ru:
        try:
            year = int(m_ru.group(3))
            if year < 100:
                year += 2000
            return date(year, int(m_ru.group(2)), int(m_ru.group(1)))
        except ValueError:
            return None
    return None


def _num_val(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    _, num = format_raw_and_number(val)
    return float(num) if num is not None else None


def _extract_table_rows(rows: list[list[Any]]) -> tuple[dict[str, int], list[dict[str, Any]]] | None:
    """Находит строку заголовка таблицы РК (обычно 1..25 строка) и извлекает нормализованные записи."""
    header_idx: int | None = None
    col_map: dict[str, int] = {}
    metric_keys = {"views", "clicks", "spend", "carts", "orders", "orders_sum"}

    for idx, row in enumerate(rows[:30]):
        candidate = _map_columns(row)
        has_metric = len(set(candidate) & metric_keys) >= 1
        has_enough = len(candidate) >= 2 and (len(set(candidate) & metric_keys) >= 2 or "query" in candidate or "campaign_id" in candidate)
        if has_metric and has_enough:
            header_idx = idx
            col_map = candidate
            break

    if header_idx is None:
        return None

    parsed: list[dict[str, Any]] = []
    for row in rows[header_idx + 1 :]:
        if not row or all(str(c if c is not None else "").strip() == "" for c in row):
            continue

        def get_c(key: str) -> Any:
            c_idx = col_map.get(key)
            return row[c_idx] if (c_idx is not None and c_idx < len(row)) else None

        first_txt = str(row[0] if row[0] is not None else "").strip().lower()
        q_txt = str(get_c("query") or "").strip()
        camp_name = str(get_c("campaign_name") or "").strip()
        camp_id = str(get_c("campaign_id") or "").strip()
        date_raw = get_c("date")
        d_txt = str(date_raw or "").strip().lower()

        if any(
            txt.startswith(_SUMMARY_PREFIXES)
            for txt in (first_txt, q_txt.lower(), camp_name.lower(), d_txt)
            if txt
        ):
            continue

        art_raw = str(get_c("article") or "").strip()
        art_digits = re.sub(r"\D+", "", art_raw)

        views = _num_val(get_c("views"))
        clicks = _num_val(get_c("clicks"))
        spend = _num_val(get_c("spend"))
        carts = _num_val(get_c("carts"))
        orders = _num_val(get_c("orders"))
        orders_sum = _num_val(get_c("orders_sum"))

        # Пропускаем декоративные подзаголовки без единого числа метрик.
        if all(v is None for v in (views, clicks, spend, carts, orders, orders_sum)):
            continue

        parsed.append({
            "article": art_digits,
            "date": _parse_ads_date(date_raw),
            "campaign_id": re.sub(r"\.0$", "", camp_id),
            "campaign_name": camp_name,
            "bid_type": str(get_c("bid_type") or "").strip(),
            "query": q_txt,
            "views": max(0, int(round(views or 0))),
            "clicks": max(0, int(round(clicks or 0))),
            "spend": round(max(0.0, float(spend or 0.0)), 2),
            "carts": max(0, int(round(carts or 0))),
            "orders": max(0, int(round(orders or 0))),
            "orders_sum": round(max(0.0, float(orders_sum)), 2) if orders_sum is not None else None,
        })

    return col_map, parsed


def _check_xlsx_zip_limit(data_bytes: bytes) -> None:
    try:
        with zipfile.ZipFile(BytesIO(data_bytes)) as zf:
            total_size = sum(info.file_size for info in zf.infolist())
            if total_size > MAX_UNPACKED_BYTES:
                raise ValueError("Файл XLSX слишком большой (превышен лимит 50 МБ после распаковки).")
    except zipfile.BadZipFile as exc:
        raise ValueError("Повреждённый XLSX-файл статистики РК.") from exc


def _aggregate_totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"views": 0, "clicks": 0, "spend": 0.0, "carts": 0, "orders": 0, "orders_sum": None}
    views = sum(r["views"] for r in rows)
    clicks = sum(r["clicks"] for r in rows)
    spend = round(sum(r["spend"] for r in rows), 2)
    carts = sum(r["carts"] for r in rows)
    orders = sum(r["orders"] for r in rows)
    sum_vals = [r["orders_sum"] for r in rows if r["orders_sum"] is not None]
    orders_sum = round(sum(sum_vals), 2) if sum_vals else None
    return {
        "views": views,
        "clicks": clicks,
        "spend": spend,
        "carts": carts,
        "orders": orders,
        "orders_sum": orders_sum,
    }


def _aggregate_campaigns(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for r in rows:
        cid = r.get("campaign_id") or r.get("campaign_name") or ""
        if not cid:
            continue
        entry = grouped.setdefault(cid, {
            "id": str(r.get("campaign_id") or cid),
            "name": r.get("campaign_name") or f"РК {cid}",
            "bid_type": r.get("bid_type") or "",
            "views": 0,
            "clicks": 0,
            "spend": 0.0,
            "carts": 0,
            "orders": 0,
            "orders_sum": None,
            "_has_sum": False,
        })
        if not entry["name"] and r.get("campaign_name"):
            entry["name"] = r["campaign_name"]
        if not entry["bid_type"] and r.get("bid_type"):
            entry["bid_type"] = r["bid_type"]
        entry["views"] += r["views"]
        entry["clicks"] += r["clicks"]
        entry["spend"] = round(entry["spend"] + r["spend"], 2)
        entry["carts"] += r["carts"]
        entry["orders"] += r["orders"]
        if r["orders_sum"] is not None:
            entry["orders_sum"] = round((entry["orders_sum"] or 0.0) + r["orders_sum"], 2)
            entry["_has_sum"] = True

    out = []
    for item in grouped.values():
        item.pop("_has_sum", None)
        out.append(item)
    out.sort(key=lambda x: (-x["spend"], -x["clicks"], x["id"]))
    return out


def _aggregate_queries(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for r in rows:
        q = (r.get("query") or "").strip()
        if not q:
            continue
        q_key = q.lower().replace("ё", "е")
        entry = grouped.setdefault(q_key, {
            "query": q,
            "views": 0,
            "clicks": 0,
            "spend": 0.0,
            "carts": 0,
            "orders": 0,
            "orders_sum": None,
        })
        entry["views"] += r["views"]
        entry["clicks"] += r["clicks"]
        entry["spend"] = round(entry["spend"] + r["spend"], 2)
        entry["carts"] += r["carts"]
        entry["orders"] += r["orders"]
        if r["orders_sum"] is not None:
            entry["orders_sum"] = round((entry["orders_sum"] or 0.0) + r["orders_sum"], 2)

    out = list(grouped.values())
    out.sort(key=lambda x: (-x["spend"], -x["clicks"], -x["orders"], x["query"]))
    return out[:250]


def _filter_rows_for_article(
    col_map: dict[str, int],
    rows: list[dict[str, Any]],
    our_article_id: str | None,
) -> tuple[list[dict[str, Any]], bool]:
    """Фильтрует строки по our_article_id, если в таблице есть колонка артикула WB."""
    if not rows or "article" not in col_map or not our_article_id:
        return rows, False
    with_art = [r for r in rows if len(r["article"]) >= 5]
    if not with_art:
        return rows, False
    matched = [r for r in with_art if r["article"] == str(our_article_id)]
    return matched, True


def _split_cur_prev(
    rows: list[dict[str, Any]],
    cur_start: date | None,
    cur_end: date | None,
    prev_start: date | None,
    prev_end: date | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    dated = [r for r in rows if r.get("date") is not None]
    if not dated or not (cur_start and cur_end):
        return rows, [], False

    cur_rows = [r for r in dated if cur_start <= r["date"] <= cur_end]
    prev_rows = [r for r in dated if prev_start and prev_end and prev_start <= r["date"] <= prev_end]
    if cur_rows:
        return cur_rows, prev_rows, False
    # Даты в файле не пересекаются с периодом отчёта — отдаём все строки с предупреждением о несовпадении дат.
    return rows, [], True


def parse_ads_stats_bytes(
    filename: str,
    data_bytes: bytes,
    *,
    our_article_id: str | None = None,
    cur_start: date | None = None,
    cur_end: date | None = None,
    prev_start: date | None = None,
    prev_end: date | None = None,
) -> dict[str, Any]:
    """Парсит CSV/XLSX/ZIP выгрузку статистики РК WB и агрегирует её под разбор карточки."""
    if not data_bytes:
        raise ValueError("Передан пустой файл статистики РК.")

    inner_name, inner_bytes = unwrap_wb_archive(filename or "ads_stats.csv", data_bytes)
    is_xlsx = inner_name.lower().endswith(".xlsx") or inner_bytes.startswith(b"PK\x03\x04")

    summary_rows: list[dict[str, Any]] = []
    query_rows: list[dict[str, Any]] = []
    had_article_filter_miss = False

    tables: list[list[list[Any]]] = []
    if is_xlsx:
        _check_xlsx_zip_limit(inner_bytes)
        wb = load_workbook(BytesIO(inner_bytes), data_only=True)
        try:
            for name in wb.sheetnames:
                tables.append([list(r) for r in wb[name].iter_rows(values_only=True)])
        finally:
            wb.close()
    else:
        text = _decode_csv_text(inner_bytes)
        delim = _detect_csv_delimiter(text)
        tables.append(list(csv.reader(StringIO(text), delimiter=delim)))

    for raw_rows in tables:
        extracted = _extract_table_rows(raw_rows)
        if not extracted:
            continue
        col_map, parsed_rows = extracted
        filtered_rows, checked_art = _filter_rows_for_article(col_map, parsed_rows, our_article_id)
        if checked_art and not filtered_rows:
            had_article_filter_miss = True
            continue
        if "query" in col_map and any(r.get("query") for r in filtered_rows):
            query_rows.extend(filtered_rows)
        else:
            summary_rows.extend(filtered_rows)

    if not summary_rows and not query_rows:
        if had_article_filter_miss and our_article_id:
            raise ValueError(f"В файле РК нет строк для артикула {our_article_id}.")
        raise ValueError("Не удалось распознать таблицу статистики РК (ожидаются Показы/Клики/Затраты/Заказы).")

    all_rows = summary_rows + query_rows
    all_dates = [r["date"] for r in all_rows if r.get("date") is not None]
    base_rows = summary_rows if summary_rows else query_rows

    cur_base, prev_base, base_mismatch = _split_cur_prev(base_rows, cur_start, cur_end, prev_start, prev_end)
    cur_queries, _, q_mismatch = _split_cur_prev(query_rows, cur_start, cur_end, prev_start, prev_end)

    return {
        "source": "file",
        "source_label": Path(inner_name).name or "Файл РК",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "period_mismatch": bool(base_mismatch or (query_rows and q_mismatch)),
        "data_period": {
            "start": min(all_dates).isoformat() if all_dates else None,
            "end": max(all_dates).isoformat() if all_dates else None,
        },
        "cur": _aggregate_totals(cur_base),
        "prev": _aggregate_totals(prev_base) if prev_base else None,
        "campaigns": _aggregate_campaigns(cur_base),
        "by_query": _aggregate_queries(cur_queries),
    }


def _iter_dates(start_d: date, end_d: date) -> list[date]:
    if end_d < start_d:
        return []
    days = min((end_d - start_d).days + 1, MAX_SYNC_DAYS_PER_PERIOD)
    return [start_d + timedelta(days=i) for i in range(days)]


def fetch_wb_ads_range(
    base_url: str,
    token: str,
    nm_id: int,
    cur_range: tuple[date, date],
    prev_range: tuple[date, date] | None = None,
) -> dict[str, Any]:
    """Загружает дневную статистику РК по товару из API wbToPostgre (/report_by_advert_budget)."""
    cur_dates = _iter_dates(cur_range[0], cur_range[1])
    prev_dates = _iter_dates(prev_range[0], prev_range[1]) if prev_range else []
    unique_dates = sorted(set(cur_dates + prev_dates))
    url = f"{base_url.rstrip('/')}/report_by_advert_budget"

    def fetch_day(day: date) -> tuple[date, list[dict[str, Any]]]:
        resp = httpx.get(
            url,
            params={"date_param": day.isoformat()},
            headers={"Authorization": f"Bearer {token}"},
            timeout=10.0,
        )
        resp.raise_for_status()
        raw = resp.json()
        rows = raw if isinstance(raw, list) else (raw.get("data") or raw.get("rows") or raw.get("items") or [])
        matched: list[dict[str, Any]] = []
        for row in rows:
            raw_nm = row.get("nmid") if row.get("nmid") is not None else row.get("nmId")
            if raw_nm is None or int(raw_nm) != int(nm_id):
                continue
            matched.append({
                "article": str(int(raw_nm)),
                "date": day,
                "campaign_id": str(row.get("advertid") or ""),
                "campaign_name": str(row.get("advert_name") or f"РК {row.get('advertid') or ''}").strip(),
                "bid_type": str(row.get("bid_type") or "").strip(),
                "query": "",
                "views": max(0, int(round(_num_val(row.get("Показы") if "Показы" in row else row.get("views")) or 0))),
                "clicks": max(0, int(round(_num_val(row.get("Клики") if "Клики" in row else row.get("clicks")) or 0))),
                "spend": round(max(0.0, float(_num_val(row.get("Затраты") if "Затраты" in row else row.get("sum")) or 0.0)), 2),
                "carts": max(0, int(round(_num_val(row.get("Корзина") if "Корзина" in row else row.get("atbs")) or 0))),
                "orders": max(0, int(round(_num_val(row.get("Заказы") if "Заказы" in row else row.get("orders")) or 0))),
                "orders_sum": (
                    round(max(0.0, float(v)), 2)
                    if (v := _num_val(row.get("Заказов на сумму") if "Заказов на сумму" in row else row.get("sum_price"))) is not None
                    else None
                ),
            })
        return day, matched

    by_day: dict[date, list[dict[str, Any]]] = {}
    if unique_dates:
        with ThreadPoolExecutor(max_workers=min(4, len(unique_dates))) as ex:
            for day, day_rows in ex.map(fetch_day, unique_dates):
                by_day[day] = day_rows

    cur_rows = [r for d in cur_dates for r in by_day.get(d, [])]
    prev_rows = [r for d in prev_dates for r in by_day.get(d, [])]
    all_dates = [r["date"] for r in (cur_rows + prev_rows)]

    return {
        "source": "wb_api",
        "source_label": "wbToPostgre (/report_by_advert_budget)",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "period_mismatch": False,
        "data_period": {
            "start": min(all_dates).isoformat() if all_dates else cur_range[0].isoformat(),
            "end": max(all_dates).isoformat() if all_dates else cur_range[1].isoformat(),
        },
        "cur": _aggregate_totals(cur_rows),
        "prev": _aggregate_totals(prev_rows) if prev_rows else None,
        "campaigns": _aggregate_campaigns(cur_rows),
        "by_query": [],
    }
