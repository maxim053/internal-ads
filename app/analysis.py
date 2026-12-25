"""Детерминированное расчётное ядро и генератор разбора карточки WB по регламенту."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import math
import re
from typing import Any

from app.parser import _parse_period_dates
from app.repository import merge_context_with_profile

MSK_TZ = timezone(timedelta(hours=3))

METRIC_ALIASES: dict[str, tuple[str, ...]] = {
    "impressions": ("Показы",),
    "clicks": ("Переходы в карточку, шт", "Переходы в карточку"),
    "ctr_wb": ("CTR", "CTR, %"),
    "carts": ("Добавления в корзину, шт", "Добавления в корзину", "Добавили в корзину", "Положили в корзину"),
    "cr_cart_wb": ("Конверсия в корзину, %", "CR в корзину, %"),
    "orders": ("Заказы, шт", "Заказы"),
    "cr_order_wb": ("Конверсия в заказ, %", "CR в заказ, %"),
    "buyouts": ("Выкупы, шт", "Выкупы"),
    "buyout_pct_wb": ("Процент выкупа", "% выкупа"),
    "cancels": ("Отмены, шт", "Отмены", "Отмена"),
    "avg_position": ("Средняя позиция", "Средняя позиция в поиске"),
    "delivery_hours": ("Среднее время доставки",),
    "price_min": ("Минимальная цена со скидкой (по размерам), ₽",),
    "price_max": ("Максимальная цена со скидкой (по размерам), ₽",),
    "price_median": ("Медианная цена покупателя, ₽",),
    "reviews_count": ("Количество отзывов",),
    "review_rating": ("Рейтинг по отзывам",),
    "card_rating": ("Рейтинг карточки",),
    "photo_count": ("Фотографий",),
    "has_video": ("Видео",),
    "desc_len": ("Длина описания, симв.",),
    "specs_filled": ("Заполнено характеристик",),
}

RU_STOP_WORDS = {
    "и", "в", "во", "на", "с", "со", "к", "ко", "по", "из", "у", "от", "до",
    "для", "под", "над", "при", "без", "про", "о", "об", "не", "ни", "или", "а",
}

FEMALE_MARKERS = ("женск", "женщин", "девуш", "девоч")
MALE_MARKERS = ("мужск", "мужчин", "парн", "мальчик")
WIDE_FIT_MARKERS = ("широк", "оверсайз", "oversize", "багги", "baggy", "труб", "клеш", "палаццо", "свободн")
NARROW_FIT_MARKERS = ("классическ", "прям", "заужен", "скинни", "слим", "slim", "притален")
SUBJECT_CONFLICT_PAIRS = (
    ("брюк", "джинс"),
    ("джинс", "брюк"),
    ("брюк", "шорт"),
    ("брюк", "костюм"),
    ("джинс", "шорт"),
    ("худи", "свитшот"),
    ("свитшот", "худи"),
    ("худи", "кардиган"),
    ("кардиган", "худи"),
    ("футболк", "рубашк"),
    ("рубашк", "футболк"),
    ("футболк", "лонгслив"),
    ("лонгслив", "футболк"),
    ("шорт", "брюк"),
    ("плать", "юбк"),
    ("юбк", "плать"),
)

WARM_MARKERS = ("начес", "флис", "утепл", "мех", "меху", "зимн", "байк", "шерст", "термо", "синтепон", "пух", "холл")
WARM_QUERY_MARKERS = ("начес", "флис", "утепл", "меху", "мехов", "зимн")
LIGHT_QUERY_MARKERS = ("летн", "пляжн", "тонк")

EXCLUSIVE_MATERIAL_MARKERS: tuple[tuple[tuple[str, ...], tuple[str, ...], str], ...] = (
    (("экокож", "кожан"), ("кож", "экокож"), "кожа/экокожа"),
    (("льнян", "изо льна"), ("льнян", "льн"), "лён"),
    (("вельвет",), ("вельвет",), "вельвет"),
    (("джинсов", "деним"), ("джинс", "деним"), "деним/джинса"),
    (("вязаный", "вязаная", "вязаные"), ("вязан",), "вязаный трикотаж"),
    (("велюр", "бархат"), ("велюр", "бархат"), "велюр/бархат"),
    (("атласн", "шелков"), ("атлас", "шелк"), "атлас/шёлк"),
)


def _num_or_none(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
        return None if math.isnan(num) or math.isinf(num) else num
    except (TypeError, ValueError):
        return None


def _fmt_int(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{int(round(val)):,}".replace(",", " ")


def _fmt_pct(val: float | None, digits: int = 2) -> str:
    if val is None:
        return "—"
    rounded = round(val, digits)
    if digits == 0:
        return f"{int(round(rounded))}%"
    text = f"{rounded:.{digits}f}".rstrip("0").rstrip(".")
    return f"{text.replace('.', ',')}%"


def _fmt_num(val: float | None, digits: int = 1) -> str:
    if val is None:
        return "—"
    rounded = round(val, digits)
    if float(rounded).is_integer():
        return _fmt_int(rounded)
    sign = "−" if rounded < 0 else ""
    int_part, frac_part = f"{abs(rounded):.{digits}f}".split(".")
    frac_part = frac_part.rstrip("0")
    int_fmt = f"{int(int_part):,}".replace(",", " ")
    return f"{sign}{int_fmt},{frac_part}" if frac_part else f"{sign}{int_fmt}"


def _fmt_rub(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{_fmt_int(val)} ₽"


def _fmt_pp_delta(new_v: float | None, old_v: float | None, digits: int = 2) -> str:
    if new_v is None or old_v is None:
        return "—"
    diff = round(new_v - old_v, digits)
    sign = "+" if diff > 0 else ("−" if diff < 0 else "")
    text = f"{abs(diff):.{digits}f}".rstrip("0").rstrip(".").replace(".", ",")
    return f"{sign}{text} п.п." if diff != 0 else "0 п.п."


def _fmt_rel_change(new_v: float | None, old_v: float | None, unit: str = "", is_int: bool = True) -> str:
    if new_v is None or old_v is None:
        return "—"
    new_s = _fmt_int(new_v) if is_int else _fmt_num(new_v, 1)
    old_s = _fmt_int(old_v) if is_int else _fmt_num(old_v, 1)
    if old_v == 0:
        return f"{old_s} → {new_s}{unit}".strip()
    pct = (new_v / old_v - 1.0) * 100.0
    sign = "+" if pct > 0 else ("−" if pct < 0 else "")
    pct_s = f"{sign}{abs(pct):.1f}".replace(".", ",") + "%"
    return f"{old_s} → {new_s}{unit} ({pct_s})"


def _parse_iso_date(val: Any) -> date | None:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val or "").strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _parse_upload_date_msk(created_at: Any) -> date | None:
    if isinstance(created_at, datetime):
        dt = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
        return dt.astimezone(MSK_TZ).date()
    s = str(created_at or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(MSK_TZ).date()
    except ValueError:
        return _parse_iso_date(s)


def _extract_period_info(report: dict[str, Any]) -> dict[str, Any]:
    payload = report.get("payload") or {}
    meta = payload.get("meta") or {}
    cur_label = str(meta.get("period") or report.get("period_label") or "").strip()
    prev_label = str(meta.get("prev_period") or report.get("prev_period_label") or "").strip()

    cur_start = _parse_iso_date(meta.get("period_start")) or _parse_iso_date(report.get("period_start"))
    cur_end = _parse_iso_date(meta.get("period_end")) or _parse_iso_date(report.get("period_end"))
    if (cur_start is None or cur_end is None) and cur_label:
        p_s, p_e = _parse_period_dates(cur_label)
        cur_start = cur_start or p_s
        cur_end = cur_end or p_e

    prev_start = _parse_iso_date(meta.get("prev_period_start"))
    prev_end = _parse_iso_date(meta.get("prev_period_end"))
    if (prev_start is None or prev_end is None) and prev_label:
        ps, pe = _parse_period_dates(prev_label)
        prev_start = prev_start or ps
        prev_end = prev_end or pe

    cur_days = (cur_end - cur_start).days + 1 if cur_start and cur_end and cur_end >= cur_start else None
    prev_days = (prev_end - prev_start).days + 1 if prev_start and prev_end and prev_end >= prev_start else None

    upload_date_msk = _parse_upload_date_msk(report.get("created_at"))
    incomplete_end_day = bool(
        cur_end is not None and upload_date_msk is not None and cur_end >= upload_date_msk
    )

    return {
        "label": cur_label or "текущий период",
        "prev_label": prev_label or "предыдущий период",
        "start": cur_start.isoformat() if cur_start else None,
        "end": cur_end.isoformat() if cur_end else None,
        "days": cur_days,
        "prev_start": prev_start.isoformat() if prev_start else None,
        "prev_end": prev_end.isoformat() if prev_end else None,
        "prev_days": prev_days,
        "upload_date_msk": upload_date_msk.isoformat() if upload_date_msk else None,
        "incomplete_end_day": incomplete_end_day,
    }


def _safe_rate(num: float | None, den: float | None) -> float | None:
    if num is None or den is None or den <= 0:
        return None
    return (num / den) * 100.0


def _build_article_snapshot(
    metrics_by_key: dict[str, dict[str, dict[str, float | None]]],
    art_id: str,
    period_key: str,
    days: int | None,
) -> dict[str, Any]:
    def g(key: str) -> float | None:
        return metrics_by_key.get(key, {}).get(period_key, {}).get(art_id)

    impr = g("impressions")
    clicks = g("clicks")
    carts = g("carts")
    orders = g("orders")
    buyouts = g("buyouts")
    cancels = g("cancels")
    price_min = g("price_min")
    price_max = g("price_max")
    price_med = g("price_median")

    ctr = _safe_rate(clicks, impr)
    cr_cart = _safe_rate(carts, clicks)
    cr_order = _safe_rate(orders, carts)
    click_to_order = _safe_rate(orders, clicks)
    buyout_den = (buyouts + cancels) if (buyouts is not None and cancels is not None) else None
    buyout_pct = _safe_rate(buyouts, buyout_den)
    spp_gap_pct = (
        (1.0 - price_med / price_min) * 100.0
        if (price_min is not None and price_min > 0 and price_med is not None)
        else None
    )

    per_day = {}
    if days and days > 0:
        for k, v in (
            ("impressions", impr),
            ("clicks", clicks),
            ("carts", carts),
            ("orders", orders),
            ("buyouts", buyouts),
            ("cancels", cancels),
        ):
            per_day[k] = (v / days) if v is not None else None

    return {
        "impressions": impr,
        "clicks": clicks,
        "carts": carts,
        "orders": orders,
        "buyouts": buyouts,
        "cancels": cancels,
        "ctr": ctr,
        "cr_cart": cr_cart,
        "cr_order": cr_order,
        "click_to_order": click_to_order,
        "buyout_pct": buyout_pct,
        "buyout_den": buyout_den,
        "ctr_wb": g("ctr_wb"),
        "cr_cart_wb": g("cr_cart_wb"),
        "cr_order_wb": g("cr_order_wb"),
        "buyout_pct_wb": g("buyout_pct_wb"),
        "avg_position": g("avg_position"),
        "delivery_hours": g("delivery_hours"),
        "price_min": price_min,
        "price_max": price_max,
        "price_median": price_med,
        "price_differs_by_size": bool(
            price_min is not None and price_max is not None and abs(price_max - price_min) > 0.01
        ),
        "spp_gap_pct": spp_gap_pct,
        "reviews_count": g("reviews_count"),
        "review_rating": g("review_rating"),
        "non_cohort_orders_gt_carts": bool(orders is not None and carts is not None and orders > carts),
        "per_day": per_day,
    }


def _collect_metrics_map(payload: dict[str, Any]) -> dict[str, dict[str, dict[str, float | None]]]:
    alias_lookup: dict[str, str] = {}
    for key, names in METRIC_ALIASES.items():
        for name in names:
            alias_lookup[name] = key

    result: dict[str, dict[str, dict[str, float | None]]] = {}
    for row in payload.get("metrics") or []:
        key = alias_lookup.get(str(row.get("name") or "").strip())
        if not key:
            continue
        cur_map = {str(aid): _num_or_none(v) for aid, v in (row.get("cur") or {}).items()}
        prev_map = {str(aid): _num_or_none(v) for aid, v in (row.get("prev") or {}).items()}
        result[key] = {"cur": cur_map, "prev": prev_map}
    return result


def wilson_interval(x: float | None, n: float | None, z: float = 1.96) -> tuple[float, float] | None:
    """95%-й интервал Уилсона в процентах; не применяется, если x > n (небинарная когорта)."""
    if x is None or n is None or n <= 0 or x < 0 or x > n:
        return None
    p = x / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p)) / n + (z * z) / (4.0 * n * n))) / denom
    return round(max(0.0, center - half) * 100.0, 2), round(min(1.0, center + half) * 100.0, 2)


def proportion_z_stat(x1: float | None, n1: float | None, x2: float | None, n2: float | None) -> float | None:
    """Двухвыборочный z-критерий разности долей (без допущения пересечения интервалов)."""
    if None in (x1, n1, x2, n2) or n1 <= 0 or n2 <= 0:
        return None
    if x1 < 0 or x2 < 0 or x1 > n1 or x2 > n2:
        return None
    p1 = x1 / n1
    p2 = x2 / n2
    pooled = (x1 + x2) / (n1 + n2)
    se_sq = pooled * (1.0 - pooled) * (1.0 / n1 + 1.0 / n2)
    if se_sq <= 0:
        return 0.0
    return (p1 - p2) / math.sqrt(se_sq)


def assess_rate_level(
    x1: float | None,
    n1: float | None,
    x2: float | None = None,
    n2: float | None = None,
    *,
    comparable_periods: bool = True,
    incomplete_day: bool = False,
    is_buyout: bool = False,
    non_cohort: bool = False,
    min_confirmed_n: int = 100,
) -> dict[str, Any]:
    """Классифицирует уверенность вывода по регламенту: Описание / Предварительный сигнал / Подтверждённое различие."""
    if x1 is None or n1 is None or n1 <= 0:
        return {
            "level": "description",
            "label": "Описание",
            "z_score": None,
            "wilson": None,
            "reason": "Нет корректного знаменателя или числителя.",
        }

    wilson = wilson_interval(x1, n1)
    if non_cohort or x1 > n1 or (x2 is not None and n2 is not None and x2 > n2):
        return {
            "level": "preliminary" if (n1 >= 30 and x2 is not None) else "description",
            "label": "Предварительный сигнал" if (n1 >= 30 and x2 is not None) else "Описание",
            "z_score": None,
            "wilson": None,
            "reason": "События разных когорт (заказы > корзин за период) — бинарная модель неприменима.",
        }

    if is_buyout:
        z_b = proportion_z_stat(x1, n1, x2, n2) if (x2 is not None and n2 is not None and n2 > 0) else None
        lvl = "preliminary" if (z_b is not None and abs(z_b) >= 1.96 and n1 >= 30 and (n2 or 0) >= 30) else "description"
        return {
            "level": lvl,
            "label": "Предварительный сигнал" if lvl == "preliminary" else "Описание",
            "z_score": round(z_b, 2) if z_b is not None else None,
            "wilson": wilson,
            "reason": "Выкуп зависит от зрелости когорты и остатков в пути; фиксированный порог достаточности не установлен.",
        }

    if x2 is None or n2 is None or n2 <= 0:
        return {
            "level": "description",
            "label": "Описание",
            "z_score": None,
            "wilson": wilson,
            "reason": "Показано фактическое значение без базы сравнения.",
        }

    z_val = proportion_z_stat(x1, n1, x2, n2)
    if n1 < 30 or n2 < 30 or (x1 < 5 and x2 < 5):
        return {
            "level": "description",
            "label": "Описание",
            "z_score": round(z_val, 2) if z_val is not None else None,
            "wilson": wilson,
            "reason": f"Недостаточный объём выборки (n={int(n1)} против {int(n2)}).",
        }

    if z_val is None or abs(z_val) < 1.96:
        return {
            "level": "description",
            "label": "Описание",
            "z_score": round(z_val, 2) if z_val is not None else None,
            "wilson": wilson,
            "reason": "Различие не выделяется на фоне выборочного шума (|z| < 1,96).",
        }

    if comparable_periods and not incomplete_day and n1 >= min_confirmed_n and n2 >= min_confirmed_n:
        return {
            "level": "confirmed",
            "label": "Подтверждённое различие",
            "z_score": round(z_val, 2),
            "wilson": wilson,
            "reason": "Различие подтверждается z-тестом при сопоставимых полных периодах (с оговоркой об агрегатах WB).",
        }

    reasons = []
    if not comparable_periods:
        reasons.append("разная длительность периодов")
    if incomplete_day:
        reasons.append("включён потенциально неполный текущий день")
    if n1 < min_confirmed_n or n2 < min_confirmed_n:
        reasons.append(f"небольшой объём (n={int(n1)} / {int(n2)})")
    return {
        "level": "preliminary",
        "label": "Предварительный сигнал",
        "z_score": round(z_val, 2),
        "wilson": wilson,
        "reason": "Наблюдается сигнал различия, но ограничение: " + "; ".join(reasons) + ".",
    }


def _aggregate_peers(snaps: list[dict[str, Any]]) -> dict[str, Any]:
    """Считает одновременно простое среднее метрик и взвешенный CR по суммарным событиям конкурентов."""
    if not snaps:
        return {"count": 0, "simple": {}, "weighted": {}, "sums": {}}

    simple_keys = (
        "impressions", "clicks", "carts", "orders", "buyouts", "cancels",
        "ctr", "cr_cart", "cr_order", "click_to_order", "buyout_pct",
        "avg_position", "delivery_hours", "price_min", "price_max", "price_median", "spp_gap_pct",
    )
    simple: dict[str, float | None] = {}
    for k in simple_keys:
        vals = [s[k] for s in snaps if s.get(k) is not None]
        simple[k] = (sum(vals) / len(vals)) if vals else None

    def sum_pair(num_k: str, den_k: str) -> tuple[float | None, float | None]:
        pairs = [(s[num_k], s[den_k]) for s in snaps if s.get(num_k) is not None and s.get(den_k) is not None]
        if not pairs:
            return None, None
        return sum(p[0] for p in pairs), sum(p[1] for p in pairs)

    c_i, i_sum = sum_pair("clicks", "impressions")
    b_c, c_b_sum = sum_pair("carts", "clicks")
    o_b, b_o_sum = sum_pair("orders", "carts")
    o_c, c_o_sum = sum_pair("orders", "clicks")

    r_pairs = [(s["buyouts"], s["buyout_den"]) for s in snaps if s.get("buyouts") is not None and s.get("buyout_den") is not None]
    r_sum = sum(p[0] for p in r_pairs) if r_pairs else None
    rx_sum = sum(p[1] for p in r_pairs) if r_pairs else None

    per_day_simple: dict[str, float | None] = {}
    for k in ("impressions", "clicks", "carts", "orders", "buyouts"):
        vals = [s["per_day"].get(k) for s in snaps if s.get("per_day", {}).get(k) is not None]
        per_day_simple[k] = (sum(vals) / len(vals)) if vals else None

    return {
        "count": len(snaps),
        "simple": simple,
        "per_day_simple": per_day_simple,
        "weighted": {
            "ctr": _safe_rate(c_i, i_sum),
            "cr_cart": _safe_rate(b_c, c_b_sum),
            "cr_order": _safe_rate(o_b, b_o_sum),
            "click_to_order": _safe_rate(o_c, c_o_sum),
            "buyout_pct": _safe_rate(r_sum, rx_sum),
        },
        "sums": {
            "ctr": (c_i, i_sum),
            "cr_cart": (b_c, c_b_sum),
            "cr_order": (o_b, b_o_sum),
            "click_to_order": (o_c, c_o_sum),
            "buyout_pct": (r_sum, rx_sum),
        },
    }


def _ru_stem(token: str) -> str:
    t = token.lower().replace("ё", "е")
    if len(t) < 5 or not re.match(r"^[а-яa-z0-9]+$", t):
        return t
    if re.match(r"^[а-я]+$", t):
        trimmed = re.sub(
            r"(иями|ями|ами|ого|ему|ому|ыми|ими|иев|оев|ов|ев|ей|ий|ый|ой|ая|яя|ое|ее|ые|ие|их|ых|им|ым|ую|юю|ом|ем|ам|ям|ах|ях|и|ы|а|я|о|е|у|ю)$",
            "",
            t,
        )
        if len(trimmed) >= 3:
            return trimmed
    return t


def _tokenize_query(query_text: str) -> list[str]:
    raw_tokens = re.findall(r"[а-яa-z0-9ё]+", (query_text or "").lower().replace("ё", "е"))
    tokens: list[str] = []
    for tok in raw_tokens:
        if tok in RU_STOP_WORDS:
            continue
        if len(tok) == 1 and not tok.isdigit():
            continue
        if tok not in tokens:
            tokens.append(tok)
    return tokens


def _token_in_zone(token: str, zone_norm: str, zone_words: set[str]) -> bool:
    if not zone_norm or not token:
        return False
    if token in zone_words:
        return True
    stem = _ru_stem(token)
    if len(stem) >= 4:
        return any(w.startswith(stem) for w in zone_words)
    if len(stem) == 3 and re.match(r"^[а-я]+$", stem):
        return any(w.startswith(stem) for w in zone_words)
    return False


def _norm_q_key(query_text: str) -> str:
    return re.sub(r"\s+", " ", str(query_text or "").strip().lower().replace("ё", "е"))


def _assess_seo_and_relevance(
    query_text: str,
    *,
    title_norm: str,
    title_words: set[str],
    full_norm: str,
    full_words: set[str],
    card_text_loaded: bool,
    our_gender: str,
    our_fit: str,
    our_subject_norm: str,
    our_insulation: str = "unknown",
    can_check_material: bool = False,
) -> dict[str, Any]:
    tokens = _tokenize_query(query_text)
    if not card_text_loaded:
        seo_status = "no_card_text"
        missing_tokens = tokens
    else:
        in_title_missing = [t for t in tokens if not _token_in_zone(t, title_norm, title_words)]
        in_full_missing = [t for t in tokens if not _token_in_zone(t, full_norm, full_words)]
        if tokens and not in_title_missing:
            seo_status = "in_title"
            missing_tokens = []
        elif tokens and not in_full_missing:
            seo_status = "in_body"
            missing_tokens = []
        elif len(in_full_missing) < len(tokens):
            seo_status = "partial"
            missing_tokens = in_full_missing
        else:
            seo_status = "missing"
            missing_tokens = in_full_missing

    q_norm = (query_text or "").lower().replace("ё", "е")
    is_irrelevant = False
    relevance_reason = ""
    fit_conflict = False
    type_conflict = False
    attr_conflict = False
    notes: list[str] = []

    if our_gender == "male" and any(m in q_norm for m in FEMALE_MARKERS):
        is_irrelevant = True
        relevance_reason = "Запрос ориентирован на женскую/детскую аудиторию при мужской карточке."
    elif our_gender == "female" and any(m in q_norm for m in MALE_MARKERS):
        is_irrelevant = True
        relevance_reason = "Запрос ориентирован на мужскую аудиторию при женской карточке."

    if our_fit == "wide" and any(m in q_norm for m in NARROW_FIT_MARKERS) and not any(m in full_norm for m in NARROW_FIT_MARKERS):
        fit_conflict = True
        notes.append("Крой в запросе (классика/прямые/зауженные) расходится с широким кроем/оверсайз.")
    elif our_fit == "narrow" and any(m in q_norm for m in WIDE_FIT_MARKERS) and not any(m in full_norm for m in WIDE_FIT_MARKERS):
        fit_conflict = True
        notes.append("Крой в запросе (оверсайз/широкие) не подтверждён характеристиками карточки.")

    if our_subject_norm:
        for subj_stem, other_stem in SUBJECT_CONFLICT_PAIRS:
            if subj_stem in our_subject_norm and other_stem in q_norm and other_stem not in full_norm:
                type_conflict = True
                notes.append(f"Тип изделия в запросе отличается от предмета «{our_subject_norm}» — использовать только при полном соответствии.")
                break

    q_has_no_ins = ("без утеплит" in q_norm or "без начес" in q_norm)
    if our_insulation == "none" and not q_has_no_ins and any(m in q_norm for m in WARM_QUERY_MARKERS):
        attr_conflict = True
        notes.append("Утепление/сезон в запросе (зима/начёс/флис) расходится с карточкой без утеплителя.")
    elif our_insulation == "warm" and any(m in q_norm for m in LIGHT_QUERY_MARKERS):
        attr_conflict = True
        notes.append("Летний/тонкий маркер в запросе расходится с утеплённой карточкой.")

    if not attr_conflict and can_check_material:
        for q_markers, card_roots, mat_label in EXCLUSIVE_MATERIAL_MARKERS:
            if any(m in q_norm for m in q_markers):
                if mat_label == "лён":
                    in_card = (
                        "льнян" in full_norm
                        or "льн" in full_norm
                        or bool(re.search(r"\b(?:лен|льна|льну|льном)\b", full_norm))
                    )
                else:
                    in_card = any(r in full_norm for r in card_roots)
                if not in_card:
                    attr_conflict = True
                    notes.append(f"Материал «{mat_label}» не указан в описании и составе карточки — использовать только при фактическом соответствии.")
                    break

    return {
        "seo_status": seo_status,
        "missing_tokens": missing_tokens,
        "is_irrelevant": is_irrelevant,
        "relevance_reason": relevance_reason,
        "fit_conflict": fit_conflict,
        "type_conflict": type_conflict,
        "attr_conflict": attr_conflict,
        "relevance_note": " ".join(notes),
    }


def _detect_our_card_traits(our_art: dict[str, Any], our_card: dict[str, Any]) -> dict[str, Any]:
    title_parts = [
        str(our_art.get("name") or ""),
        str(our_card.get("title_text") or ""),
        str(our_art.get("subject") or ""),
    ]
    options_list = our_card.get("options") or []
    options_parts = [f"{o.get('name', '')} {o.get('value', '')}" for o in options_list]
    opts_map = {
        str(o.get("name") or "").strip().lower().replace("ё", "е"): str(o.get("value") or "").strip().lower().replace("ё", "е")
        for o in options_list
        if o.get("name")
    }
    body_parts = [str(our_card.get("description_text") or ""), *options_parts]

    title_norm = " ".join(title_parts).lower().replace("ё", "е")
    body_norm = " ".join(body_parts).lower().replace("ё", "е")
    full_norm = f"{title_norm} {body_norm}".strip()

    title_words = set(re.findall(r"[а-яa-z0-9ё]+", title_norm))
    full_words = set(re.findall(r"[а-яa-z0-9ё]+", full_norm))

    card_text_loaded = bool(
        str(our_card.get("title_text") or "").strip()
        or str(our_card.get("description_text") or "").strip()
        or options_parts
    )
    desc_expected = int(_num_or_none(our_card.get("desc_len")) or 0) > 0
    card_desc_missing = desc_expected and not str(our_card.get("description_text") or "").strip()

    has_male = any(m in full_norm for m in MALE_MARKERS)
    has_female = any(m in full_norm for m in FEMALE_MARKERS)
    if "унисекс" in full_norm or (has_male and has_female):
        our_gender = "unisex"
    elif has_male:
        our_gender = "male"
    elif has_female:
        our_gender = "female"
    else:
        our_gender = "unknown"

    has_wide = any(m in full_norm for m in WIDE_FIT_MARKERS)
    has_narrow = any(m in full_norm for m in NARROW_FIT_MARKERS)
    if has_wide and not has_narrow:
        our_fit = "wide"
    elif has_narrow and not has_wide:
        our_fit = "narrow"
    else:
        our_fit = "unknown"

    # Определение утепления с защитой от отрицаний ("без утеплителя", "без начеса").
    strip_neg_re = r"\bбез\s+(?:утеплител[яюей]?|начес[ауе]?|флис[ауе]?|мех[ауе]?)\b"
    title_no_neg = re.sub(strip_neg_re, "", title_norm)
    full_no_neg = re.sub(strip_neg_re, "", full_norm)

    ins_opt = opts_map.get("утеплитель", "")
    season_opt = opts_map.get("сезон", "")
    ins_has_no = ("без утеплител" in ins_opt or ins_opt in ("нет", "без начеса"))
    opt_has_warm = bool(ins_opt) and not ins_has_no and any(m in ins_opt for m in WARM_MARKERS)
    title_has_warm = any(m in title_no_neg for m in WARM_MARKERS)
    body_has_warm = any(m in full_no_neg for m in WARM_MARKERS)
    opt_only_summer = ("лето" in season_opt or "летн" in season_opt) and not any(
        s in season_opt for s in ("зим", "круглог", "деми", "осен", "весн")
    )

    if (ins_has_no or opt_only_summer) and not opt_has_warm and not title_has_warm:
        our_insulation = "none"
    elif ("без утеплител" in full_norm or "без начес" in full_norm) and not body_has_warm:
        our_insulation = "none"
    elif opt_has_warm or title_has_warm:
        our_insulation = "warm"
    else:
        our_insulation = "unknown"

    can_check_material = bool(card_text_loaded and (not card_desc_missing or bool(opts_map.get("состав"))))

    return {
        "title_norm": title_norm,
        "title_words": title_words,
        "full_norm": full_norm,
        "full_words": full_words,
        "card_text_loaded": card_text_loaded,
        "card_desc_missing": card_desc_missing,
        "our_gender": our_gender,
        "our_fit": our_fit,
        "our_insulation": our_insulation,
        "can_check_material": can_check_material,
        "our_subject_norm": str(our_art.get("subject") or "").strip().lower().replace("ё", "е"),
    }


def _summarize_ads(
    ads_raw: dict[str, Any] | None,
    our_cur: dict[str, Any],
    target_drr_pct: float | None,
) -> dict[str, Any] | None:
    """Агрегирует метрики рекламных кампаний и сравнивает фактический ДРР с плановым."""
    if not isinstance(ads_raw, dict) or not ads_raw.get("cur"):
        return None
    cur = ads_raw.get("cur") or {}
    views = int(round(_num_or_none(cur.get("views")) or 0))
    clicks = int(round(_num_or_none(cur.get("clicks")) or 0))
    spend = round(float(_num_or_none(cur.get("spend")) or 0.0), 2)
    carts = int(round(_num_or_none(cur.get("carts")) or 0))
    orders = int(round(_num_or_none(cur.get("orders")) or 0))
    orders_sum = _num_or_none(cur.get("orders_sum"))
    if views == 0 and clicks == 0 and spend == 0 and orders == 0:
        return None

    ctr = _safe_rate(clicks, views)
    cpc = (spend / clicks) if clicks > 0 else None
    cr_cart = _safe_rate(carts, clicks)
    cr_order = _safe_rate(orders, clicks)
    cpo = (spend / orders) if orders > 0 else None
    drr_ads = (spend / orders_sum * 100.0) if (orders_sum is not None and orders_sum > 0) else None

    our_orders = _num_or_none(our_cur.get("orders"))
    our_price_med = _num_or_none(our_cur.get("price_median"))
    est_card_rev = (
        (our_orders * our_price_med)
        if (our_orders and our_orders > 0 and our_price_med and our_price_med > 0)
        else None
    )
    tacos_est = (spend / est_card_rev * 100.0) if (est_card_rev and est_card_rev > 0) else None

    our_clicks = _num_or_none(our_cur.get("clicks"))
    clicks_share_pct = (
        _safe_rate(clicks, our_clicks)
        if (our_clicks and our_clicks > 0 and clicks <= our_clicks)
        else None
    )

    raw_queries = ads_raw.get("by_query") or []
    waste_queries = sorted(
        [
            q for q in raw_queries
            if int(q.get("orders") or 0) == 0
            and int(q.get("carts") or 0) == 0
            and (float(q.get("spend") or 0.0) >= 100.0 or int(q.get("clicks") or 0) >= 15)
        ],
        key=lambda x: (-float(x.get("spend") or 0.0), -int(x.get("clicks") or 0)),
    )[:10]

    best_queries = sorted(
        [q for q in raw_queries if int(q.get("orders") or 0) >= 1],
        key=lambda x: (
            -int(x.get("orders") or 0),
            (float(x.get("spend") or 0.0) / float(x["orders_sum"])) if (x.get("orders_sum") and float(x["orders_sum"]) > 0) else 999.0,
            float(x.get("spend") or 0.0),
        ),
    )[:10]

    raw_campaigns = ads_raw.get("campaigns") or []
    waste_campaigns = [
        c for c in raw_campaigns
        if int(c.get("orders") or 0) == 0
        and int(c.get("carts") or 0) == 0
        and (float(c.get("spend") or 0.0) >= 200.0 or int(c.get("clicks") or 0) >= 20)
    ][:5]
    best_campaigns = sorted(
        [c for c in raw_campaigns if int(c.get("orders") or 0) >= 1],
        key=lambda x: (-int(x.get("orders") or 0), float(x.get("spend") or 0.0)),
    )[:5]

    prev_raw = ads_raw.get("prev")
    prev_out = None
    if isinstance(prev_raw, dict) and prev_raw:
        p_spend = _num_or_none(prev_raw.get("spend")) or 0.0
        p_clicks = _num_or_none(prev_raw.get("clicks")) or 0.0
        p_orders = _num_or_none(prev_raw.get("orders")) or 0.0
        p_sum = _num_or_none(prev_raw.get("orders_sum"))
        prev_out = {
            "views": int(round(_num_or_none(prev_raw.get("views")) or 0)),
            "clicks": int(round(p_clicks)),
            "spend": round(p_spend, 2),
            "carts": int(round(_num_or_none(prev_raw.get("carts")) or 0)),
            "orders": int(round(p_orders)),
            "orders_sum": round(p_sum, 2) if p_sum is not None else None,
            "cpc": round(p_spend / p_clicks, 2) if p_clicks > 0 else None,
            "drr_ads": round(p_spend / p_sum * 100.0, 2) if (p_sum and p_sum > 0) else None,
        }

    drr_ref = drr_ads if drr_ads is not None else tacos_est
    drr_status = "unknown"
    if drr_ref is not None and target_drr_pct is not None and target_drr_pct > 0:
        drr_status = "above_target" if drr_ref > target_drr_pct else "within_target"

    return {
        "source": ads_raw.get("source") or "file",
        "source_label": ads_raw.get("source_label") or "Статистика РК",
        "updated_at": ads_raw.get("updated_at") or "",
        "period_mismatch": bool(ads_raw.get("period_mismatch")),
        "data_period": ads_raw.get("data_period") or {},
        "cur": {
            "views": views,
            "clicks": clicks,
            "spend": spend,
            "carts": carts,
            "orders": orders,
            "orders_sum": round(orders_sum, 2) if orders_sum is not None else None,
            "ctr": round(ctr, 2) if ctr is not None else None,
            "cpc": round(cpc, 2) if cpc is not None else None,
            "cr_cart": round(cr_cart, 2) if cr_cart is not None else None,
            "cr_order": round(cr_order, 2) if cr_order is not None else None,
            "cpo": round(cpo, 2) if cpo is not None else None,
            "drr_ads": round(drr_ads, 2) if drr_ads is not None else None,
            "tacos_est": round(tacos_est, 2) if tacos_est is not None else None,
            "clicks_share_pct": round(clicks_share_pct, 1) if clicks_share_pct is not None else None,
            "target_drr_pct": target_drr_pct,
            "drr_status": drr_status,
        },
        "prev": prev_out,
        "campaigns": raw_campaigns[:15],
        "waste_queries": waste_queries,
        "best_queries": best_queries,
        "waste_campaigns": waste_campaigns,
        "best_campaigns": best_campaigns,
        "by_query_count": len(raw_queries),
    }


def _analyze_queries(
    payload: dict[str, Any],
    our_id: str,
    visible_comp_ids: list[str],
    art_map: dict[str, dict[str, Any]],
    traits: dict[str, Any],
    excluded_queries: set[str],
    requested_mode: str,
    benchmark_mode: str,
    ads_raw: dict[str, Any] | None = None,
    target_drr_pct: float | None = None,
) -> dict[str, Any]:
    raw_queries = payload.get("queries") or []
    visible_comp_set = set(visible_comp_ids)
    excluded_norm = {_norm_q_key(x) for x in excluded_queries if x}
    comp_brand_tokens = {
        str(art_map[cid].get("brand") or "").strip().lower().replace("ё", "е")
        for cid in visible_comp_ids
        if len(str(art_map.get(cid, {}).get("brand") or "").strip()) >= 3
    }
    ads_by_q: dict[str, dict[str, Any]] = {}
    for aq in (ads_raw or {}).get("by_query") or []:
        ak = _norm_q_key(aq.get("query") or "")
        if ak:
            ads_by_q[ak] = aq

    grouped: dict[str, dict[str, Any]] = {}

    for row in raw_queries:
        qtext = str(row.get("query") or "").strip()
        aid = str(row.get("article") or "").strip()
        if not qtext or not aid or (aid != our_id and aid not in visible_comp_set):
            continue

        qk = _norm_q_key(qtext)
        entry = grouped.setdefault(qk, {
            "query": qtext,
            "freq": 0.0,
            "prev_freq": None,
            "our": None,
            "comps": {},
        })
        freq = _num_or_none(row.get("freq")) or 0.0
        if freq > entry["freq"]:
            entry["freq"] = freq
        prev_freq = _num_or_none(row.get("prev_freq"))
        if prev_freq is not None and (entry["prev_freq"] is None or prev_freq > entry["prev_freq"]):
            entry["prev_freq"] = prev_freq

        clicks = _num_or_none(row.get("clicks_num") if "clicks_num" in row else row.get("clicks"))
        carts = _num_or_none(row.get("carts_num") if "carts_num" in row else row.get("carts"))
        orders = _num_or_none(row.get("orders_num") if "orders_num" in row else row.get("orders"))
        pos = _num_or_none(row.get("pos"))
        if pos == 0:
            pos = None
        cr_cart = _safe_rate(carts, clicks) if (clicks is not None and clicks > 0 and carts is not None) else _num_or_none(row.get("cr_cart_num") if "cr_cart_num" in row else None)

        rec = {
            "article": aid,
            "brand": str(row.get("brand") or art_map.get(aid, {}).get("brand") or aid),
            "pos": pos,
            "clicks": clicks,
            "carts": carts,
            "orders": orders,
            "cr_cart": cr_cart,
        }
        if aid == our_id:
            entry["our"] = rec
        else:
            entry["comps"][aid] = rec

    # Добавляем фразы из статистики РК (в т.ч. с нулём заказов, которых нет в отчёте «Сравнение карточек»).
    for qk, aq in ads_by_q.items():
        if qk not in grouped and (float(aq.get("spend") or 0.0) > 0 or int(aq.get("clicks") or 0) > 0):
            grouped[qk] = {
                "query": str(aq.get("query") or qk),
                "freq": 0.0,
                "prev_freq": None,
                "our": None,
                "comps": {},
            }

    our_with_comp_clicks = 0
    our_present_count = 0
    total_our_clicks_shared = 0.0
    for g in grouped.values():
        if g["our"]:
            our_present_count += 1
        if g["our"] and (g["our"]["clicks"] or 0) > 0 and any((c["clicks"] or 0) > 0 for c in g["comps"].values()):
            our_with_comp_clicks += 1
            total_our_clicks_shared += g["our"]["clicks"] or 0.0

    if requested_mode in ("losses", "competitor_queries"):
        effective_mode = requested_mode
    elif our_with_comp_clicks >= 1 and total_our_clicks_shared >= 25:
        effective_mode = "losses"
    else:
        effective_mode = "competitor_queries"

    mode_reason = (
        "Режим «Потери» выбран по достаточным собственным переходам на общих запросах (индекс приоритета, не прогноз заказов)."
        if effective_mode == "losses"
        else "Режим «Запросы конкурентов»: собственных строк/переходов недостаточно — расчёт по фактическим суммам кликов, корзин и заказов конкурентов."
    )

    items: list[dict[str, Any]] = []
    excluded_items: list[dict[str, Any]] = []
    irrelevant_items: list[dict[str, Any]] = []

    for qk, g in grouped.items():
        qtext = g["query"]
        our_rec = g["our"]
        comp_recs = [g["comps"][cid] for cid in visible_comp_ids if cid in g["comps"]]
        aq = ads_by_q.get(qk)
        if not comp_recs and not our_rec and not aq:
            continue

        ads_obj = None
        if aq:
            a_clicks = int(aq.get("clicks") or 0)
            a_spend = round(float(aq.get("spend") or 0.0), 2)
            a_carts = int(aq.get("carts") or 0)
            a_orders = int(aq.get("orders") or 0)
            a_sum = _num_or_none(aq.get("orders_sum"))
            ads_obj = {
                "views": int(aq.get("views") or 0),
                "clicks": a_clicks,
                "spend": a_spend,
                "cpc": round(a_spend / a_clicks, 2) if a_clicks > 0 else None,
                "carts": a_carts,
                "orders": a_orders,
                "orders_sum": round(a_sum, 2) if a_sum is not None else None,
                "drr": round(a_spend / a_sum * 100.0, 1) if (a_sum and a_sum > 0) else None,
            }

        comp_clicks = sum(c["clicks"] or 0.0 for c in comp_recs)
        comp_carts = sum(c["carts"] or 0.0 for c in comp_recs)
        comp_orders = sum(c["orders"] or 0.0 for c in comp_recs)
        comp_cr_vals = [c["cr_cart"] for c in comp_recs if c["cr_cart"] is not None and (c["clicks"] or 0) > 0]
        comp_cr_avg = (sum(comp_cr_vals) / len(comp_cr_vals)) if comp_cr_vals else None
        comp_cr_weighted = _safe_rate(comp_carts, comp_clicks) if comp_clicks > 0 else None

        if benchmark_mode != "peer_avg" and benchmark_mode in g["comps"]:
            comp_cr_ref = g["comps"][benchmark_mode]["cr_cart"]
        else:
            comp_cr_ref = comp_cr_avg

        our_present = our_rec is not None
        our_clicks = our_rec["clicks"] if our_rec else None
        our_carts = our_rec["carts"] if our_rec else None
        our_orders = our_rec["orders"] if our_rec else None
        our_pos = our_rec["pos"] if our_rec else None
        our_cr_cart = our_rec["cr_cart"] if our_rec else None

        gap_pp = (
            (comp_cr_ref - our_cr_cart)
            if (our_cr_cart is not None and comp_cr_ref is not None)
            else None
        )
        loss_score = (g["freq"] * max(0.0, gap_pp) / 100.0) if gap_pp is not None else None
        potential_carts = ((our_clicks or 0.0) * max(0.0, gap_pp) / 100.0) if gap_pp is not None else None

        seo_rel = _assess_seo_and_relevance(
            qtext,
            title_norm=traits["title_norm"],
            title_words=traits["title_words"],
            full_norm=traits["full_norm"],
            full_words=traits["full_words"],
            card_text_loaded=traits["card_text_loaded"],
            our_gender=traits["our_gender"],
            our_fit=traits["our_fit"],
            our_subject_norm=traits["our_subject_norm"],
            our_insulation=traits.get("our_insulation", "unknown"),
            can_check_material=bool(traits.get("can_check_material")),
        )

        # Назначение приоритета 1 / 2 / 3 по разделу 8 регламента.
        q_lower_norm = qtext.lower().replace("ё", "е")
        q_words_set = set(re.findall(r"[а-яa-z0-9]+", q_lower_norm))
        is_comp_brand_or_sku = bool(re.search(r"\b\d{6,}\b", q_lower_norm)) or any(
            b in q_words_set for b in comp_brand_tokens
        )
        if is_comp_brand_or_sku:
            prefix = "Бренд или артикул конкурента — не добавлять в своё SEO."
            seo_rel["relevance_note"] = f"{prefix} {seo_rel['relevance_note']}".strip()

        comps_with_orders = sum(1 for c in comp_recs if (c["orders"] or 0) > 0)
        comps_with_carts = sum(1 for c in comp_recs if (c["carts"] or 0) > 0)
        has_conflict = seo_rel["fit_conflict"] or seo_rel["type_conflict"] or seo_rel["attr_conflict"] or is_comp_brand_or_sku
        is_ads_waste = bool(ads_obj and ads_obj["orders"] == 0 and ads_obj["carts"] == 0 and (ads_obj["spend"] >= 100.0 or ads_obj["clicks"] >= 15))

        if effective_mode == "losses":
            if (
                not has_conflict
                and loss_score is not None
                and loss_score > 0
                and ((our_clicks or 0) >= 20 or comps_with_orders >= 2 or comp_orders >= 3)
            ):
                priority = 1
            elif is_ads_waste and (not is_comp_brand_or_sku):
                priority = 1
            elif (not is_comp_brand_or_sku and loss_score is not None and loss_score > 0) or (not has_conflict and (comp_orders >= 1 or comp_carts >= 3)) or (ads_obj and ads_obj["spend"] > 0):
                priority = 2
            else:
                priority = 3
        else:
            if not has_conflict and (comps_with_orders >= 2 or comp_orders >= 4 or comp_carts >= 15):
                priority = 1
            elif is_ads_waste and (not is_comp_brand_or_sku):
                priority = 1
            elif (not has_conflict and (comp_orders >= 1 or comp_carts >= 3)) or (
                not is_comp_brand_or_sku and has_conflict and comp_orders >= 3
            ) or (ads_obj and ads_obj["spend"] > 0):
                priority = 2
            else:
                priority = 3

        if has_conflict:
            action_text = f"Осторожно: {seo_rel['relevance_note']}"
            if ads_obj and ads_obj["spend"] > 0:
                action_text += f" (в РК уже потрачено {_fmt_int(ads_obj['spend'])} ₽)."
        elif is_ads_waste and ads_obj:
            if seo_rel["seo_status"] in ("missing", "partial"):
                miss = ", ".join(seo_rel["missing_tokens"][:4])
                action_text = f"РК: {_fmt_int(ads_obj['spend'])} ₽ / {ads_obj['clicks']} кл. без корзин — проверить выдачу, добавить SEO ({miss}) или заминусовать."
            else:
                action_text = f"РК: {_fmt_int(ads_obj['spend'])} ₽ / {ads_obj['clicks']} кл. без корзин — проверить позиции/ставку и релевантность выдачи, рассмотреть минус."
        elif ads_obj and ads_obj["orders"] >= 1:
            drr_txt = f", ДРР {_fmt_num(ads_obj['drr'], 1)}%" if ads_obj.get("drr") is not None else ""
            plan_cmp = ""
            if ads_obj.get("drr") is not None and target_drr_pct is not None:
                plan_cmp = " (выше плана)" if ads_obj["drr"] > target_drr_pct else " (в плане)"
            action_text = f"РК: {ads_obj['orders']} зак., расход {_fmt_int(ads_obj['spend'])} ₽{drr_txt}{plan_cmp}; проверить удержание позиций и SEO."
        elif is_comp_brand_or_sku:
            action_text = "Запрос по бренду/SKU конкурента: в своё SEO не добавлять; проверять только в отдельной тестовой РК при наличии спроса."
        elif seo_rel["seo_status"] in ("missing", "partial"):
            miss = ", ".join(seo_rel["missing_tokens"][:4])
            action_text = f"Проверить SEO (отсутствуют слова: {miss}); сверить в своей статистике РК."
        elif seo_rel["seo_status"] in ("in_title", "in_body"):
            action_text = "В SEO присутствует; сверить ставки, позиции и конверсию в своей статистике РК."
        else:
            action_text = "Сверить релевантность крою/типу в своей карточке и проверить по своей статистике РК."

        comp_breakdown = [
            {
                "article": c["article"],
                "brand": c["brand"],
                "pos": int(round(c["pos"])) if c["pos"] is not None else None,
                "clicks": int(round(c["clicks"])) if c["clicks"] is not None else None,
                "carts": int(round(c["carts"])) if c["carts"] is not None else None,
                "orders": int(round(c["orders"])) if c["orders"] is not None else None,
                "cr_cart": round(c["cr_cart"], 2) if c["cr_cart"] is not None else None,
            }
            for c in comp_recs
        ]

        row_obj = {
            "query": qtext,
            "freq": int(round(g["freq"])),
            "prev_freq": int(round(g["prev_freq"])) if g["prev_freq"] is not None else None,
            "our_present": our_present,
            "our_pos": int(round(our_pos)) if our_pos is not None else None,
            "our_clicks": int(round(our_clicks)) if our_clicks is not None else None,
            "our_carts": int(round(our_carts)) if our_carts is not None else None,
            "our_orders": int(round(our_orders)) if our_orders is not None else None,
            "our_cr_cart": round(our_cr_cart, 2) if our_cr_cart is not None else None,
            "comp_cr_avg": round(comp_cr_avg, 2) if comp_cr_avg is not None else None,
            "comp_cr_weighted": round(comp_cr_weighted, 2) if comp_cr_weighted is not None else None,
            "comp_clicks": int(round(comp_clicks)),
            "comp_carts": int(round(comp_carts)),
            "comp_orders": int(round(comp_orders)),
            "comps_with_orders": comps_with_orders,
            "comps_with_carts": comps_with_carts,
            "comp_breakdown": comp_breakdown,
            "gap_pp": round(gap_pp, 2) if gap_pp is not None else None,
            "loss_score": round(loss_score, 2) if loss_score is not None else None,
            "potential_carts": round(potential_carts, 1) if potential_carts is not None else None,
            "priority": priority,
            "action": action_text,
            "is_comp_brand_or_sku": is_comp_brand_or_sku,
            "ads": ads_obj,
            **seo_rel,
            "excluded": qk in excluded_norm,
        }

        if row_obj["excluded"]:
            excluded_items.append(row_obj)
        elif row_obj["is_irrelevant"]:
            irrelevant_items.append(row_obj)
        else:
            items.append(row_obj)

    if effective_mode == "losses":
        items.sort(
            key=lambda x: (
                x["priority"],
                0 if x["loss_score"] is not None else 1,
                -(x["loss_score"] or 0.0),
                -(x["our_clicks"] or 0),
                -x["comp_orders"],
                -(x["ads"]["spend"] if x.get("ads") else 0.0),
                -x["freq"],
            )
        )
    else:
        items.sort(
            key=lambda x: (
                x["priority"],
                -x["comp_orders"],
                -x["comp_carts"],
                -(x["ads"]["spend"] if x.get("ads") else 0.0),
                -x["comp_clicks"],
                -x["freq"],
            )
        )

    return {
        "mode": effective_mode,
        "mode_reason": mode_reason,
        "card_text_loaded": traits["card_text_loaded"],
        "has_ads_queries": bool(ads_by_q),
        "total_count": len(items),
        "excluded_count": len(excluded_items),
        "irrelevant_count": len(irrelevant_items),
        "our_shared_queries": our_with_comp_clicks,
        "our_present_queries": our_present_count,
        "items": items[:120],
        "excluded_items": excluded_items,
        "irrelevant_items": irrelevant_items[:30],
    }


def _collect_warehouse_summary(payload: dict[str, Any], article_ids: list[str]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {
        aid: {"wb_stock": 0, "own_stock": 0, "to_client": 0, "from_client": 0, "has_rows": 0}
        for aid in article_ids
    }
    for w in payload.get("warehouses") or []:
        aid = str(w.get("article") or "")
        if aid not in out:
            continue
        out[aid]["has_rows"] = 1
        st = int(round(_num_or_none(w.get("stock")) or 0))
        if w.get("warehouse") == "Свой склад":
            out[aid]["own_stock"] += st
        else:
            out[aid]["wb_stock"] += st
        out[aid]["to_client"] += int(round(_num_or_none(w.get("to_client")) or 0))
        out[aid]["from_client"] += int(round(_num_or_none(w.get("from_client")) or 0))
    return out


def _compose_peer_change_text(peers_a: list[str], peers_b: list[str], common: list[str]) -> str:
    set_a, set_b = set(peers_a), set(peers_b)
    if set_a == set_b:
        return f"Состав конкурентов не менялся ({len(common)} общих SKU)."
    removed = [p for p in peers_a if p not in set_b]
    added = [p for p in peers_b if p not in set_a]
    if len(peers_a) == len(peers_b) and len(added) == len(removed):
        n = len(added)
        if n == 1:
            return f"Сменился 1 конкурент (общих SKU: {len(common)})."
        if 2 <= n <= 4:
            return f"Сменились {n} конкурента (общих SKU: {len(common)})."
        return f"Сменились {n} конкурентов (общих SKU: {len(common)})."
    return f"Состав конкурентов изменился (в А: {len(peers_a)}, в Б: {len(peers_b)}, общих SKU: {len(common)})."


def build_card_review(
    report: dict[str, Any],
    *,
    our_article_id: str | None = None,
    visible_competitor_ids: list[str] | None = None,
    baseline_report: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
    known_our_ids: set[str] | None = None,
    article_profile: dict[str, Any] | None = None,
    content_events: list[dict[str, Any]] | None = None,
    wb_ads_api_configured: bool = False,
) -> dict[str, Any]:
    """Строит полный структурированный разбор карточки (короткий итог, 7 полей и таблица запросов)."""
    payload = report.get("payload") or {}
    articles = payload.get("articles") or []
    if not articles:
        raise ValueError("В отчёте нет артикулов для разбора.")

    art_map = {str(a["id"]): a for a in articles}
    our_id = str(our_article_id or report.get("our_article_id") or articles[0]["id"])
    if our_id not in art_map:
        raise ValueError(f"Артикул {our_id} отсутствует в отчёте.")

    ctx = merge_context_with_profile(report.get("review_context"), article_profile)
    ov = overrides or {}
    role_profile = ov.get("role_profile") if ov.get("role_profile") in ("content_ads", "full_owner") else ctx["role_profile"]
    req_analysis_mode = ov.get("analysis_mode") if ov.get("analysis_mode") in ("auto", "point_a", "point_ab") else ctx["analysis_mode"]
    req_benchmark = str(ov.get("benchmark_mode") or ctx["benchmark_mode"] or "peer_avg").strip()
    req_query_mode = str(ov.get("query_mode") or "auto").strip()

    all_comp_ids = [str(a["id"]) for a in articles if str(a["id"]) != our_id]
    if visible_competitor_ids is not None:
        vis_set = {str(x) for x in visible_competitor_ids if str(x) != our_id and str(x) in art_map}
        vis_comp_ids = [aid for aid in all_comp_ids if aid in vis_set]
    else:
        vis_comp_ids = all_comp_ids

    benchmark_mode = req_benchmark if (req_benchmark == "peer_avg" or req_benchmark in set(vis_comp_ids)) else "peer_avg"
    benchmark_label = (
        "Среднее конк."
        if benchmark_mode == "peer_avg"
        else f"{art_map[benchmark_mode].get('brand') or benchmark_mode} ({benchmark_mode})"
    )

    # Проверка однозначности нашего SKU по реестру известных наших товаров/брендов.
    ambiguity_warning = ""
    if known_our_ids is not None:
        matched_in_report = [str(a["id"]) for a in articles if str(a["id"]) in known_our_ids]
        if our_id not in known_our_ids and matched_in_report:
            ambiguity_warning = (
                f"Выбранный SKU {our_id} не входит в реестр наших товаров, хотя в отчёте есть {', '.join(matched_in_report)}. Проверьте выбор «НАШ»."
            )
        elif our_id not in known_our_ids and not matched_in_report:
            ambiguity_warning = f"Принадлежность SKU {our_id} к нашим брендам/ИП не подтверждена реестром."
        elif len(matched_in_report) > 1:
            ambiguity_warning = f"В одном отчёте несколько наших артикулов ({', '.join(matched_in_report)}); разбор ведётся для {our_id}."

    # Определение режима А vs А -> Б.
    baseline_art_map: dict[str, dict[str, Any]] = {}
    has_valid_baseline = False
    if baseline_report:
        b_arts = (baseline_report.get("payload") or {}).get("articles") or []
        baseline_art_map = {str(a["id"]): a for a in b_arts}
        has_valid_baseline = our_id in baseline_art_map

    if req_analysis_mode == "point_a":
        effective_mode = "point_a"
        missing_baseline = False
    elif req_analysis_mode == "point_ab":
        effective_mode = "point_ab" if has_valid_baseline else "point_a"
        missing_baseline = not has_valid_baseline
    else:
        effective_mode = "point_ab" if has_valid_baseline else "point_a"
        missing_baseline = False

    period_cur = _extract_period_info(report)
    metrics_map = _collect_metrics_map(payload)
    our_cur = _build_article_snapshot(metrics_map, our_id, "cur", period_cur["days"])
    our_prev = _build_article_snapshot(metrics_map, our_id, "prev", period_cur["prev_days"])
    has_our_prev = any(our_prev[k] is not None for k in ("impressions", "clicks", "carts", "orders"))

    comp_snaps_cur = {cid: _build_article_snapshot(metrics_map, cid, "cur", period_cur["days"]) for cid in vis_comp_ids}
    comp_agg_cur = _aggregate_peers([comp_snaps_cur[cid] for cid in vis_comp_ids])

    # Подготовка Точки А для режима А -> Б.
    period_a = _extract_period_info(baseline_report) if (effective_mode == "point_ab" and baseline_report) else None
    our_a = None
    peer_comp_info: dict[str, Any] | None = None
    common_peers_a_agg = None
    common_peers_b_agg = None

    if effective_mode == "point_ab" and baseline_report and period_a:
        b_payload = baseline_report.get("payload") or {}
        b_metrics = _collect_metrics_map(b_payload)
        our_a = _build_article_snapshot(b_metrics, our_id, "cur", period_a["days"])

        peers_a = [aid for aid in baseline_art_map if aid != our_id]
        peers_b = list(vis_comp_ids)
        common_ids = [cid for cid in peers_b if cid in set(peers_a)]
        removed_peers = [cid for cid in peers_a if cid not in set(peers_b)]
        added_peers = [cid for cid in peers_b if cid not in set(peers_a)]

        peer_comp_info = {
            "peers_a": peers_a,
            "peers_b": peers_b,
            "common_peer_ids": common_ids,
            "removed_peers": removed_peers,
            "added_peers": added_peers,
            "summary_text": _compose_peer_change_text(peers_a, peers_b, common_ids),
        }
        if common_ids:
            snaps_a_common = [_build_article_snapshot(b_metrics, cid, "cur", period_a["days"]) for cid in common_ids]
            snaps_b_common = [comp_snaps_cur[cid] for cid in common_ids]
            common_peers_a_agg = _aggregate_peers(snaps_a_common)
            common_peers_b_agg = _aggregate_peers(snaps_b_common)

    # Эталон текущего периода (среднее конкурентов или выбранный SKU конкурента).
    if benchmark_mode != "peer_avg" and benchmark_mode in comp_snaps_cur:
        bench_snap = comp_snaps_cur[benchmark_mode]
        bench_rates_pairs = {
            "ctr": (bench_snap["clicks"], bench_snap["impressions"]),
            "cr_cart": (bench_snap["carts"], bench_snap["clicks"]),
            "cr_order": (bench_snap["orders"], bench_snap["carts"]),
            "click_to_order": (bench_snap["orders"], bench_snap["clicks"]),
            "buyout_pct": (bench_snap["buyouts"], bench_snap["buyout_den"]),
        }
        bench_vals = bench_snap
        bench_per_day = bench_snap["per_day"]
    else:
        bench_vals = comp_agg_cur["simple"]
        bench_rates_pairs = comp_agg_cur["sums"]
        bench_per_day = comp_agg_cur["per_day_simple"]

    # Сопоставимость периодов.
    period_length_mismatch = bool(
        period_cur["days"] and period_cur["prev_days"] and period_cur["days"] != period_cur["prev_days"]
    )
    ab_length_mismatch = bool(
        period_a and period_cur["days"] and period_a["days"] and period_cur["days"] != period_a["days"]
    )

    # Статистическая достоверность по ключевым этапам воронки.
    if effective_mode == "point_ab" and our_a and period_a:
        cmp_old = our_a
        cmp_comparable = not ab_length_mismatch
        cmp_incomplete = period_cur["incomplete_end_day"] or period_a["incomplete_end_day"]
    elif has_our_prev:
        cmp_old = our_prev
        cmp_comparable = not period_length_mismatch
        cmp_incomplete = period_cur["incomplete_end_day"]
    else:
        cmp_old = None
        cmp_comparable = True
        cmp_incomplete = period_cur["incomplete_end_day"]

    # Уровни достаточности vs эталон и по внутренней динамике.
    lvl_ctr_vs_bench = assess_rate_level(
        our_cur["clicks"], our_cur["impressions"],
        *bench_rates_pairs["ctr"],
        comparable_periods=True,
        incomplete_day=period_cur["incomplete_end_day"],
    )
    lvl_cart_vs_bench = assess_rate_level(
        our_cur["carts"], our_cur["clicks"],
        *bench_rates_pairs["cr_cart"],
        comparable_periods=True,
        incomplete_day=period_cur["incomplete_end_day"],
    )
    lvl_order_vs_bench = assess_rate_level(
        our_cur["orders"], our_cur["carts"],
        *bench_rates_pairs["cr_order"],
        comparable_periods=True,
        incomplete_day=period_cur["incomplete_end_day"],
        non_cohort=our_cur["non_cohort_orders_gt_carts"],
    )
    lvl_buyout = assess_rate_level(
        our_cur["buyouts"], our_cur["buyout_den"],
        cmp_old["buyouts"] if cmp_old else None,
        cmp_old["buyout_den"] if cmp_old else None,
        comparable_periods=cmp_comparable,
        incomplete_day=cmp_incomplete,
        is_buyout=True,
    )

    lvl_dyn_ctr = assess_rate_level(
        our_cur["clicks"], our_cur["impressions"],
        cmp_old["clicks"] if cmp_old else None,
        cmp_old["impressions"] if cmp_old else None,
        comparable_periods=cmp_comparable,
        incomplete_day=cmp_incomplete,
    )
    lvl_dyn_cart = assess_rate_level(
        our_cur["carts"], our_cur["clicks"],
        cmp_old["carts"] if cmp_old else None,
        cmp_old["clicks"] if cmp_old else None,
        comparable_periods=cmp_comparable,
        incomplete_day=cmp_incomplete,
    )
    lvl_dyn_order = assess_rate_level(
        our_cur["orders"], our_cur["carts"],
        cmp_old["orders"] if cmp_old else None,
        cmp_old["carts"] if cmp_old else None,
        comparable_periods=cmp_comparable,
        incomplete_day=cmp_incomplete,
        non_cohort=our_cur["non_cohort_orders_gt_carts"] or bool(cmp_old and cmp_old["non_cohort_orders_gt_carts"]),
    )

    # Остатки, пути, карточки WB, автоснимки и статистика РК.
    wh_summary = _collect_warehouse_summary(payload, [our_id, *vis_comp_ids])
    our_wh = wh_summary.get(our_id, {"wb_stock": 0, "own_stock": 0, "to_client": 0, "from_client": 0, "has_rows": 0})
    our_art = art_map[our_id]
    our_card = (payload.get("cards") or {}).get(our_id) or {}
    traits = _detect_our_card_traits(our_art, our_card)

    ads_raw = report.get("ads_stats")
    ads_summary = _summarize_ads(ads_raw, our_cur, ctx.get("target_drr_pct"))

    def _format_event(ev: dict[str, Any]) -> dict[str, Any]:
        parts: list[str] = []
        if ev.get("cover_changed"):
            parts.append("смена обложки")
        d_delta = int(ev.get("desc_delta") or 0)
        if d_delta != 0:
            parts.append(f"описание {'+' if d_delta > 0 else ''}{d_delta} симв.")
        s_delta = int(ev.get("specs_delta") or 0)
        if s_delta != 0:
            parts.append(f"хар-ки {'+' if s_delta > 0 else ''}{s_delta}")
        aid = str(ev.get("nm_id") or "")
        brand_lbl = str(ev.get("brand") or art_map.get(aid, {}).get("brand") or aid)
        return {
            "nm_id": int(aid) if aid.isdigit() else aid,
            "brand": brand_lbl,
            "date": str(ev.get("metric_date") or ""),
            "cover_changed": bool(ev.get("cover_changed")),
            "desc_delta": d_delta,
            "specs_delta": s_delta,
            "summary": ", ".join(parts) or "обновление контента",
        }

    vis_comp_set = set(vis_comp_ids)
    our_events = [_format_event(ev) for ev in (content_events or []) if str(ev.get("nm_id") or "") == our_id]
    peer_events = [_format_event(ev) for ev in (content_events or []) if str(ev.get("nm_id") or "") in vis_comp_set]
    suggested_date = our_events[-1]["date"] if our_events else ""
    suggested_summary = "; ".join(f"{e['date']}: {e['summary']}" for e in our_events[-3:]) if our_events else ""
    content_events_meta = {
        "our": our_events,
        "peers": peer_events,
        "suggested_date": suggested_date,
        "suggested_summary": suggested_summary,
    }

    queries_data = _analyze_queries(
        payload,
        our_id,
        vis_comp_ids,
        art_map,
        traits,
        set(ctx["excluded_queries"]),
        req_query_mode,
        benchmark_mode,
        ads_raw=ads_raw,
        target_drr_pct=ctx.get("target_drr_pct"),
    )

    # 1. Диагноз / Итог А -> Б.
    comp_parts = []
    if comp_agg_cur["count"] > 0:
        if our_cur["ctr"] is not None and bench_vals.get("ctr") is not None:
            comp_parts.append(f"CTR {_fmt_pct(our_cur['ctr'], 2)} против {_fmt_pct(bench_vals['ctr'], 2)} ({_fmt_pp_delta(our_cur['ctr'], bench_vals['ctr'], 2)})")
        if our_cur["cr_cart"] is not None and bench_vals.get("cr_cart") is not None:
            comp_parts.append(f"CR корзины {_fmt_pct(our_cur['cr_cart'], 2)} против {_fmt_pct(bench_vals['cr_cart'], 2)} ({_fmt_pp_delta(our_cur['cr_cart'], bench_vals['cr_cart'], 2)})")
        if our_cur["cr_order"] is not None and bench_vals.get("cr_order") is not None:
            comp_parts.append(f"CR заказа {_fmt_pct(our_cur['cr_order'], 2)} против {_fmt_pct(bench_vals['cr_order'], 2)} ({_fmt_pp_delta(our_cur['cr_order'], bench_vals['cr_order'], 2)})")
        if our_cur["orders"] is not None and bench_vals.get("orders") is not None:
            comp_parts.append(f"заказы {_fmt_int(our_cur['orders'])} против {_fmt_num(bench_vals['orders'], 1)} у эталона")

    # Оценка узкого места без выдумывания причин.
    bottlenecks: list[str] = []
    if our_cur["ctr"] is not None and bench_vals.get("ctr") is not None and (our_cur["ctr"] - bench_vals["ctr"]) < -0.5 and lvl_ctr_vs_bench["level"] != "description":
        bottlenecks.append("CTR ниже эталона (верх воронки / обложка или трафик)")
    if our_cur["impressions"] is not None and bench_vals.get("impressions") and our_cur["impressions"] < bench_vals["impressions"] * 0.7:
        bottlenecks.append("существенно ниже показы (видимость)")
    if our_cur["cr_cart"] is not None and bench_vals.get("cr_cart") is not None and (our_cur["cr_cart"] - bench_vals['cr_cart']) < -1.0 and lvl_cart_vs_bench["level"] != "description":
        bottlenecks.append("конверсия в корзину ниже эталона")
    if our_cur["cr_order"] is not None and bench_vals.get("cr_order") is not None and (our_cur["cr_order"] - bench_vals['cr_order']) < -2.0 and lvl_order_vs_bench["level"] != "description":
        bottlenecks.append("конверсия корзина → заказ ниже эталона")

    def _dyn_line(snap_new: dict[str, Any], snap_old: dict[str, Any], d_new: int | None, d_old: int | None, use_daily: bool) -> str:
        items_d = []
        for lbl, key in (("показы", "impressions"), ("переходы", "clicks"), ("корзины", "carts"), ("заказы", "orders")):
            if use_daily:
                vn = snap_new["per_day"].get(key)
                vo = snap_old["per_day"].get(key)
                if vn is not None and vo is not None:
                    items_d.append(f"{lbl}/день {_fmt_rel_change(vn, vo, '', is_int=False)}")
            else:
                vn = snap_new.get(key)
                vo = snap_old.get(key)
                if vn is not None and vo is not None:
                    items_d.append(f"{lbl} {_fmt_rel_change(vn, vo, '', is_int=True)}")
        return "; ".join(items_d)

    peer_events_note = (
        " Автоснимки конкурентов: "
        + "; ".join(f"{e['brand']} ({e['date']}: {e['summary']})" for e in peer_events[:3])
        + "."
        if peer_events
        else ""
    )

    if effective_mode == "point_ab" and our_a and period_a:
        our_dyn_str = _dyn_line(our_cur, our_a, period_cur["days"], period_a["days"], ab_length_mismatch)
        ab_rate_parts = []
        if our_cur["cr_cart"] is not None and our_a["cr_cart"] is not None:
            ab_rate_parts.append(f"CR в корзину {_fmt_pct(our_a['cr_cart'])} → {_fmt_pct(our_cur['cr_cart'])} ({_fmt_pp_delta(our_cur['cr_cart'], our_a['cr_cart'])})")
        if our_cur["cr_order"] is not None and our_a["cr_order"] is not None:
            ab_rate_parts.append(f"CR в заказ {_fmt_pct(our_a['cr_order'])} → {_fmt_pct(our_cur['cr_order'])} ({_fmt_pp_delta(our_cur['cr_order'], our_a['cr_order'])})")

        peer_dyn_text = ""
        if common_peers_a_agg and common_peers_b_agg and peer_comp_info:
            cnt_c = len(peer_comp_info["common_peer_ids"])
            pa_ord = common_peers_a_agg["per_day_simple"]["orders"] if ab_length_mismatch else common_peers_a_agg["simple"].get("orders")
            pb_ord = common_peers_b_agg["per_day_simple"]["orders"] if ab_length_mismatch else common_peers_b_agg["simple"].get("orders")
            pa_cart = common_peers_a_agg["per_day_simple"]["carts"] if ab_length_mismatch else common_peers_a_agg["simple"].get("carts")
            pb_cart = common_peers_b_agg["per_day_simple"]["carts"] if ab_length_mismatch else common_peers_b_agg["simple"].get("carts")
            p_bits = []
            if pb_cart is not None and pa_cart is not None:
                p_bits.append(f"ср. корзин {_fmt_rel_change(pb_cart, pa_cart, '', is_int=False)}")
            if pb_ord is not None and pa_ord is not None:
                p_bits.append(f"ср. заказов {_fmt_rel_change(pb_ord, pa_ord, '', is_int=False)}")
            peer_dyn_text = f"Общие конкуренты ({cnt_c} SKU): " + (", ".join(p_bits) if p_bits else "нет данных") + "."
        else:
            peer_dyn_text = "Общих конкурентов между А и Б нет — динамика выбранной группы конкурентов не рассчитывается."

        if ctx["changes_summary"]:
            effect_note = f"Зафиксированные изменения: «{ctx['changes_summary']}»" + (f" от {ctx['changes_date']}." if ctx["changes_date"] else ".")
        elif our_events:
            effect_note = f"В автоснимках зафиксированы изменения нашего SKU ({suggested_summary}), но гипотеза в паспорте вручную не заполнена — связывать динамику с причиной без описания нельзя."
        else:
            effect_note = "Изменения и даты правок в паспорте не заполнены — связывать динамику с конкретной работой нельзя."

        diag_text = (
            f"Точка А ({period_a['label']}) → Точка Б ({period_cur['label']}): {our_dyn_str}. "
            + ("; ".join(ab_rate_parts) + ". " if ab_rate_parts else "")
            + peer_dyn_text
            + peer_events_note
            + (f" Текущий срез против эталона ({benchmark_label}): {'; '.join(comp_parts)}." if comp_parts else "")
            + f" {effect_note}"
        ).strip()
        diag_label = "Итог А → Б"
        diag_level = lvl_dyn_cart if (our_cur["orders"] or 0) < 30 else lvl_dyn_order
    else:
        prev_dyn_str = _dyn_line(our_cur, our_prev, period_cur["days"], period_cur["prev_days"], period_length_mismatch) if has_our_prev else ""
        prev_rate_bits = []
        if has_our_prev:
            if our_cur["cr_cart"] is not None and our_prev["cr_cart"] is not None:
                prev_rate_bits.append(f"CR в корзину {_fmt_pct(our_prev['cr_cart'])} → {_fmt_pct(our_cur['cr_cart'])} ({_fmt_pp_delta(our_cur['cr_cart'], our_prev['cr_cart'])})")
            if our_cur["cr_order"] is not None and our_prev["cr_order"] is not None:
                prev_rate_bits.append(f"CR в заказ {_fmt_pct(our_prev['cr_order'])} → {_fmt_pct(our_cur['cr_order'])} ({_fmt_pp_delta(our_cur['cr_order'], our_prev['cr_order'])})")

        diag_parts = []
        if comp_parts:
            diag_parts.append(f"Эталон ({benchmark_label}): " + "; ".join(comp_parts) + ".")
        if prev_dyn_str:
            prefix = f"К пред. периоду ({period_cur['prev_label']} → {period_cur['label']})"
            if period_length_mismatch:
                prefix += " в среднем за день"
            diag_parts.append(f"{prefix}: {prev_dyn_str}" + (f"; {', '.join(prev_rate_bits)}" if prev_rate_bits else "") + ".")
        if bottlenecks:
            diag_parts.append("Сигнальные зоны: " + "; ".join(bottlenecks) + ". Причина по одной выгрузке не установлена.")
        else:
            diag_parts.append("Явных подтверждённых просадок к эталону не выделено или объём недостаточен; смотреть детали по запросам.")
        if our_events and not ctx["changes_summary"]:
            diag_parts.append(f"Автоснимки нашего SKU: {suggested_summary}.")
        if peer_events_note:
            diag_parts.append(peer_events_note.strip())
        diag_text = " ".join(diag_parts)
        diag_label = "Диагноз"
        diag_level = lvl_cart_vs_bench

    # 2. Достоверность.
    rel_notes: list[str] = []
    if ambiguity_warning:
        rel_notes.append(ambiguity_warning)
    if missing_baseline:
        rel_notes.append("Запрошен режим А → Б, но базовый отчёт Точки А не найден или не содержит наш SKU — показан первичный разбор А.")
    rel_notes.append(
        f"Объём нашего SKU ({period_cur['label']}): показы {_fmt_int(our_cur['impressions'])}, переходы {_fmt_int(our_cur['clicks'])}, "
        f"корзины {_fmt_int(our_cur['carts'])}, заказы {_fmt_int(our_cur['orders'])}."
    )
    rel_notes.append(
        f"CTR: {lvl_ctr_vs_bench['label']} ({lvl_ctr_vs_bench['reason']}); "
        f"CR корзины: {lvl_cart_vs_bench['label']} ({lvl_cart_vs_bench['reason']}); "
        f"CR заказа: {lvl_order_vs_bench['label']} ({lvl_order_vs_bench['reason']})."
    )
    if period_cur["incomplete_end_day"]:
        rel_notes.append(
            f"Конец периода ({period_cur['end']}) совпадает или позже даты выгрузки МСК ({period_cur['upload_date_msk']}) — последний день считать потенциально неполным."
        )
    if period_a and period_a["incomplete_end_day"]:
        rel_notes.append(f"Точка А ({period_a['end']}) также включает день выгрузки МСК — день потенциально неполный.")
    if effective_mode == "point_ab" and ab_length_mismatch and period_a:
        rel_notes.append(
            f"Длина периодов отличается (А: {period_a['days']} дн., Б: {period_cur['days']} дн.) — количества сравниваются в среднем за день; это не устраняет сезонность и дни недели."
        )
    elif period_length_mismatch:
        rel_notes.append(
            f"Длина текущего ({period_cur['days']} дн.) и предыдущего ({period_cur['prev_days']} дн.) периодов различается — количества приведены к среднему за день."
        )
    if ads_summary and ads_summary["period_mismatch"]:
        dp = ads_summary["data_period"]
        rel_notes.append(
            f"Даты в прикреплённой статистике РК ({dp.get('start') or '—'}..{dp.get('end') or '—'}) не совпадают с периодом отчёта — оценивать с осторожностью."
        )
    if peer_comp_info:
        rel_notes.append(peer_comp_info["summary_text"])
    if our_cur["non_cohort_orders_gt_carts"] or (cmp_old and cmp_old["non_cohort_orders_gt_carts"]):
        rel_notes.append("Заказы превышают корзины за период — события относятся к разным когортам покупателей; значение не сглаживалось.")
    if our_cur["buyouts"] is not None:
        transit_note = f" В пути по данным складов: к клиенту {_fmt_int(our_wh['to_client'])} шт., от клиента {_fmt_int(our_wh['from_client'])} шт." if our_wh["has_rows"] else ""
        rel_notes.append(f"Выкуп ({_fmt_pct(our_cur['buyout_pct'], 2)}) считать предварительным без подтверждения зрелости когорты.{transit_note}")
    if comp_agg_cur["count"] > 0:
        rel_notes.append(
            f"Конкуренты ({comp_agg_cur['count']} SKU): простое среднее CR в корзину {_fmt_pct(comp_agg_cur['simple'].get('cr_cart'))}, "
            f"взвешенный по суммам событий {_fmt_pct(comp_agg_cur['weighted'].get('cr_cart'))}."
        )
    reliability_text = " ".join(rel_notes)

    # 3. Позиция / Воронка и позиция.
    pos_parts = []
    if our_cur["avg_position"] is not None and bench_vals.get("avg_position") is not None:
        pos_parts.append(f"Общая ср. позиция в поиске: {_fmt_num(our_cur['avg_position'], 1)} против {_fmt_num(bench_vals['avg_position'], 1)} у эталона (общая позиция не подменяет позиции по конкретным запросам).")
    elif our_cur["avg_position"] is not None:
        pos_parts.append(f"Общая ср. позиция в поиске: {_fmt_num(our_cur['avg_position'], 1)}.")

    if effective_mode == "point_ab" and our_a:
        if our_a["avg_position"] is not None and our_cur["avg_position"] is not None:
            pos_parts.append(f"Динамика общей позиции А → Б: {_fmt_num(our_a['avg_position'], 1)} → {_fmt_num(our_cur['avg_position'], 1)}.")
    elif has_our_prev and our_prev["avg_position"] is not None and our_cur["avg_position"] is not None:
        pos_parts.append(f"К предыдущему периоду: {_fmt_num(our_prev['avg_position'], 1)} → {_fmt_num(our_cur['avg_position'], 1)}.")

    pos_parts.append(
        f"Воронка по пересчёту из штук: CTR {_fmt_pct(our_cur['ctr'])}, CR корзины {_fmt_pct(our_cur['cr_cart'])}, "
        f"CR заказа (из корзины) {_fmt_pct(our_cur['cr_order'])}, сквозная переход → заказ {_fmt_pct(our_cur['click_to_order'])}."
    )
    if ads_summary:
        ac = ads_summary["cur"]
        drr_bit = (
            f", ДРР РК {_fmt_pct(ac['drr_ads'], 1)}"
            if ac["drr_ads"] is not None
            else (f", оценка ДРР от всей выручки {_fmt_pct(ac['tacos_est'], 1)}" if ac["tacos_est"] is not None else "")
        )
        plan_bit = f" (план {_fmt_pct(ac['target_drr_pct'], 1)})" if ac["target_drr_pct"] is not None else ""
        pos_parts.append(
            f"Статистика РК ({ads_summary['source_label']}): расход {_fmt_rub(ac['spend'])}, "
            f"клики {_fmt_int(ac['clicks'])} (CPC {_fmt_rub(ac['cpc']) if ac['cpc'] is not None else '—'}), "
            f"корзины {_fmt_int(ac['carts'])}, заказы {_fmt_int(ac['orders'])}{drr_bit}{plan_bit}."
        )
    if queries_data["our_present_queries"] == 0:
        pos_parts.append("В таблице запросов с заказами нет строк нашего SKU: это не доказывает отсутствие индексации, показов или нулевой трафик.")
    elif queries_data["our_shared_queries"] == 0:
        pos_parts.append("По общим запросам с видимыми конкурентами у нашего SKU недостаточно переходов для расчёта потерь CR.")
    position_text = " ".join(pos_parts)

    # 4. Цена и СПП.
    price_parts = []
    if our_cur["price_min"] is not None:
        if our_cur["price_differs_by_size"]:
            price_parts.append(f"Цена продавца со скидкой: {_fmt_rub(our_cur['price_min'])}–{_fmt_rub(our_cur['price_max'])} (различается по размерам).")
        else:
            price_parts.append(f"Цена продавца со скидкой: {_fmt_rub(our_cur['price_min'])}.")
    if our_cur["price_median"] is not None:
        bench_med = bench_vals.get("price_median")
        if bench_med is not None:
            price_parts.append(f"Медианная цена покупателя: {_fmt_rub(our_cur['price_median'])} против {_fmt_rub(bench_med)} у эталона.")
        else:
            price_parts.append(f"Медианная цена покупателя: {_fmt_rub(our_cur['price_median'])}.")

    if our_cur["spp_gap_pct"] is not None:
        bench_spp = bench_vals.get("spp_gap_pct")
        spp_cmp = f" против {_fmt_pct(bench_spp, 1)} у эталона" if bench_spp is not None else ""
        size_warn = " (внимание: цена продавца отличается по размерам)" if our_cur["price_differs_by_size"] else ""
        price_parts.append(
            f"Расчётная оценка разницы цен: {_fmt_pct(our_cur['spp_gap_pct'], 1)}{spp_cmp}; фактическую СПП не подтверждает{size_warn}."
        )
    if ctx["wallet_price_our"] is not None:
        price_parts.append(f"Полка (цена с кошельком WB, введена вручную): {_fmt_rub(ctx['wallet_price_our'])}.")
    else:
        price_parts.append("Цена с кошельком WB отсутствует в выгрузке; восстанавливать её из оценки разницы цен нельзя.")

    if effective_mode == "point_ab" and our_a and our_a["price_median"] is not None and our_cur["price_median"] is not None:
        price_parts.append(f"Динамика медианной цены А → Б: {_fmt_rel_change(our_cur['price_median'], our_a['price_median'], ' ₽')}.")
    if role_profile == "content_ads":
        price_parts.append("Для профиля менеджера контента/РК цена не переводится в задачи по изменению цены.")
    price_text = " ".join(price_parts)

    # 5. Что делаем (2–4 задачи строго в зоне ответственности выбранной роли).
    tasks: list[str] = []
    top_seo_missing = [
        q for q in queries_data["items"]
        if q["priority"] in (1, 2)
        and q["seo_status"] in ("missing", "partial")
        and not q["fit_conflict"]
        and not q["type_conflict"]
        and not q.get("attr_conflict")
        and not q.get("is_comp_brand_or_sku")
    ]
    top_priority_queries = [
        q["query"]
        for q in queries_data["items"]
        if q["priority"] in (1, 2)
        and not q["fit_conflict"]
        and not q["type_conflict"]
        and not q.get("attr_conflict")
        and not q.get("is_comp_brand_or_sku")
    ][:3]

    if not traits["card_text_loaded"]:
        tasks.append(
            "Текст описания и характеристики карточки не загружены с WB CDN → нажать «Обновить WB», чтобы выполнить автоматическую сверку SEO по приоритетным запросам."
        )
    elif top_seo_missing:
        q_names = ", ".join(f"«{q['query']}»" for q in top_seo_missing[:3])
        miss_words = sorted({w for q in top_seo_missing[:3] for w in q["missing_tokens"]})[:6]
        tasks.append(
            f"По запросам {q_names} в карточке отсутствуют слова ({', '.join(miss_words)}) → проверить название, описание и характеристики и естественно добавить релевантные формулировки без дублей. Зафиксировать изменения; через 7 полных дней сравнить переходы и CR в корзину."
        )
    elif top_priority_queries:
        q_names = ", ".join(f"«{q}»" for q in top_priority_queries[:3])
        tasks.append(
            f"По приоритетным запросам {q_names} проверить соответствие характеристик и позиций в выдаче; при расхождении скорректировать заполненные поля карточки. Контроль через 7 полных дней по переходам и позициям."
        )

    # Задача по статистике РК: предметная при загруженных данных, либо запрос выгрузки при отсутствии.
    if ads_summary:
        ac = ads_summary["cur"]
        drr_ref = ac["drr_ads"] if ac["drr_ads"] is not None else ac["tacos_est"]
        drr_lbl = "ДРР РК" if ac["drr_ads"] is not None else "оценочный ДРР к карточке"
        drr_part = f"{drr_lbl} {_fmt_pct(drr_ref, 1)}" if drr_ref is not None else f"расход {_fmt_rub(ac['spend'])}, заказов РК {ac['orders']}"
        if ac["target_drr_pct"] is not None:
            drr_part += f" при плане {_fmt_pct(ac['target_drr_pct'], 1)}"

        if ads_summary["waste_queries"]:
            waste_names = ", ".join(f"«{w['query']}» ({_fmt_int(w['spend'])} ₽)" for w in ads_summary["waste_queries"][:3])
            tasks.append(
                f"По данным РК ({drr_part}, CPC {_fmt_rub(ac['cpc']) if ac['cpc'] is not None else '—'}) без корзин и заказов идут фразы {waste_names} "
                f"→ проверить релевантность выдачи и при несоответствии перенести в минус; повторный контроль через 3 и 7 полных дней."
            )
        elif ads_summary["waste_campaigns"]:
            w_camps = ", ".join(f"«{c['name']}» ({_fmt_int(c['spend'])} ₽)" for c in ads_summary["waste_campaigns"][:2])
            tasks.append(
                f"По данным РК ({drr_part}) кампании {w_camps} расходуют бюджет без корзин и заказов "
                f"→ проверить ставки и кластеры или ограничить открутку до уточнения семантики; контроль через 3 и 7 полных дней."
            )
        elif ac["drr_status"] == "above_target":
            tasks.append(
                f"Фактический {drr_part} выше цели → оптимизировать неэффективные кластеры и ставки без увеличения дневного бюджета; "
                f"оценить CPC и ДРР через 3 и 7 полных дней."
            )
        elif ads_summary["best_queries"]:
            b_names = ", ".join(f"«{b['query']}» ({b['orders']} зак.)" for b in ads_summary["best_queries"][:3])
            tasks.append(
                f"По данным РК ({drr_part}) заказы приносят фразы {b_names} "
                f"→ удерживать конкурентные позиции в рамках планового ДРР и проверять смежные кластеры; контроль через 3 и 7 полных дней."
            )
        else:
            tasks.append(
                f"По данным РК ({drr_part}, кликов {ac['clicks']}, корзин {ac['carts']}, заказов {ac['orders']}): "
                + (
                    "догрузить детализацию по ключевым фразам и зафиксировать плановый ДРР в паспорте до изменения ставок."
                    if ac["target_drr_pct"] is None
                    else "корректировать ставки точечно по кампаниям в пределах планового ДРР с контролем через 3 и 7 полных дней."
                )
            )
    else:
        rk_focus = ", ".join(f"«{q}»" for q in top_priority_queries[:3]) if top_priority_queries else "ключевым кластерам карточки"
        tasks.append(
            f"Выгрузить собственную статистику РК за сопоставимые периоды по {rk_focus}: сверить расходы, CPC, клики, корзины, заказы и ДРР. На основе этих данных (не по одной общей выгрузке) выделить кластеры с падением CR или ростом трафика; повторная оценка через 3 полных дня и 7 полных дней."
        )

    # Задача по обложке / воронке внутри карточки только при сигнале и без автоматического назначения пересъёмки.
    if our_cur["ctr"] is not None and bench_vals.get("ctr") is not None and (our_cur["ctr"] - bench_vals["ctr"]) < -0.5 and lvl_ctr_vs_bench["level"] != "description":
        tasks.append(
            f"CTR ниже эталона ({_fmt_pct(our_cur['ctr'])} против {_fmt_pct(bench_vals['ctr'])}) → сформулировать гипотезу по первому фото (после проверки рекламных источников и позиций) и провести контролируемый A/B-тест обложки. Критерий проверки: CTR и переходы через 7 полных дней."
        )
    elif our_cur["cr_cart"] is not None and bench_vals.get("cr_cart") is not None and (our_cur["cr_cart"] - bench_vals["cr_cart"]) < -1.0 and lvl_cart_vs_bench["level"] != "description":
        tasks.append(
            f"CR в корзину ниже эталона ({_fmt_pct(our_cur['cr_cart'])} против {_fmt_pct(bench_vals['cr_cart'])}) → проверить инфографику, размерную сетку, отзывы и сравнить с сильными конкурентами. После правки зафиксировать дату и оценить CR в корзину через 7 полных дней."
        )

    # Расширенные задачи для профиля full_owner (склады и цена).
    if role_profile == "full_owner":
        if our_wh["has_rows"] and our_wh["wb_stock"] < max(10, int(our_wh["own_stock"] * 0.25)):
            tasks.append(
                f"На складах WB {_fmt_int(our_wh['wb_stock'])} шт. против {_fmt_int(our_wh['own_stock'])} шт. на своём складе (ср. доставка {_fmt_num(our_cur['delivery_hours'], 0)} ч) → проверить остатки востребованных размеров и спланировать отгрузку на региональные склады WB; контроль через 7 полных дней по сроку доставки и CR в заказ."
            )
        if our_cur["price_median"] is not None and bench_vals.get("price_median") is not None and our_cur["price_median"] > bench_vals["price_median"] * 1.1:
            tasks.append(
                f"Медианная цена выше эталона ({_fmt_rub(our_cur['price_median'])} против {_fmt_rub(bench_vals['price_median'])}) → проверить юнит-экономику, участие в акциях и влияние цены на CR в заказ до любых изменений цены; критерий проверки — заказы и маржинальность через 7 полных дней."
            )
    else:
        if not ctx["changes_summary"] or not ctx["changes_date"]:
            tasks.append(
                "Зафиксировать в паспорте разбора ответственного, точный список внесённых правок и дату изменения, чтобы следующую Точку Б оценивать относительно конкретных действий через 3 и 7 полных дней."
            )

    tasks = tasks[:4]
    what_we_do_text = "\n".join(f"{idx}. {t}" for idx, t in enumerate(tasks, 1))

    # 6. Чего не делаем (конкретные стоп-правила текущего кейса).
    stop_items: list[str] = []
    if not ads_summary:
        stop_items.append(
            "Не назначать конкретные ставки, прибавку бюджета или минусацию запросов по одной выгрузке «Сравнение карточек» без собственной статистики РК и планового ДРР."
        )
    elif ctx["target_drr_pct"] is None:
        stop_items.append(
            "Не повышать ставки и дневной бюджет без заданного планового ДРР (сейчас плановый ДРР в паспорте не указан)."
        )
    else:
        stop_items.append(
            "Не масштабировать бюджет на кластеры и кампании с ДРР выше планового или нулевыми корзинами."
        )
    if ctx["photo_confirmed_ok"]:
        stop_items.append("Не ставить пересъёмку без выявленного недостатка: соответствие фото реальному товару подтверждено.")
    else:
        stop_items.append("Не назначать замену главного фото или пересъёмку автоматически без проверки рекламного трафика и гипотезы по воронке.")
    if queries_data["our_present_queries"] == 0:
        stop_items.append("Не считать отсутствие строк нашего SKU в таблице запросов нулевым трафиком или отсутствием индексации.")
    if effective_mode == "point_ab" and peer_comp_info and set(peer_comp_info["peers_a"]) != set(peer_comp_info["peers_b"]):
        stop_items.append("Не трактовать изменение среднего при смене состава конкурентов как динамику прежней группы.")
    if not ctx["changes_summary"] or not ctx["changes_date"]:
        stop_items.append("Не приписывать динамику конкретным действиям без зафиксированных сведений и дат изменений.")
    if period_length_mismatch or ab_length_mismatch:
        stop_items.append("Не сравнивать количества напрямую между периодами разной длительности (использовать среднедневные значения).")
    stop_items.append("Не использовать расчётную разницу цен как подтверждение фактической СПП и не считать незрелый выкуп окончательным итогом.")
    if role_profile == "content_ads":
        stop_items.append("Не ставить менеджеру контента/РК задачи по изменению цены, поставкам и логистике.")
    what_not_text = " ".join(stop_items)

    # 7. Кто и когда.
    owner_txt = ctx["owner"] or "Не назначен"
    ch_date = _parse_iso_date(ctx["changes_date"])
    if ch_date:
        d3 = (ch_date + timedelta(days=3)).isoformat()
        d7 = (ch_date + timedelta(days=7)).isoformat()
        dates_txt = f"Дата изменений: {ch_date.isoformat()}. Предварительный контроль (+3 полных дня): {d3}; повторный замер (+7 полных дней): {d7}."
    else:
        dates_txt = "Дата изменений: не назначена. После внесения правок — предварительный контроль через 3 полных дня, повторный замер Точки Б через 7 полных дней (организационный ориентир, не гарантия достаточности выборки)."
    open_q = []
    if not ctx["changes_summary"]:
        open_q.append("что меняли")
    if ctx["wallet_price_our"] is None:
        open_q.append("цена с кошельком WB")
    if not ads_summary:
        open_q.append("статистика РК")
    if ctx["target_drr_pct"] is None:
        open_q.append("плановый ДРР")
    open_txt = ", ".join(open_q) if open_q else "ключевые вводные заполнены"
    who_when_text = f"Ответственный: {owner_txt} (профиль: {'Контент / SEO / РК' if role_profile == 'content_ads' else 'Все рычаги'}). {dates_txt} Открытые данные: {open_txt}."

    fields = [
        {"key": "diagnosis", "label": diag_label, "text": diag_text, "level": diag_level["level"], "level_label": diag_level["label"]},
        {"key": "reliability", "label": "Достоверность", "text": reliability_text, "level": "preliminary" if (period_cur["incomplete_end_day"] or period_length_mismatch or ab_length_mismatch) else diag_level["level"], "level_label": "Ограничения" if (period_cur["incomplete_end_day"] or period_length_mismatch or ab_length_mismatch) else "Контроль"},
        {"key": "position", "label": "Воронка и позиция" if effective_mode == "point_ab" else "Позиция", "text": position_text, "level": lvl_ctr_vs_bench["level"], "level_label": lvl_ctr_vs_bench["label"]},
        {"key": "price_spp", "label": "Цена и СПП", "text": price_text, "level": "description", "level_label": "Оценка"},
        {"key": "what_do", "label": "Что делаем", "text": what_we_do_text, "level": "confirmed", "level_label": f"{len(tasks)} задачи"},
        {"key": "what_not", "label": "Чего не делаем", "text": what_not_text, "level": "description", "level_label": "Стоп-правила"},
        {"key": "who_when", "label": "Кто и когда", "text": who_when_text, "level": "description", "level_label": owner_txt},
    ]

    # Короткий итог из 3 обязательных частей (раздел 11).
    short_comp = (
        "; ".join(comp_parts) + f" (эталон: {benchmark_label}, простое среднее; взвеш. CR корзины конк.: {_fmt_pct(comp_agg_cur['weighted'].get('cr_cart'))})."
        if comp_parts
        else "Нет видимых конкурентов с заполненными метриками."
    )
    if effective_mode == "point_ab" and our_a and period_a:
        daily_sfx = " (в среднем за день)" if ab_length_mismatch else ""
        short_dyn = f"А → Б ({period_a['label']} → {period_cur['label']}){daily_sfx}: {_dyn_line(our_cur, our_a, period_cur['days'], period_a['days'], ab_length_mismatch)}."
    elif has_our_prev:
        daily_sfx = " (в среднем за день)" if period_length_mismatch else ""
        short_dyn = f"К пред. периоду ({period_cur['prev_label']} → {period_cur['label']}){daily_sfx}: {_dyn_line(our_cur, our_prev, period_cur['days'], period_cur['prev_days'], period_length_mismatch)}."
    else:
        short_dyn = "Предыдущий период в выгрузке не заполнен и Точка А не выбрана."

    return {
        "meta": {
            "report_id": report.get("id"),
            "our_article_id": our_id,
            "our_brand": our_art.get("brand") or "",
            "our_name": our_art.get("name") or "",
            "our_subject": our_art.get("subject") or "",
            "analysis_mode": effective_mode,
            "requested_analysis_mode": req_analysis_mode,
            "role_profile": role_profile,
            "benchmark_mode": benchmark_mode,
            "benchmark_label": benchmark_label,
            "query_mode": queries_data["mode"],
            "card_text_loaded": traits["card_text_loaded"],
            "card_desc_missing": traits["card_desc_missing"],
            "wb_ads_api_configured": wb_ads_api_configured,
            "ambiguity_warning": ambiguity_warning,
            "missing_baseline": missing_baseline,
            "baseline_report_id": baseline_report.get("id") if (effective_mode == "point_ab" and baseline_report) else None,
            "baseline_period": period_a["label"] if period_a else None,
            "period_cur": period_cur,
            "period_a": period_a,
            "incomplete_end_day": period_cur["incomplete_end_day"],
            "baseline_incomplete_end_day": period_a["incomplete_end_day"] if period_a else False,
            "period_length_mismatch": period_length_mismatch,
            "ab_length_mismatch": ab_length_mismatch,
            "peer_composition": peer_comp_info,
            "in_transit": our_wh,
            "content_events": content_events_meta,
        },
        "context": ctx,
        "ads": ads_summary,
        "metrics_summary": {
            "our_cur": our_cur,
            "our_prev": our_prev if has_our_prev else None,
            "our_a": our_a,
            "benchmark": bench_vals,
            "peers_simple": comp_agg_cur["simple"],
            "peers_weighted": comp_agg_cur["weighted"],
            "common_peers_a": common_peers_a_agg,
            "common_peers_b": common_peers_b_agg,
            "sufficiency": {
                "ctr_vs_bench": lvl_ctr_vs_bench,
                "cr_cart_vs_bench": lvl_cart_vs_bench,
                "cr_order_vs_bench": lvl_order_vs_bench,
                "buyout": lvl_buyout,
                "dyn_ctr": lvl_dyn_ctr,
                "dyn_cr_cart": lvl_dyn_cart,
                "dyn_cr_order": lvl_dyn_order,
            },
        },
        "short_summary": {
            "competitors": short_comp,
            "our_dynamics": short_dyn,
            "tasks": tasks,
        },
        "fields": fields,
        "queries": queries_data,
    }
