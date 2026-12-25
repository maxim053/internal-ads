"""Репозиторий отчётов сравнения карточек WB в PostgreSQL."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import re
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

METRIC_COLUMN_MAP = {
    "Минимальная цена со скидкой (по размерам), ₽": ("price_min", float),
    "Максимальная цена со скидкой (по размерам), ₽": ("price_max", float),
    "Медианная цена покупателя, ₽": ("price_median", float),
    "Рейтинг карточки": ("card_rating", float),
    "Рейтинг по отзывам": ("review_rating", float),
    "Количество отзывов": ("reviews_count", int),
    "Средняя позиция": ("avg_position", float),
    "Среднее время доставки": ("delivery_hours", float),
    "Показы": ("impressions", int),
    "Переходы в карточку, шт": ("clicks", int),
    "CTR": ("ctr", float),
    "Добавления в корзину, шт": ("carts", int),
    "Конверсия в корзину, %": ("cr_cart", float),
    "Заказы, шт": ("orders", int),
    "Конверсия в заказ, %": ("cr_order", float),
    "Выкупы, шт": ("buyouts", int),
    "Процент выкупа": ("buyout_pct", float),
    "Отмены, шт": ("cancels", int),
    "Фотографий": ("photo_count", int),
    "Видео": ("has_video", bool),
    "Длина описания, симв.": ("desc_len", int),
    "Заполнено характеристик": ("specs_filled", int),
}


def normalize_review_context(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Нормализует паспорт контекста и правок разбора карточки."""
    src = raw if isinstance(raw, dict) else {}

    def _clean_str(val: Any, limit: int) -> str:
        return str(val or "").strip()[:limit]

    def _clean_date_iso(val: Any) -> str:
        s = str(val or "").strip()
        if not s:
            return ""
        try:
            return date.fromisoformat(s).isoformat()
        except ValueError:
            return ""

    role_profile = str(src.get("role_profile") or "content_ads").strip()
    if role_profile not in ("content_ads", "full_owner"):
        role_profile = "content_ads"

    analysis_mode = str(src.get("analysis_mode") or "auto").strip()
    if analysis_mode not in ("auto", "point_a", "point_ab"):
        analysis_mode = "auto"

    raw_base = src.get("baseline_report_id")
    baseline_report_id: int | None = None
    if raw_base is not None and str(raw_base).strip().isdigit():
        bid = int(str(raw_base).strip())
        if bid > 0:
            baseline_report_id = bid

    benchmark_mode = _clean_str(src.get("benchmark_mode") or "peer_avg", 32) or "peer_avg"
    if benchmark_mode != "peer_avg" and not benchmark_mode.isdigit():
        benchmark_mode = "peer_avg"

    wallet_price_our: float | None = None
    raw_wp = src.get("wallet_price_our")
    if raw_wp is not None and str(raw_wp).strip() != "":
        try:
            wp = round(float(str(raw_wp).replace(",", ".").strip()), 2)
            if wp > 0:
                wallet_price_our = wp
        except ValueError:
            wallet_price_our = None

    target_drr_pct: float | None = None
    raw_drr = src.get("target_drr_pct")
    if raw_drr is not None and str(raw_drr).strip() != "":
        try:
            drr = round(float(str(raw_drr).replace(",", ".").strip()), 2)
            if 0 < drr <= 100:
                target_drr_pct = drr
        except ValueError:
            target_drr_pct = None

    raw_excluded = src.get("excluded_queries") or []
    excluded_queries: list[str] = []
    seen_q: set[str] = set()
    if isinstance(raw_excluded, list):
        for q in raw_excluded:
            qs = str(q or "").strip().lower()
            if qs and qs not in seen_q:
                seen_q.add(qs)
                excluded_queries.append(qs)

    return {
        "owner": _clean_str(src.get("owner"), 120),
        "role_profile": role_profile,
        "analysis_mode": analysis_mode,
        "baseline_report_id": baseline_report_id,
        "benchmark_mode": benchmark_mode,
        "changes_summary": _clean_str(src.get("changes_summary"), 2000),
        "changes_date": _clean_date_iso(src.get("changes_date")),
        "next_check_date": _clean_date_iso(src.get("next_check_date")),
        "photo_confirmed_ok": bool(src.get("photo_confirmed_ok")),
        "wallet_price_our": wallet_price_our,
        "target_drr_pct": target_drr_pct,
        "excluded_queries": excluded_queries,
    }


def _fetch_article_profile_cur(cur, nm_id: int) -> dict[str, Any]:
    """Читает сохранённый профиль артикула, либо подхватывает настройки из последнего отчёта этого SKU."""
    cur.execute(
        """
        select nm_id, owner, role_profile, photo_confirmed_ok, target_drr_pct, excluded_queries, updated_at
        from public.article_review_profiles
        where nm_id = %s
        """,
        (int(nm_id),),
    )
    row = cur.fetchone()
    if row:
        norm = normalize_review_context(_clean_row(row))
        return {
            "owner": norm["owner"],
            "role_profile": norm["role_profile"],
            "photo_confirmed_ok": norm["photo_confirmed_ok"],
            "target_drr_pct": norm["target_drr_pct"],
            "excluded_queries": norm["excluded_queries"],
        }

    cur.execute(
        """
        select review_context
        from public.compare_reports
        where our_article_id = %s and review_context <> '{}'::jsonb
        order by report_date desc, id desc
        limit 1
        """,
        (int(nm_id),),
    )
    rep_row = cur.fetchone()
    if rep_row and isinstance(rep_row.get("review_context"), dict) and rep_row["review_context"]:
        norm = normalize_review_context(rep_row["review_context"])
        return {
            "owner": norm["owner"],
            "role_profile": norm["role_profile"],
            "photo_confirmed_ok": norm["photo_confirmed_ok"],
            "target_drr_pct": norm["target_drr_pct"],
            "excluded_queries": norm["excluded_queries"],
        }
    return {}


def get_article_review_profile(pool: ConnectionPool, nm_id: int) -> dict[str, Any]:
    """Возвращает долгосрочный профиль разбора карточки по nm_id."""
    if nm_id <= 0:
        return {}
    with pool.connection() as conn:
        with conn.cursor() as cur:
            return _fetch_article_profile_cur(cur, int(nm_id))


