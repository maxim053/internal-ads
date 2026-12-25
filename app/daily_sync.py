"""Ежедневные автоснимки карточек WB (контент с wbbasket.ru + воронка из wbToPostgre)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable

import httpx
from psycopg_pool import ConnectionPool

from app.config import Settings
from app.wb_cards import fetch_wb_card_cdn, load_or_fetch_cards


def _to_json_safe(val: Any) -> Any:
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (date, datetime)):
        return val.isoformat()
    return val


def _to_int_or_none(val: Any) -> int | None:
    if val is None or val == "":
        return None
    return int(round(float(val)))


def _to_num_or_none(val: Any) -> float | None:
    if val is None or val == "":
        return None
    return round(float(val), 2)


def collect_tracked_articles(pool: ConnectionPool) -> list[dict[str, Any]]:
    """Собирает уникальные отслеживаемые артикулы из активных пресетов и сохранённых отчётов."""
    tracked: dict[int, dict[str, Any]] = {}

    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select distinct on (nm_id)
                  nm_id,
                  brand,
                  exists (
                    select 1
                    from public.compare_report_articles our_chk
                    where our_chk.nm_id = a.nm_id and our_chk.is_our
                  ) as any_our
                from public.compare_report_articles a
                order by nm_id, report_date desc, report_id desc
                """
            )
            for row in cur.fetchall():
                nm_id = int(row["nm_id"])
                tracked[nm_id] = {
                    "nm_id": nm_id,
                    "brand": row["brand"] or "",
                    "is_our": bool(row["any_our"]),
                }

            cur.execute(
                """
                select our_article_id, competitor_ids
                from public.compare_presets
                where auto_track_daily = true
                """
            )
            for row in cur.fetchall():
                our_id = int(row["our_article_id"])
                item = tracked.setdefault(our_id, {"nm_id": our_id, "brand": "", "is_our": False})
                item["is_our"] = True
                for cid in row.get("competitor_ids") or []:
                    cnum = int(cid)
                    if cnum > 0:
                        tracked.setdefault(cnum, {"nm_id": cnum, "brand": "", "is_our": False})

    return sorted(tracked.values(), key=lambda x: (0 if x["is_our"] else 1, x["nm_id"]))


def fetch_wb_funnel_day(base_url: str, token: str, target_date: date) -> dict[int, dict[str, Any]]:
    """Запрашивает дневную воронку по собственным товарам из API wbToPostgre (/report_by_funnel)."""
    url = f"{base_url.rstrip('/')}/report_by_funnel"
    resp = httpx.get(
        url,
        params={"date_param": target_date.isoformat()},
        headers={"Authorization": f"Bearer {token}"},
        timeout=10.0,
    )
    resp.raise_for_status()
    raw = resp.json()
    rows = raw if isinstance(raw, list) else (raw.get("data") or raw.get("rows") or raw.get("items") or [])
    by_nm: dict[int, dict[str, Any]] = {}
    for row in rows:
        nm_raw = row.get("nmid") if row.get("nmid") is not None else row.get("nmId")
        if nm_raw is None:
            continue
        nm_id = int(nm_raw)
        by_nm[nm_id] = row
    return by_nm


