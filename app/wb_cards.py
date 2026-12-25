"""Обогащение карточек WB метаданными (фото, видео, описание, характеристики) с кэшем в PostgreSQL."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import urllib.request
from typing import Any, Callable

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

CONTENT_METRIC_SPECS = [
    ("Фотографий", lambda c: int(c.get("photo_count") or 0), lambda c: str(int(c.get("photo_count") or 0))),
    ("Видео", lambda c: 1 if c.get("has_video") else 0, lambda c: "Есть" if c.get("has_video") else "Нет"),
    ("Длина описания, симв.", lambda c: int(c.get("desc_len") or 0), lambda c: str(int(c.get("desc_len") or 0))),
    ("Заполнено характеристик", lambda c: len(c.get("options") or []), lambda c: str(len(c.get("options") or []))),
]


def _candidate_baskets(vol: int) -> list[int]:
    import math

    # Сублинейная оценка basket-хоста по vol попадает рядом с фактическим сервером WB (≈±3).
    approx = max(1, min(95, round(0.36 * math.sqrt(max(vol, 0))) + 2)) if vol > 1500 else max(1, min(30, vol // 150 + 1))
    return sorted(range(1, 96), key=lambda b: abs(b - approx))


def _probe_cover_signature(basket: str, vol: int, part: int, nm: int) -> str:
    """Читает ETag или размер/время изменения первого фото карточки WB для отслеживания смены обложки."""
    url = f"https://basket-{basket}.wbbasket.ru/vol{vol}/part{part}/{nm}/images/c246x328/1.webp"
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=1.2) as resp:
            etag = (resp.headers.get("ETag") or "").strip().strip('"').strip("'")
            if etag:
                return etag
            clen = (resp.headers.get("Content-Length") or "").strip()
            lmod = (resp.headers.get("Last-Modified") or "").strip()
            if clen or lmod:
                return f"{clen}:{lmod}"
    except Exception:
        return ""
    return ""


def fetch_wb_card_cdn(nm_id: str) -> dict[str, Any] | None:
    """Получает card.json с публичного WB basket CDN."""
    try:
        nm = int(nm_id)
    except ValueError:
        return None

    vol, part = nm // 100000, nm // 1000
    candidates = _candidate_baskets(vol)

    def probe(b: int):
        url = f"https://basket-{b:02d}.wbbasket.ru/vol{vol}/part{part}/{nm}/info/ru/card.json"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                return b, json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    # Проверяем волнами по 32; как только найдена рабочая корзина, отменяем остальные ожидания.
    from concurrent.futures import FIRST_COMPLETED, wait

    found = None
    for i in range(0, len(candidates), 32):
        chunk = candidates[i : i + 32]
        ex = ThreadPoolExecutor(max_workers=32)
        pending = {ex.submit(probe, b) for b in chunk}
        try:
            while pending:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for fut in done:
                    res = fut.result()
                    if res:
                        found = res
                        break
                if found:
                    break
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        if found:
            break

    if not found:
        return None

    b, raw = found
    basket_str = f"{b:02d}"
    media = raw.get("media") or {}
    photo_count = int(media.get("photo_count") or 0)
    options = []
    for opt in raw.get("options") or []:
        name = str(opt.get("name") or "").strip()
        value = str(opt.get("value") or "").strip()
        if name:
            options.append({"name": name, "value": value})

    cover_sig = _probe_cover_signature(basket_str, vol, part, nm) if photo_count > 0 else ""
    selling = raw.get("selling") or {}
    brand_name = str(selling.get("brand_name") or "").strip()
    raw_sid = selling.get("supplier_id")
    supplier_id = int(raw_sid) if raw_sid is not None and str(raw_sid).isdigit() else None
    supplier_name = _fetch_supplier_name(supplier_id) if supplier_id is not None else ""
    title_text = str(raw.get("imt_name") or raw.get("subj_name") or "").strip()
    description_text = str(raw.get("description") or "").strip()

    return {
        "basket": basket_str,
        "vol": vol,
        "part": part,
        "photo_count": photo_count,
        "has_video": bool(media.get("has_video")),
        "desc_len": len(description_text),
        "title_text": title_text,
        "description_text": description_text,
        "options": options,
        "cover_signature": cover_sig,
        "brand_name": brand_name,
        "supplier_id": supplier_id,
        "supplier_name": supplier_name,
    }


def _fetch_supplier_name(supplier_id: int) -> str:
    """Получает название юрлица/ИП продавца WB по supplier_id с публичного CDN."""
    url = f"https://static-basket-01.wbbasket.ru/vol0/data/supplier-by-id/{int(supplier_id)}.json"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return str(data.get("supplierName") or "").strip()
    except Exception:
        return ""


def load_or_fetch_cards(
    pool: ConnectionPool,
    article_ids: list[str],
    *,
    force_refresh: bool = False,
    stale_hours: int = 72,
    fetcher: Callable[[str], dict[str, Any] | None] | None = fetch_wb_card_cdn,
) -> dict[str, dict[str, Any]]:
    """Загружает карточки пакетом из PostgreSQL, добирает отсутствующие с WB CDN и сохраняет обратно."""
    nm_ints = [int(a) for a in article_ids if str(a).isdigit()]
    if not nm_ints:
        return {}

    cards: dict[str, dict[str, Any]] = {}
    fresh_ids: set[str] = set()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=stale_hours)

    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select nm_id, basket, vol, part, photo_count, has_video, desc_len, options_json,
                  cover_signature, brand_name, supplier_id, supplier_name, title_text, description_text, fetched_at
                from public.wb_card_cache
                where nm_id = any(%s)
                """,
                (nm_ints,),
            )
            for row in cur.fetchall():
                key = str(row["nm_id"])
                cards[key] = {
                    "basket": row["basket"],
                    "vol": row["vol"],
                    "part": row["part"],
                    "photo_count": row["photo_count"],
                    "has_video": row["has_video"],
                    "desc_len": row["desc_len"],
                    "title_text": row.get("title_text") or "",
                    "description_text": row.get("description_text") or "",
                    "options": row["options_json"] or [],
                    "cover_signature": row.get("cover_signature") or "",
                    "brand_name": row.get("brand_name") or "",
                    "supplier_id": row.get("supplier_id"),
                    "supplier_name": row.get("supplier_name") or "",
                }
                desc_incomplete = int(row.get("desc_len") or 0) > 0 and not (row.get("description_text") or "").strip()
                if not force_refresh and row["fetched_at"] and row["fetched_at"] >= cutoff and not desc_incomplete:
                    fresh_ids.add(key)

    to_fetch = [str(nm) for nm in nm_ints if force_refresh or str(nm) not in fresh_ids]
    fetched_rows: list[tuple] = []
    if to_fetch and fetcher is not None:
        with ThreadPoolExecutor(max_workers=min(8, len(to_fetch))) as ex:
            results = list(ex.map(fetcher, to_fetch))
        for nm_str, card in zip(to_fetch, results):
            if card:
                cards[nm_str] = card
                raw_sid = card.get("supplier_id")
                sid = int(raw_sid) if raw_sid is not None and str(raw_sid).isdigit() else None
                fetched_rows.append((
                    int(nm_str),
                    card["basket"],
                    int(card["vol"]),
                    int(card["part"]),
                    int(card["photo_count"]),
                    bool(card["has_video"]),
                    int(card["desc_len"]),
                    Jsonb(card["options"]),
                    str(card.get("cover_signature") or ""),
                    str(card.get("brand_name") or ""),
                    sid,
                    str(card.get("supplier_name") or ""),
                    str(card.get("title_text") or ""),
                    str(card.get("description_text") or ""),
                ))

    if fetched_rows:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    insert into public.wb_card_cache
                      (nm_id, basket, vol, part, photo_count, has_video, desc_len, options_json,
                       cover_signature, brand_name, supplier_id, supplier_name, title_text, description_text, fetched_at, updated_at)
                    values
                      (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), now())
                    on conflict (nm_id) do update set
                      basket = excluded.basket,
                      vol = excluded.vol,
                      part = excluded.part,
                      photo_count = excluded.photo_count,
                      has_video = excluded.has_video,
                      desc_len = excluded.desc_len,
                      options_json = excluded.options_json,
                      cover_signature = case when excluded.cover_signature <> '' then excluded.cover_signature else wb_card_cache.cover_signature end,
                      brand_name = case when excluded.brand_name <> '' then excluded.brand_name else wb_card_cache.brand_name end,
                      supplier_id = coalesce(excluded.supplier_id, wb_card_cache.supplier_id),
                      supplier_name = case when excluded.supplier_name <> '' then excluded.supplier_name else wb_card_cache.supplier_name end,
                      title_text = case when excluded.title_text <> '' then excluded.title_text else wb_card_cache.title_text end,
                      description_text = case when (excluded.desc_len > 0 or excluded.description_text <> '') then excluded.description_text else wb_card_cache.description_text end,
                      fetched_at = now(),
                      updated_at = now()
                    """,
                    fetched_rows,
                )
            conn.commit()

    # Если старый кэш уже содержит supplier_id без supplier_name, добираем название продавца без сброса кэша.
    if fetcher is fetch_wb_card_cdn:
        missing_sids = sorted({
            int(card["supplier_id"])
            for card in cards.values()
            if card.get("supplier_id") is not None and not (card.get("supplier_name") or "").strip()
        })
        if missing_sids:
            with ThreadPoolExecutor(max_workers=min(8, len(missing_sids))) as ex:
                sup_names = list(ex.map(_fetch_supplier_name, missing_sids))
            sid_to_name = {sid: name for sid, name in zip(missing_sids, sup_names) if name}
            if sid_to_name:
                for card in cards.values():
                    sid = card.get("supplier_id")
                    if sid is not None and int(sid) in sid_to_name and not (card.get("supplier_name") or "").strip():
                        card["supplier_name"] = sid_to_name[int(sid)]
                with pool.connection() as conn:
                    with conn.cursor() as cur:
                        cur.executemany(
                            "update public.wb_card_cache set supplier_name = %s, updated_at = now() where supplier_id = %s and supplier_name = ''",
                            [(name, sid) for sid, name in sid_to_name.items()],
                        )
                    conn.commit()

    return cards


def inject_card_metrics(articles: list[dict[str, Any]], metrics: list[dict[str, Any]], cards: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Обновляет или добавляет строки контента (фото, видео, описание, характеристики) в список метрик."""
    if not cards:
        return metrics

    spec_names = {name for name, _, _ in CONTENT_METRIC_SPECS}
    base_metrics = [m for m in metrics if m.get("name") not in spec_names]

    extra: list[dict[str, Any]] = []
    for m_name, val_fn, raw_fn in CONTENT_METRIC_SPECS:
        cur, cur_raw = {}, {}
        for a in articles:
            aid = a["id"]
            c = cards.get(aid)
            cur[aid] = val_fn(c) if c else None
            cur_raw[aid] = raw_fn(c) if c else "—"
        extra.append({
            "name": m_name,
            "cur": cur,
            "prev": {},
            "cur_raw": cur_raw,
            "prev_raw": {},
        })
    return extra + base_metrics