def upsert_article_review_profile(cur, nm_id: int, norm_ctx: dict[str, Any]) -> None:
    """Обновляет долгосрочный профиль артикула (ответственный, профиль, ДРР, фото, исключения)."""
    if nm_id <= 0:
        return
    cur.execute(
        """
        insert into public.article_review_profiles (
          nm_id, owner, role_profile, photo_confirmed_ok, target_drr_pct, excluded_queries, updated_at
        ) values (%s, %s, %s, %s, %s, %s, now())
        on conflict (nm_id) do update set
          owner = excluded.owner,
          role_profile = excluded.role_profile,
          photo_confirmed_ok = excluded.photo_confirmed_ok,
          target_drr_pct = excluded.target_drr_pct,
          excluded_queries = excluded.excluded_queries,
          updated_at = now()
        """,
        (
            int(nm_id),
            norm_ctx["owner"],
            norm_ctx["role_profile"],
            bool(norm_ctx["photo_confirmed_ok"]),
            norm_ctx["target_drr_pct"],
            Jsonb(norm_ctx["excluded_queries"]),
        ),
    )


def merge_context_with_profile(
    report_ctx: dict[str, Any] | None,
    profile: dict[str, Any] | None,
) -> dict[str, Any]:
    """Подставляет долгосрочный профиль SKU только в пустые/незаданные поля контекста отчёта."""
    raw = report_ctx if isinstance(report_ctx, dict) else {}
    norm_rep = normalize_review_context(raw)
    if not profile:
        return norm_rep
    norm_prof = normalize_review_context(profile)

    merged = dict(norm_rep)
    if not merged["owner"] and norm_prof["owner"]:
        merged["owner"] = norm_prof["owner"]
    if merged["target_drr_pct"] is None and norm_prof["target_drr_pct"] is not None:
        merged["target_drr_pct"] = norm_prof["target_drr_pct"]
    if "photo_confirmed_ok" not in raw:
        merged["photo_confirmed_ok"] = norm_prof["photo_confirmed_ok"]
    if "role_profile" not in raw:
        merged["role_profile"] = norm_prof["role_profile"]
    if "excluded_queries" not in raw:
        merged["excluded_queries"] = list(norm_prof["excluded_queries"])
    return merged


def _to_json_safe(val: Any) -> Any:
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (date, datetime)):
        return val.isoformat()
    return val


def _clean_row(row: dict[str, Any]) -> dict[str, Any]:
    return {k: _to_json_safe(v) for k, v in row.items()}


def _cast_metric_val(val: Any, typ: type) -> Any:
    if val is None:
        return None
    if typ is bool:
        return bool(val == 1 or val is True)
    if typ is int:
        return int(round(float(val)))
    return round(float(val), 2)


def _resolve_period_dates(payload: dict[str, Any]) -> tuple[date | None, date | None, date]:
    meta = payload.get("meta") or {}
    period_start = date.fromisoformat(meta["period_start"]) if meta.get("period_start") else None
    period_end = date.fromisoformat(meta["period_end"]) if meta.get("period_end") else None
    report_date = period_end or period_start or date.today()
    return period_start, period_end, report_date


def _extract_article_rows(
    report_id: int,
    payload: dict[str, Any],
    our_article_id: int,
    *,
    report_date: date,
    period_start: date | None,
    period_end: date | None,
) -> list[tuple]:
    articles = payload.get("articles") or []
    metrics = payload.get("metrics") or []
    warehouses = payload.get("warehouses") or []

    wh_agg: dict[str, dict[str, float]] = {}
    for w in warehouses:
        aid = str(w.get("article") or "")
        if not aid:
            continue
        agg = wh_agg.setdefault(aid, {"wb": 0.0, "own": 0.0, "avg_day": 0.0})
        stock = float(w.get("stock") or 0)
        if w.get("warehouse") == "Свой склад":
            agg["own"] += stock
        else:
            agg["wb"] += stock
        agg["avg_day"] += float(w.get("avg_day") or 0)

    by_art_metrics: dict[str, dict[str, Any]] = {}
    all_numeric_metrics: dict[str, dict[str, Any]] = {}
    for m in metrics:
        m_name = m.get("name") or ""
        cur = m.get("cur") or {}
        mapped = METRIC_COLUMN_MAP.get(m_name)
        for aid, raw_val in cur.items():
            if raw_val is not None:
                all_numeric_metrics.setdefault(aid, {})[m_name] = raw_val
            if mapped:
                col_name, typ = mapped
                by_art_metrics.setdefault(aid, {})[col_name] = _cast_metric_val(raw_val, typ)

    rows: list[tuple] = []
    for pos, a in enumerate(articles):
        aid = str(a["id"])
        nm_id = int(aid)
        mvals = by_art_metrics.get(aid, {})
        wh = wh_agg.get(aid, {})
        wb_stock = int(round(wh["wb"])) if aid in wh_agg else None
        own_stock = int(round(wh["own"])) if aid in wh_agg else None
        avg_day = round(wh["avg_day"], 2) if aid in wh_agg else None

        rows.append((
            report_id,
            nm_id,
            report_date,
            period_start,
            period_end,
            pos,
            nm_id == our_article_id,
            a.get("brand") or "",
            a.get("name") or "",
            a.get("subject") or "",
            a.get("category") or "",
            a.get("promo") or "",
            a.get("created") or "",
            mvals.get("price_min"),
            mvals.get("price_max"),
            mvals.get("price_median"),
            mvals.get("card_rating"),
            mvals.get("review_rating"),
            mvals.get("reviews_count"),
            mvals.get("avg_position"),
            mvals.get("delivery_hours"),
            mvals.get("impressions"),
            mvals.get("clicks"),
            mvals.get("ctr"),
            mvals.get("carts"),
            mvals.get("cr_cart"),
            mvals.get("orders"),
            mvals.get("cr_order"),
            mvals.get("buyouts"),
            mvals.get("buyout_pct"),
            mvals.get("cancels"),
            mvals.get("photo_count"),
            mvals.get("has_video"),
            mvals.get("desc_len"),
            mvals.get("specs_filled"),
            wb_stock,
            own_stock,
            avg_day,
            Jsonb(all_numeric_metrics.get(aid, {})),
        ))
    return rows