def run_daily_sync(
    pool: ConnectionPool,
    *,
    settings: Settings,
    target_date: date | None = None,
    article_ids: list[int] | None = None,
    card_fetcher: Callable[[str], dict[str, Any] | None] | None = fetch_wb_card_cdn,
    funnel_fetcher: Callable[[date], dict[int, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Снимает и сохраняет в daily_article_snapshots контент конкурентов и дневную воронку."""
    sync_date = target_date or date.today()
    known = {item["nm_id"]: item for item in collect_tracked_articles(pool)}

    if article_ids is not None:
        tracked = []
        seen: set[int] = set()
        for raw_id in article_ids:
            nm_id = int(raw_id)
            if nm_id <= 0 or nm_id in seen:
                continue
            seen.add(nm_id)
            tracked.append(known.get(nm_id) or {"nm_id": nm_id, "brand": "", "is_our": False})
    else:
        tracked = list(known.values())

    if not tracked:
        return {
            "date": sync_date.isoformat(),
            "synced_articles": 0,
            "cdn_updated": 0,
            "funnel_updated": 0,
            "cover_changes": 0,
        }

    nm_list = [item["nm_id"] for item in tracked]
    cards = load_or_fetch_cards(
        pool,
        [str(nm) for nm in nm_list],
        force_refresh=True,
        fetcher=card_fetcher,
    )

    funnel_by_nm: dict[int, dict[str, Any]] = {}
    if funnel_fetcher is not None:
        funnel_by_nm = funnel_fetcher(sync_date)
    elif settings.wb_api_base_url and settings.wb_api_token:
        funnel_by_nm = fetch_wb_funnel_day(settings.wb_api_base_url, settings.wb_api_token, sync_date)

    # Одним запросом берём предыдущий снимок по каждому артикулу для расчёта дельт.
    prev_by_nm: dict[int, dict[str, Any]] = {}
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select distinct on (nm_id)
                  nm_id, cover_signature, desc_len, specs_filled
                from public.daily_article_snapshots
                where nm_id = any(%s) and metric_date < %s
                order by nm_id, metric_date desc
                """,
                (nm_list, sync_date),
            )
            for row in cur.fetchall():
                prev_by_nm[int(row["nm_id"])] = row

    upsert_rows: list[tuple] = []
    cdn_updated = 0
    funnel_updated = 0
    cover_changes = 0

    for item in tracked:
        nm_id = item["nm_id"]
        card = cards.get(str(nm_id))
        funnel = funnel_by_nm.get(nm_id)
        prev = prev_by_nm.get(nm_id)

        sources: list[str] = []
        photo_count = None
        has_video = None
        desc_len = None
        specs_filled = None
        cover_sig = None
        cover_changed = False
        desc_delta = None
        specs_delta = None

        if card:
            cdn_updated += 1
            sources.append("wbbasket")
            photo_count = int(card.get("photo_count") or 0)
            has_video = bool(card.get("has_video"))
            desc_len = int(card.get("desc_len") or 0)
            specs_filled = len(card.get("options") or [])
            cover_sig = str(card.get("cover_signature") or "")
            if prev:
                prev_sig = str(prev.get("cover_signature") or "")
                if prev_sig and cover_sig and prev_sig != cover_sig:
                    cover_changed = True
                    cover_changes += 1
                if prev.get("desc_len") is not None:
                    desc_delta = desc_len - int(prev["desc_len"])
                if prev.get("specs_filled") is not None:
                    specs_delta = specs_filled - int(prev["specs_filled"])

        price_avg = clicks = carts = cr_cart = orders = cr_order = buyouts = buyout_pct = cancels = wb_stock = own_stock = None
        brand = item["brand"]
        if funnel:
            funnel_updated += 1
            sources.append("wbToPostgre")
            brand = brand or str(funnel.get("brandname") or funnel.get("brandName") or "")
            price_avg = _to_num_or_none(funnel.get("avg_price_rub"))
            clicks = _to_int_or_none(funnel.get("open_card_count"))
            carts = _to_int_or_none(funnel.get("add_to_cart_count"))
            cr_cart = _to_num_or_none(funnel.get("add_to_cart_conversion"))
            orders = _to_int_or_none(funnel.get("orders_count"))
            cr_order = _to_num_or_none(funnel.get("cart_to_order_conversion"))
            buyouts = _to_int_or_none(funnel.get("buyouts_count"))
            buyout_pct = _to_num_or_none(funnel.get("buyouts_percent"))
            cancels = _to_int_or_none(funnel.get("cancel_count"))
            wb_stock = _to_int_or_none(funnel.get("stocks_wb"))
            own_stock = _to_int_or_none(funnel.get("stocks_mp"))

        if not sources:
            continue

        upsert_rows.append((
            nm_id,
            sync_date,
            brand,
            bool(item["is_our"]),
            photo_count,
            has_video,
            desc_len,
            specs_filled,
            cover_sig,
            cover_changed,
            desc_delta,
            specs_delta,
            price_avg,
            clicks,
            carts,
            cr_cart,
            orders,
            cr_order,
            buyouts,
            buyout_pct,
            cancels,
            wb_stock,
            own_stock,
            sources,
        ))

    if upsert_rows:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    insert into public.daily_article_snapshots (
                      nm_id, metric_date, brand, is_our,
                      photo_count, has_video, desc_len, specs_filled,
                      cover_signature, cover_changed, desc_delta, specs_delta,
                      price_avg, clicks, carts, cr_cart, orders, cr_order,
                      buyouts, buyout_pct, cancels, wb_stock_total, own_stock_total,
                      sources, updated_at
                    ) values (
                      %s, %s, %s, %s,
                      %s, %s, %s, %s,
                      %s, %s, %s, %s,
                      %s, %s, %s, %s, %s, %s,
                      %s, %s, %s, %s, %s,
                      %s, now()
                    )
                    on conflict (nm_id, metric_date) do update set
                      brand = case when excluded.brand <> '' then excluded.brand else daily_article_snapshots.brand end,
                      is_our = daily_article_snapshots.is_our or excluded.is_our,
                      photo_count = coalesce(excluded.photo_count, daily_article_snapshots.photo_count),
                      has_video = coalesce(excluded.has_video, daily_article_snapshots.has_video),
                      desc_len = coalesce(excluded.desc_len, daily_article_snapshots.desc_len),
                      specs_filled = coalesce(excluded.specs_filled, daily_article_snapshots.specs_filled),
                      cover_signature = case when excluded.cover_signature is not null and excluded.cover_signature <> '' then excluded.cover_signature else daily_article_snapshots.cover_signature end,
                      cover_changed = daily_article_snapshots.cover_changed or excluded.cover_changed,
                      desc_delta = coalesce(excluded.desc_delta, daily_article_snapshots.desc_delta),
                      specs_delta = coalesce(excluded.specs_delta, daily_article_snapshots.specs_delta),
                      price_avg = coalesce(excluded.price_avg, daily_article_snapshots.price_avg),
                      clicks = coalesce(excluded.clicks, daily_article_snapshots.clicks),
                      carts = coalesce(excluded.carts, daily_article_snapshots.carts),
                      cr_cart = coalesce(excluded.cr_cart, daily_article_snapshots.cr_cart),
                      orders = coalesce(excluded.orders, daily_article_snapshots.orders),
                      cr_order = coalesce(excluded.cr_order, daily_article_snapshots.cr_order),
                      buyouts = coalesce(excluded.buyouts, daily_article_snapshots.buyouts),
                      buyout_pct = coalesce(excluded.buyout_pct, daily_article_snapshots.buyout_pct),
                      cancels = coalesce(excluded.cancels, daily_article_snapshots.cancels),
                      wb_stock_total = coalesce(excluded.wb_stock_total, daily_article_snapshots.wb_stock_total),
                      own_stock_total = coalesce(excluded.own_stock_total, daily_article_snapshots.own_stock_total),
                      sources = coalesce(
                        (
                          select array_agg(distinct s order by s)
                          from unnest(daily_article_snapshots.sources || excluded.sources) as s
                          where s is not null and s <> ''
                        ),
                        '{}'::text[]
                      ),
                      updated_at = now()
                    """,
                    upsert_rows,
                )
            conn.commit()

    return {
        "date": sync_date.isoformat(),
        "synced_articles": len(upsert_rows),
        "cdn_updated": cdn_updated,
        "funnel_updated": funnel_updated,
        "cover_changes": cover_changes,
    }


def list_daily_snapshots(
    pool: ConnectionPool,
    *,
    article_ids: list[int] | None = None,
    limit_days: int = 90,
) -> list[dict[str, Any]]:
    """Возвращает ежедневные автоснимки по артикулам в хронологическом порядке."""
    clauses = ["metric_date >= current_date - (%s::int)"]
    params: list[Any] = [int(limit_days)]
    if article_ids:
        clauses.append("nm_id = any(%s)")
        params.append(article_ids)

    sql = f"""
        select
          id, nm_id, metric_date, brand, is_our,
          photo_count, has_video, desc_len, specs_filled,
          cover_signature, cover_changed, desc_delta, specs_delta,
          price_avg, clicks, carts, cr_cart, orders, cr_order,
          buyouts, buyout_pct, cancels, wb_stock_total, own_stock_total,
          sources, updated_at
        from public.daily_article_snapshots
        where {' and '.join(clauses)}
        order by metric_date asc, is_our desc, nm_id asc
    """
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = []
            for row in cur.fetchall():
                cleaned = {k: _to_json_safe(v) for k, v in row.items()}
                cleaned["article"] = str(cleaned["nm_id"])
                rows.append(cleaned)
    return rows