def _replace_report_articles(
    cur,
    report_id: int,
    payload: dict[str, Any],
    our_article_id: int,
    *,
    report_date: date | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
) -> None:
    p_start, p_end, r_date = _resolve_period_dates(payload)
    r_date = report_date or r_date
    p_start = period_start if period_start is not None else p_start
    p_end = period_end if period_end is not None else p_end

    cur.execute("delete from public.compare_report_articles where report_id = %s", (report_id,))
    rows = _extract_article_rows(
        report_id,
        payload,
        our_article_id,
        report_date=r_date,
        period_start=p_start,
        period_end=p_end,
    )
    if rows:
        cur.executemany(
            """
            insert into public.compare_report_articles (
              report_id, nm_id, report_date, period_start, period_end,
              position_order, is_our, brand, name, subject, category,
              promo, card_created_label, price_min, price_max, price_median,
              card_rating, review_rating, reviews_count, avg_position, delivery_hours,
              impressions, clicks, ctr, carts, cr_cart, orders, cr_order,
              buyouts, buyout_pct, cancels, photo_count, has_video, desc_len, specs_filled,
              wb_stock_total, own_stock_total, avg_daily_orders, metrics_json
            ) values (
              %s, %s, %s, %s, %s,
              %s, %s, %s, %s, %s, %s,
              %s, %s, %s, %s, %s,
              %s, %s, %s, %s, %s,
              %s, %s, %s, %s, %s, %s, %s,
              %s, %s, %s, %s, %s, %s, %s,
              %s, %s, %s, %s
            )
            """,
            rows,
        )


def _auto_report_title(brand_or_id: str, articles_count: int, period_label: str, filename: str) -> str:
    label = (brand_or_id or "WB").strip()
    if period_label:
        return f"{label} ({articles_count} арт.) · {period_label}"
    return f"{label} · {filename}"


def _default_report_title(payload: dict[str, Any], filename: str, our_article_id: int | None = None) -> str:
    articles = payload.get("articles") or []
    target = (
        next((a for a in articles if str(a.get("id")) == str(our_article_id)), None)
        if our_article_id
        else None
    )
    first = target or (articles[0] if articles else {})
    brand = (first.get("brand") or first.get("id") or "WB").strip()
    period = (payload.get("meta") or {}).get("period") or ""
    return _auto_report_title(brand, len(articles), period, filename)


def save_report(
    pool: ConnectionPool,
    payload: dict[str, Any],
    *,
    filename: str,
    source_format: str,
    content_hash: str,
    our_article_id: int | None = None,
    title: str | None = None,
    created_by: str = "local",
) -> dict[str, Any]:
    """Сохраняет отчёт в compare_reports и снимки по артикулам в короткой транзакции."""
    articles = payload.get("articles") or []
    if not articles:
        raise ValueError("Нельзя сохранить отчёт без артикулов.")

    meta = payload.get("meta") or {}
    resolved_our = int(our_article_id) if our_article_id else int(articles[0]["id"])
    resolved_title = (title or "").strip() or _default_report_title(payload, filename, resolved_our)
    period_start, period_end, report_date = _resolve_period_dates(payload)

    with pool.connection() as conn:
        with conn.cursor() as cur:
            profile = _fetch_article_profile_cur(cur, resolved_our)
            initial_ctx = normalize_review_context(profile) if profile else {}
            cur.execute(
                """
                insert into public.compare_reports (
                  title, source_filename, source_format, content_hash, our_article_id,
                  period_label, prev_period_label, period_start, period_end, report_date,
                  articles_count, queries_count, warehouses_count, payload, review_context, created_by
                ) values (
                  %s, %s, %s, %s, %s,
                  %s, %s, %s, %s, %s,
                  %s, %s, %s, %s, %s, %s
                )
                on conflict (content_hash) do update set
                  payload = excluded.payload,
                  articles_count = excluded.articles_count,
                  queries_count = excluded.queries_count,
                  warehouses_count = excluded.warehouses_count,
                  updated_at = now()
                returning
                  id, title, source_filename, source_format, our_article_id,
                  period_label, prev_period_label, period_start, period_end, report_date,
                  articles_count, queries_count, warehouses_count, review_context, ads_stats, created_by,
                  created_at, updated_at, (xmax <> 0) as already_existed
                """,
                (
                    resolved_title,
                    filename,
                    source_format,
                    content_hash,
                    resolved_our,
                    meta.get("period") or "",
                    meta.get("prev_period") or "",
                    period_start,
                    period_end,
                    report_date,
                    len(articles),
                    len(payload.get("queries") or []),
                    len(payload.get("warehouses") or []),
                    Jsonb(payload),
                    Jsonb(initial_ctx),
                    created_by,
                ),
            )
            saved = _clean_row(cur.fetchone())
            raw_saved_ctx = saved.get("review_context") if isinstance(saved.get("review_context"), dict) else {}
            saved["review_context"] = merge_context_with_profile(raw_saved_ctx, profile)
            saved["ads_stats"] = saved.get("ads_stats") or {}
            _replace_report_articles(
                cur,
                int(saved["id"]),
                payload,
                int(saved["our_article_id"]),
                report_date=report_date,
                period_start=period_start,
                period_end=period_end,
            )
        conn.commit()

    return saved


def list_reports(
    pool: ConnectionPool,
    *,
    limit: int = 100,
    offset: int = 0,
    q: str = "",
    nm_id: int | None = None,
) -> list[dict[str, Any]]:
    """Возвращает метаданные сохранённых отчётов и сводку их артикулов без тяжёлого JSONB."""
    clauses: list[str] = []
    params: list[Any] = []
    if q.strip():
        like = f"%{q.strip()}%"
        clauses.append("(r.title ilike %s or r.period_label ilike %s or r.source_filename ilike %s)")
        params.extend([like, like, like])
    if nm_id is not None:
        clauses.append(
            "exists (select 1 from public.compare_report_articles f where f.report_id = r.id and f.nm_id = %s)"
        )
        params.append(nm_id)

    where_sql = f"where {' and '.join(clauses)}" if clauses else ""
    sql = f"""
        select
          r.id, r.title, r.source_filename, r.source_format, r.our_article_id,
          r.period_label, r.prev_period_label, r.period_start, r.period_end, r.report_date,
          r.articles_count, r.queries_count, r.warehouses_count, r.created_by,
          r.created_at, r.updated_at
        from public.compare_reports r
        {where_sql}
        order by r.report_date desc, r.created_at desc, r.id desc
        limit %s offset %s
    """
    params.extend([limit, offset])

    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            reports = [_clean_row(r) for r in cur.fetchall()]
            if not reports:
                return []

            report_ids = [int(r["id"]) for r in reports]
            cur.execute(
                """
                select
                  report_id, nm_id, is_our, brand, name, subject, orders, avg_position, price_median, photo_count
                from public.compare_report_articles
                where report_id = any(%s)
                order by report_id, position_order
                """,
                (report_ids,),
            )
            by_rep: dict[int, list[dict[str, Any]]] = {}
            for art in cur.fetchall():
                cleaned = _clean_row(art)
                rid = int(cleaned.pop("report_id"))
                cleaned["id"] = str(cleaned.pop("nm_id"))
                by_rep.setdefault(rid, []).append(cleaned)

    for rep in reports:
        rep["articles"] = by_rep.get(int(rep["id"]), [])
    return reports


def get_report(pool: ConnectionPool, report_id: int, *, merge_profile: bool = True) -> dict[str, Any] | None:
    """Возвращает полные данные одного отчёта для отображения всех вкладок."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  id, title, source_filename, source_format, our_article_id,
                  period_label, prev_period_label, period_start, period_end, report_date,
                  articles_count, queries_count, warehouses_count, payload, review_context, ads_stats, created_by,
                  created_at, updated_at
                from public.compare_reports
                where id = %s
                """,
                (report_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            cleaned = _clean_row(row)
            cleaned["ads_stats"] = cleaned.get("ads_stats") or {}
            raw_ctx = cleaned.get("review_context") if isinstance(cleaned.get("review_context"), dict) else {}
            if merge_profile:
                prof = _fetch_article_profile_cur(cur, int(cleaned["our_article_id"]))
                cleaned["review_context"] = merge_context_with_profile(raw_ctx, prof)
            else:
                cleaned["review_context"] = raw_ctx
    return cleaned


def _recompute_auto_title(
    old_title: str,
    old_brand: str,
    old_nm_id: int,
    new_brand: str,
    new_nm_id: int,
    articles_count: int,
    period_label: str,
    filename: str,
) -> str | None:
    prefixes = []
    for candidate in (old_brand.strip(), str(old_nm_id)):
        if candidate:
            prefixes.extend((f"{candidate} (", f"{candidate} · "))
    if not old_title or any(old_title.startswith(p) for p in prefixes):
        return _auto_report_title(new_brand.strip() or str(new_nm_id), articles_count, period_label, filename)
    return None


def update_report(
    pool: ConnectionPool,
    report_id: int,
    *,
    title: str | None = None,
    our_article_id: int | None = None,
    review_context: dict[str, Any] | None = None,
    profile_nm_id: int | None = None,
) -> dict[str, Any] | None:
    """Обновляет название отчёта, «наш» артикул и/или контекст разбора в базе."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id, title, source_filename, our_article_id, period_label, articles_count, review_context
                from public.compare_reports
                where id = %s
                """,
                (report_id,),
            )
            current = cur.fetchone()
            if not current:
                return None

            sets: list[str] = ["updated_at = now()"]
            params: list[Any] = []
            resolved_title = title.strip() if (title is not None and title.strip()) else None

            if our_article_id is not None:
                sets.append("our_article_id = %s")
                params.append(int(our_article_id))
                if resolved_title is None:
                    cur.execute(
                        """
                        select nm_id, brand
                        from public.compare_report_articles
                        where report_id = %s and nm_id = any(%s)
                        """,
                        (report_id, [int(current["our_article_id"]), int(our_article_id)]),
                    )
                    brands_by_nm = {int(r["nm_id"]): (r.get("brand") or "") for r in cur.fetchall()}
                    auto_title = _recompute_auto_title(
                        current.get("title") or "",
                        brands_by_nm.get(int(current["our_article_id"]), ""),
                        int(current["our_article_id"]),
                        brands_by_nm.get(int(our_article_id), ""),
                        int(our_article_id),
                        int(current.get("articles_count") or 0),
                        current.get("period_label") or "",
                        current.get("source_filename") or "",
                    )
                    if auto_title:
                        resolved_title = auto_title

            if resolved_title is not None:
                sets.append("title = %s")
                params.append(resolved_title)

            target_nm = int(profile_nm_id or our_article_id or current["our_article_id"])
            if review_context is not None:
                existing_prof = _fetch_article_profile_cur(cur, target_nm)
                current_raw = current.get("review_context") if isinstance(current.get("review_context"), dict) else {}
                base_ctx = merge_context_with_profile(current_raw, existing_prof)
                base_ctx.update(review_context)
                norm_ctx = normalize_review_context(base_ctx)
                sets.append("review_context = %s")
                params.append(Jsonb(norm_ctx))
                upsert_article_review_profile(cur, target_nm, norm_ctx)

            params.append(report_id)
            cur.execute(
                f"""
                update public.compare_reports
                set {', '.join(sets)}
                where id = %s
                returning
                  id, title, source_filename, source_format, our_article_id,
                  period_label, prev_period_label, period_start, period_end, report_date,
                  articles_count, queries_count, warehouses_count, review_context, ads_stats, created_by,
                  created_at, updated_at
                """,
                params,
            )
            row = cur.fetchone()
            if our_article_id is not None:
                cur.execute(
                    """
                    update public.compare_report_articles
                    set is_our = (nm_id = %s)
                    where report_id = %s
                    """,
                    (int(our_article_id), report_id),
                )
            prof_after = _fetch_article_profile_cur(cur, int(row["our_article_id"])) if row else {}
        conn.commit()
    if not row:
        return None
    cleaned = _clean_row(row)
    cleaned["ads_stats"] = cleaned.get("ads_stats") or {}
    raw_after = cleaned.get("review_context") if isinstance(cleaned.get("review_context"), dict) else {}
    cleaned["review_context"] = (
        normalize_review_context(raw_after)
        if review_context is not None
        else merge_context_with_profile(raw_after, prof_after)
    )
    return cleaned


def update_report_ads_stats(pool: ConnectionPool, report_id: int, ads_stats: dict[str, Any]) -> dict[str, Any] | None:
    """Сохраняет или очищает статистику рекламных кампаний для конкретного отчёта."""
    clean = ads_stats if isinstance(ads_stats, dict) else {}
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                update public.compare_reports
                set ads_stats = %s, updated_at = now()
                where id = %s
                returning ads_stats
                """,
                (Jsonb(clean), report_id),
            )
            row = cur.fetchone()
        conn.commit()
    if not row:
        return None
    return _clean_row(row).get("ads_stats") or {}


def get_content_events_for_period(
    pool: ConnectionPool,
    article_ids: list[int],
    start_date: date | None,
    end_date: date | None,
) -> list[dict[str, Any]]:
    """Возвращает события изменения обложки, описания и характеристик из ежедневных автоснимков."""
    clean_ids = sorted({int(a) for a in article_ids if int(a) > 0})
    if not clean_ids:
        return []
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  nm_id, metric_date, brand, is_our, photo_count, has_video,
                  cover_changed, desc_delta, specs_delta
                from public.daily_article_snapshots
                where nm_id = any(%s)
                  and (%s::date is null or metric_date >= %s::date)
                  and (%s::date is null or metric_date <= %s::date)
                  and (cover_changed = true or coalesce(desc_delta, 0) <> 0 or coalesce(specs_delta, 0) <> 0)
                order by metric_date asc, nm_id asc
                """,
                (clean_ids, start_date, start_date, end_date, end_date),
            )
            return [_clean_row(r) for r in cur.fetchall()]


def update_report_payload_cards(
    pool: ConnectionPool,
    report_id: int,
    payload: dict[str, Any],
    our_article_id: int,
) -> None:
    """Обновляет payload и нормализованные метрики контента после пересинхронизации карточек WB."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "update public.compare_reports set payload = %s, updated_at = now() where id = %s",
                (Jsonb(payload), report_id),
            )
            _replace_report_articles(cur, report_id, payload, our_article_id)
        conn.commit()


def delete_report(pool: ConnectionPool, report_id: int) -> bool:
    """Удаляет сохранённый отчёт (снимки артикулов удаляются каскадно)."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.compare_reports where id = %s returning id", (report_id,))
            deleted = cur.fetchone()
        conn.commit()
    return bool(deleted)


def get_timeline(pool: ConnectionPool, *, article_ids: list[int] | None = None) -> list[dict[str, Any]]:
    """Возвращает хронологическую динамику метрик из сохранённых в PostgreSQL отчётов."""
    where_sql = "where a.nm_id = any(%s)" if article_ids else ""
    params = (article_ids,) if article_ids else ()
    sql = f"""
        select
          r.id as report_id,
          r.title as report_title,
          a.report_date,
          r.period_label,
          a.period_start,
          a.period_end,
          r.created_at as uploaded_at,
          a.nm_id,
          a.is_our,
          a.brand,
          a.price_min,
          a.price_max,
          a.price_median,
          a.card_rating,
          a.review_rating,
          a.reviews_count,
          a.avg_position,
          a.delivery_hours,
          a.impressions,
          a.clicks,
          a.ctr,
          a.carts,
          a.cr_cart,
          a.orders,
          a.cr_order,
          a.buyouts,
          a.buyout_pct,
          a.cancels,
          a.photo_count,
          a.has_video,
          a.desc_len,
          a.specs_filled,
          a.wb_stock_total,
          a.own_stock_total,
          a.avg_daily_orders,
          a.metrics_json
        from public.compare_report_articles a
        join public.compare_reports r on r.id = a.report_id
        {where_sql}
        order by r.report_date asc, r.created_at asc, r.id asc, a.position_order asc
    """
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = []
            for row in cur.fetchall():
                cleaned = _clean_row(row)
                cleaned["article"] = str(cleaned["nm_id"])
                rows.append(cleaned)
    return rows


def count_reports(pool: ConnectionPool) -> int:
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("select count(*) as cnt from public.compare_reports")
            row = cur.fetchone()
    return int(row["cnt"]) if row else 0


def list_presets(pool: ConnectionPool) -> list[dict[str, Any]]:
    """Возвращает сохранённые наборы артикулов (наш + конкуренты) для дашборда и расширения."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id, name, our_article_id, competitor_ids, auto_track_daily, created_at, updated_at
                from public.compare_presets
                order by updated_at desc, id desc
                """
            )
            rows = [_clean_row(r) for r in cur.fetchall()]
    for r in rows:
        r["all_article_ids"] = [int(r["our_article_id"]), *[int(c) for c in (r.get("competitor_ids") or [])]]
    return rows


def save_preset(
    pool: ConnectionPool,
    *,
    name: str,
    our_article_id: int,
    competitor_ids: list[int],
    auto_track_daily: bool = True,
) -> dict[str, Any]:
    """Создаёт или обновляет набор артикулов для сравнения и ежедневного мониторинга."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Название набора не может быть пустым.")
    if our_article_id <= 0:
        raise ValueError("Некорректный наш артикул.")

    seen = {int(our_article_id)}
    clean_comps: list[int] = []
    for cid in competitor_ids:
        num = int(cid)
        if num > 0 and num not in seen:
            seen.add(num)
            clean_comps.append(num)

    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into public.compare_presets (name, our_article_id, competitor_ids, auto_track_daily)
                values (%s, %s, %s, %s)
                on conflict (name) do update set
                  our_article_id = excluded.our_article_id,
                  competitor_ids = excluded.competitor_ids,
                  auto_track_daily = excluded.auto_track_daily,
                  updated_at = now()
                returning id, name, our_article_id, competitor_ids, auto_track_daily, created_at, updated_at
                """,
                (clean_name, int(our_article_id), clean_comps, bool(auto_track_daily)),
            )
            row = _clean_row(cur.fetchone())
        conn.commit()
    row["all_article_ids"] = [int(row["our_article_id"]), *[int(c) for c in (row.get("competitor_ids") or [])]]
    return row


def delete_preset(pool: ConnectionPool, preset_id: int) -> bool:
    """Удаляет сохранённый набор артикулов."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.compare_presets where id = %s returning id", (preset_id,))
            deleted = cur.fetchone()
        conn.commit()
    return bool(deleted)


_SELLER_STOP_WORDS = {"ооо", "зао", "пао", "нао", "оао", "тоо", "самозанятый"}


def _norm_seller_text(text: str) -> str:
    cleaned = str(text or "").strip().lower().replace("ё", "е")
    cleaned = re.sub(r'["\'«».,()]+', " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _matches_seller_rule(supplier_name: str, rule_key: str) -> bool:
    sup_norm = _norm_seller_text(supplier_name)
    rule_norm = _norm_seller_text(rule_key)
    if not sup_norm or not rule_norm or len(rule_norm) < 3 or rule_norm in _SELLER_STOP_WORDS:
        return False
    if " " in rule_norm:
        return rule_norm in sup_norm or (len(sup_norm) >= 5 and sup_norm in rule_norm)
    return rule_norm in sup_norm.split()


def list_our_brands(pool: ConnectionPool) -> list[dict[str, Any]]:
    """Возвращает активные наши бренды и правила ИП/ООО WB."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select brand_key, brand_name, supplier_id, created_at
                from public.our_brands
                where active = true
                order by brand_name asc
                """
            )
            return [_clean_row(r) for r in cur.fetchall()]


def _matches_our_brand(
    art_brand: str,
    cache_brand: str,
    cache_supplier_id: Any,
    cache_supplier_name: str,
    our_keys: set[str],
    our_sids: set[int],
) -> bool:
    for candidate in (art_brand, cache_brand):
        if candidate and str(candidate).strip().lower() in our_keys:
            return True
    if cache_supplier_id is not None and str(cache_supplier_id).isdigit() and int(cache_supplier_id) in our_sids:
        return True
    if cache_supplier_name and any(_matches_seller_rule(cache_supplier_name, key) for key in our_keys):
        return True
    return False


def seed_default_our_rules(pool: ConnectionPool, rules: list[str]) -> int:
    """Однократно добавляет стартовые бренды/ИП без перезаписи правил, отключённых пользователем."""
    clean_pairs = [
        (r.strip().lower(), r.strip())
        for r in rules
        if r and r.strip()
    ]
    if not clean_pairs:
        return 0
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                """
                insert into public.our_brands (brand_key, brand_name)
                values (%s, %s)
                on conflict (brand_key) do nothing
                """,
                clean_pairs,
            )
        conn.commit()
    return reconcile_reports_for_our_brands(pool)


def reconcile_reports_for_our_brands(pool: ConnectionPool) -> int:
    """Пересчитывает наш артикул и автозаголовки в существующих отчётах и наборах по реестру our_brands."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                update public.our_brands b
                set supplier_id = sub.supplier_id
                from (
                  select distinct on (lower(brand_name))
                    lower(brand_name) as bkey,
                    supplier_id
                  from public.wb_card_cache
                  where brand_name <> '' and supplier_id is not null
                  order by lower(brand_name), updated_at desc
                ) sub
                where b.brand_key = sub.bkey
                  and b.supplier_id is null
                  and b.active = true
                """
            )
            cur.execute("select brand_key, brand_name, supplier_id from public.our_brands where active = true")
            brands = cur.fetchall()
            if not brands:
                conn.commit()
                return 0

            our_keys = {str(b["brand_key"]).strip().lower() for b in brands if b.get("brand_key")}
            our_sids = {int(b["supplier_id"]) for b in brands if b.get("supplier_id") is not None}

            cur.execute(
                """
                select
                  r.id as report_id,
                  r.title,
                  r.our_article_id,
                  r.period_label,
                  r.source_filename,
                  r.articles_count,
                  a.nm_id,
                  a.position_order,
                  a.brand,
                  c.brand_name as cache_brand,
                  c.supplier_id as cache_supplier_id,
                  c.supplier_name as cache_supplier_name
                from public.compare_reports r
                join public.compare_report_articles a on a.report_id = r.id
                left join public.wb_card_cache c on c.nm_id = a.nm_id
                order by r.id asc, a.position_order asc
                """
            )
            by_report: dict[int, list[dict[str, Any]]] = {}
            for row in cur.fetchall():
                by_report.setdefault(int(row["report_id"]), []).append(row)

            updated_reports = 0
            for rep_id, arts in by_report.items():
                head = arts[0]
                cur_nm = int(head["our_article_id"])
                cur_art = next((x for x in arts if int(x["nm_id"]) == cur_nm), None)
                if cur_art and _matches_our_brand(
                    cur_art.get("brand") or "",
                    cur_art.get("cache_brand") or "",
                    cur_art.get("cache_supplier_id"),
                    cur_art.get("cache_supplier_name") or "",
                    our_keys,
                    our_sids,
                ):
                    continue

                target = next(
                    (
                        x
                        for x in arts
                        if _matches_our_brand(
                            x.get("brand") or "",
                            x.get("cache_brand") or "",
                            x.get("cache_supplier_id"),
                            x.get("cache_supplier_name") or "",
                            our_keys,
                            our_sids,
                        )
                    ),
                    None,
                )
                if not target:
                    continue

                new_nm = int(target["nm_id"])
                old_brand = (cur_art.get("brand") or cur_art.get("cache_brand") or "") if cur_art else ""
                new_brand = (target.get("brand") or target.get("cache_brand") or "").strip() or str(new_nm)
                auto_title = _recompute_auto_title(
                    head.get("title") or "",
                    old_brand,
                    cur_nm,
                    new_brand,
                    new_nm,
                    int(head.get("articles_count") or len(arts)),
                    head.get("period_label") or "",
                    head.get("source_filename") or "",
                )
                if auto_title:
                    cur.execute(
                        "update public.compare_reports set our_article_id = %s, title = %s, updated_at = now() where id = %s",
                        (new_nm, auto_title, rep_id),
                    )
                else:
                    cur.execute(
                        "update public.compare_reports set our_article_id = %s, updated_at = now() where id = %s",
                        (new_nm, rep_id),
                    )
                cur.execute(
                    "update public.compare_report_articles set is_our = (nm_id = %s) where report_id = %s",
                    (new_nm, rep_id),
                )
                updated_reports += 1

            # Приводим в порядок наборы артикулов, если раньше наш товар лежал в competitor_ids.
            cur.execute("select id, name, our_article_id, competitor_ids from public.compare_presets order by id asc")
            presets = cur.fetchall()
            if presets:
                all_preset_nms = sorted({
                    int(nm)
                    for p in presets
                    for nm in [p["our_article_id"], *(p.get("competitor_ids") or [])]
                })
                cur.execute(
                    """
                    select distinct on (a.nm_id)
                      a.nm_id,
                      a.brand,
                      c.brand_name as cache_brand,
                      c.supplier_id as cache_supplier_id,
                      c.supplier_name as cache_supplier_name
                    from (select unnest(%s::bigint[]) as nm_id) q
                    left join public.compare_report_articles a on a.nm_id = q.nm_id
                    left join public.wb_card_cache c on c.nm_id = q.nm_id
                    order by a.nm_id, a.report_date desc nulls last, a.report_id desc nulls last
                    """,
                    (all_preset_nms,),
                )
                meta_by_nm = {int(r["nm_id"]): r for r in cur.fetchall() if r.get("nm_id")}
                existing_names = {str(p["name"]) for p in presets}

                for p in presets:
                    p_our = int(p["our_article_id"])
                    p_comps = [int(c) for c in (p.get("competitor_ids") or [])]
                    our_meta = meta_by_nm.get(p_our, {})
                    if _matches_our_brand(
                        our_meta.get("brand") or "",
                        our_meta.get("cache_brand") or "",
                        our_meta.get("cache_supplier_id"),
                        our_meta.get("cache_supplier_name") or "",
                        our_keys,
                        our_sids,
                    ):
                        continue

                    new_our = next(
                        (
                            cid
                            for cid in p_comps
                            if _matches_our_brand(
                                meta_by_nm.get(cid, {}).get("brand") or "",
                                meta_by_nm.get(cid, {}).get("cache_brand") or "",
                                meta_by_nm.get(cid, {}).get("cache_supplier_id"),
                                meta_by_nm.get(cid, {}).get("cache_supplier_name") or "",
                                our_keys,
                                our_sids,
                            )
                        ),
                        None,
                    )
                    if not new_our:
                        continue

                    new_comps = [p_our] + [cid for cid in p_comps if cid != new_our]
                    old_brand = (our_meta.get("brand") or our_meta.get("cache_brand") or "").strip()
                    new_meta = meta_by_nm.get(new_our, {})
                    new_brand = (new_meta.get("brand") or new_meta.get("cache_brand") or str(new_our)).strip()
                    total_arts = 1 + len(new_comps)
                    old_auto_name = f"{old_brand} ({total_arts} арт.)" if old_brand else ""
                    new_name = str(p["name"])
                    if old_auto_name and new_name == old_auto_name:
                        candidate_name = f"{new_brand} ({total_arts} арт.)"
                        if candidate_name not in existing_names:
                            existing_names.discard(new_name)
                            existing_names.add(candidate_name)
                            new_name = candidate_name

                    cur.execute(
                        """
                        update public.compare_presets
                        set name = %s, our_article_id = %s, competitor_ids = %s, updated_at = now()
                        where id = %s
                        """,
                        (new_name, new_our, new_comps, int(p["id"])),
                    )
        conn.commit()
    return updated_reports


def add_our_brand(
    pool: ConnectionPool,
    brand_name: str,
    supplier_id: int | None = None,
) -> dict[str, Any]:
    """Сохраняет наш бренд или ИП/ООО WB в реестр и автоматически обновляет отчёты и наборы."""
    clean_name = brand_name.strip()
    if not clean_name:
        raise ValueError("Название бренда или ИП не может быть пустым.")
    brand_key = clean_name.lower()

    with pool.connection() as conn:
        with conn.cursor() as cur:
            resolved_sid = supplier_id
            if resolved_sid is None:
                cur.execute(
                    """
                    select supplier_id
                    from public.wb_card_cache
                    where lower(brand_name) = %s and supplier_id is not null
                    order by updated_at desc
                    limit 1
                    """,
                    (brand_key,),
                )
                srow = cur.fetchone()
                if srow:
                    resolved_sid = int(srow["supplier_id"])

            cur.execute(
                """
                insert into public.our_brands (brand_key, brand_name, supplier_id, active)
                values (%s, %s, %s, true)
                on conflict (brand_key) do update set
                  brand_name = excluded.brand_name,
                  supplier_id = coalesce(excluded.supplier_id, our_brands.supplier_id),
                  active = true
                returning brand_key, brand_name, supplier_id, created_at
                """,
                (brand_key, clean_name, resolved_sid),
            )
            row = cur.fetchone()
        conn.commit()

    reconciled = reconcile_reports_for_our_brands(pool)
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select brand_key, brand_name, supplier_id, created_at from public.our_brands where brand_key = %s",
                (brand_key,),
            )
            fresh = cur.fetchone() or row
    result = _clean_row(fresh)
    result["reconciled_reports"] = reconciled
    return result


def delete_our_brand(pool: ConnectionPool, brand_key: str) -> bool:
    """Мягко отключает правило бренда/ИП (чтобы не восстанавливалось после перезапуска)."""
    clean_key = brand_key.strip().lower()
    if not clean_key:
        return False
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "update public.our_brands set active = false where brand_key = %s and active = true returning brand_key",
                (clean_key,),
            )
            deleted = cur.fetchone()
        conn.commit()
    return bool(deleted)


def resolve_known_our_article(
    pool: ConnectionPool,
    articles: list[dict[str, Any]] | list[str | int],
    cards: dict[str, dict[str, Any]] | None = None,
    *,
    seller_hint: str | None = None,
) -> int | None:
    """Определяет наш артикул: по seller_hint ЛК WB, затем по реестру our_brands/ИП, затем по наборам и отчётам."""
    norm_articles: list[dict[str, Any]] = []
    for item in articles:
        if isinstance(item, dict):
            norm_articles.append(item)
        else:
            norm_articles.append({"id": str(item), "brand": ""})

    nm_ids = [int(a["id"]) for a in norm_articles if str(a.get("id") or "").isdigit() and int(a["id"]) > 0]
    if not nm_ids:
        return None

    clean_hint = (seller_hint or "").strip()
    if clean_hint:
        for a in norm_articles:
            aid = str(a.get("id") or "")
            if not aid.isdigit():
                continue
            card = (cards or {}).get(aid) or {}
            sup_name = str(card.get("supplier_name") or "").strip()
            if sup_name and _matches_seller_rule(sup_name, clean_hint):
                brand_to_learn = str(a.get("brand") or card.get("brand_name") or "").strip()
                raw_sid = card.get("supplier_id")
                learn_sid = int(raw_sid) if raw_sid is not None and str(raw_sid).isdigit() else None
                if brand_to_learn:
                    add_our_brand(pool, brand_to_learn, supplier_id=learn_sid)
                return int(aid)

    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("select brand_key, supplier_id from public.our_brands where active = true")
            brands = cur.fetchall()
            if brands:
                our_keys = {str(b["brand_key"]).strip().lower() for b in brands if b.get("brand_key")}
                our_sids = {int(b["supplier_id"]) for b in brands if b.get("supplier_id") is not None}
                for a in norm_articles:
                    aid = str(a.get("id") or "")
                    if not aid.isdigit():
                        continue
                    card = (cards or {}).get(aid) or {}
                    if _matches_our_brand(
                        str(a.get("brand") or ""),
                        str(card.get("brand_name") or ""),
                        card.get("supplier_id"),
                        str(card.get("supplier_name") or ""),
                        our_keys,
                        our_sids,
                    ):
                        return int(aid)

            cur.execute(
                """
                select our_article_id
                from (
                  select our_article_id, 1 as prio, updated_at as ts
                  from public.compare_presets
                  where our_article_id = any(%s)
                  union all
                  select our_article_id, 2 as prio, updated_at as ts
                  from public.compare_reports
                  where our_article_id = any(%s)
                ) known
                order by prio asc, ts desc
                limit 1
                """,
                (nm_ids, nm_ids),
            )
            row = cur.fetchone()
    return int(row["our_article_id"]) if row else None


def get_known_our_ids_for_report(pool: ConnectionPool, report: dict[str, Any]) -> set[str]:
    """Возвращает множество артикулов отчёта, относящихся к нашим брендам, ИП или сохранённым нашим товарам."""
    payload = report.get("payload") or {}
    articles = payload.get("articles") or []
    cards = payload.get("cards") or {}
    if not articles:
        return set()

    nm_ids = [int(a["id"]) for a in articles if str(a.get("id") or "").isdigit()]
    known: set[str] = set()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("select brand_key, supplier_id from public.our_brands where active = true")
            brands = cur.fetchall()
            our_keys = {str(b["brand_key"]).strip().lower() for b in brands if b.get("brand_key")}
            our_sids = {int(b["supplier_id"]) for b in brands if b.get("supplier_id") is not None}
            if our_keys or our_sids:
                for a in articles:
                    aid = str(a.get("id") or "")
                    card = cards.get(aid) or {}
                    if _matches_our_brand(
                        str(a.get("brand") or ""),
                        str(card.get("brand_name") or ""),
                        card.get("supplier_id"),
                        str(card.get("supplier_name") or ""),
                        our_keys,
                        our_sids,
                    ):
                        known.add(aid)
            if nm_ids:
                cur.execute(
                    """
                    select our_article_id as nm_id from public.compare_presets where our_article_id = any(%s)
                    union
                    select our_article_id as nm_id from public.compare_reports where our_article_id = any(%s)
                    """,
                    (nm_ids, nm_ids),
                )
                for r in cur.fetchall():
                    known.add(str(r["nm_id"]))
    return known


def list_our_products(pool: ConnectionPool) -> list[dict[str, Any]]:
    """Возвращает каталог наших товаров со сводкой по всем выгрузкам и дельтой заказов."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                with our_ids as (
                  select our_article_id as nm_id from public.compare_reports
                  union
                  select our_article_id as nm_id from public.compare_presets
                ),
                ranked as (
                  select
                    a.nm_id,
                    a.report_id,
                    a.report_date,
                    r.period_label,
                    a.brand,
                    a.name,
                    a.subject,
                    a.orders,
                    a.price_median,
                    a.avg_position,
                    row_number() over (
                      partition by a.nm_id
                      order by a.report_date desc, a.report_id desc
                    ) as rn
                  from our_ids o
                  join public.compare_report_articles a on a.nm_id = o.nm_id
                  join public.compare_reports r on r.id = a.report_id
                )
                select
                  rk.nm_id,
                  rk.report_id,
                  rk.report_date,
                  rk.period_label,
                  rk.brand,
                  rk.name,
                  rk.subject,
                  rk.orders,
                  rk.price_median,
                  rk.avg_position,
                  rk.rn,
                  c.basket,
                  c.vol,
                  c.part
                from ranked rk
                left join public.wb_card_cache c on c.nm_id = rk.nm_id
                order by rk.nm_id asc, rk.rn asc
                """
            )
            rows = [_clean_row(r) for r in cur.fetchall()]

    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["nm_id"]), []).append(row)

    products: list[dict[str, Any]] = []
    for nm_id, items in grouped.items():
        latest = items[0]
        latest_orders = int(latest["orders"]) if latest.get("orders") is not None else None
        prev_orders = next(
            (int(x["orders"]) for x in items[1:] if x.get("orders") is not None),
            None,
        )
        orders_delta = (
            (latest_orders - prev_orders)
            if latest_orders is not None and prev_orders is not None
            else None
        )
        products.append(
            {
                "nm_id": nm_id,
                "id": str(nm_id),
                "brand": latest.get("brand") or "",
                "name": latest.get("name") or "",
                "subject": latest.get("subject") or "",
                "reports_count": len(items),
                "report_ids": [int(x["report_id"]) for x in items],
                "latest_report_id": int(latest["report_id"]),
                "latest_report_date": str(latest["report_date"]),
                "latest_period_label": latest.get("period_label") or "",
                "latest_orders": latest_orders,
                "prev_orders": prev_orders,
                "orders_delta": orders_delta,
                "latest_price_median": latest.get("price_median"),
                "latest_avg_position": latest.get("avg_position"),
                "basket": latest.get("basket"),
                "vol": latest.get("vol"),
                "part": latest.get("part"),
            }
        )

    products.sort(
        key=lambda p: (
            -date.fromisoformat(p["latest_report_date"]).toordinal(),
            -p["latest_report_id"],
            p["nm_id"],
        )
    )
    return products
