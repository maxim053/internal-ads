"""Единый парсер выгрузок Wildberries «Сравнение карточек» (CSV и XLSX)."""
from __future__ import annotations

import csv
from datetime import date
import hashlib
from io import BytesIO, StringIO
from pathlib import Path
import re
from typing import Any
import zipfile

from openpyxl import load_workbook

MAX_UNPACKED_BYTES = 50 * 1024 * 1024

INFO_FIELDS = {
    "Название": "name",
    "Категория": "category",
    "Предмет": "subject",
    "Дата создания": "created",
    "Бренд": "brand",
    "Статус продвижения": "promo",
}


def format_raw_and_number(val: Any) -> tuple[str, int | float | None]:
    """Приводит ячейку CSV/XLSX к строковому отображению и числовому значению для расчётов."""
    if val is None:
        return "", None
    if isinstance(val, bool):
        return ("Есть" if val else "Нет"), (1 if val else 0)
    if isinstance(val, (int, float)):
        num = int(val) if isinstance(val, int) or float(val).is_integer() else round(float(val), 4)
        if isinstance(num, float):
            raw = str(num).rstrip("0").rstrip(".")
        else:
            raw = str(num)
        return raw, num

    s = str(val).strip()
    if s in ("", "-", "—"):
        return s, None

    # Длительность вида "1д 15ч" переводим в часы для числовых сравнений и ранжирования.
    m = re.match(r"^(\d+)д\s*(\d+)ч$", s)
    if m:
        return s, int(m.group(1)) * 24 + int(m.group(2))

    s_num = s.replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        if "." in s_num:
            f = float(s_num)
            return s, int(f) if f.is_integer() and "." not in s and "," not in s else f
        return s, int(s_num)
    except ValueError:
        return s, None


def _cell_str(val: Any) -> str:
    raw, _ = format_raw_and_number(val)
    return raw if isinstance(val, (int, float)) and not isinstance(val, bool) else ("" if val is None else str(val).strip())


def _parse_period_dates(period_label: str) -> tuple[date | None, date | None]:
    if not period_label:
        return None, None
    iso_matches = re.findall(r"\b(\d{4}-\d{2}-\d{2})\b", period_label)
    if iso_matches:
        start = date.fromisoformat(iso_matches[0])
        end = date.fromisoformat(iso_matches[-1])
        return start, end
    ru_matches = re.findall(r"\b(\d{2})\.(\d{2})\.(\d{4})\b", period_label)
    if ru_matches:
        start = date(int(ru_matches[0][2]), int(ru_matches[0][1]), int(ru_matches[0][0]))
        end = date(int(ru_matches[-1][2]), int(ru_matches[-1][1]), int(ru_matches[-1][0]))
        return start, end
    return None, None


def _decode_csv_text(data_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return data_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("Не удалось прочитать кодировку CSV (ожидается UTF-8 или Windows-1251).")


def _detect_csv_delimiter(text: str) -> str:
    sample_lines = [ln for ln in text.splitlines()[:10] if ln.strip()]
    head = "\n".join(sample_lines)
    if head.count(";") > head.count(","):
        return ";"
    return ","


def _read_csv_sections(data_bytes: bytes) -> tuple[dict, list[Any], list[list[Any]], list[Any], list[list[Any]], list[Any], list[list[Any]]]:
    text = _decode_csv_text(data_bytes)
    delim = _detect_csv_delimiter(text)
    rows = list(csv.reader(StringIO(text), delimiter=delim))

    meta_rows: list[list[Any]] = []
    metrics_header: list[Any] = []
    metrics_rows: list[list[Any]] = []
    queries_header: list[Any] = []
    queries_rows: list[list[Any]] = []
    warehouses_header: list[Any] = []
    warehouses_rows: list[list[Any]] = []

    section = "meta"
    for row in rows:
        if not row or all(str(c).strip() == "" for c in row):
            continue
        first = str(row[0]).strip()
        if first.startswith("Отчёт «Сравнение карточек»: Показатели"):
            section = "mh"
            continue
        if first.startswith("Отчёт «Сравнение карточек»: Поисковые запросы"):
            section = "qh"
            continue
        if first.startswith("Отчёт «Сравнение карточек»: Склады"):
            section = "wh"
            continue

        if section == "meta":
            meta_rows.append(row)
        elif section == "mh":
            metrics_header = [str(c).strip() for c in row]
            section = "m"
        elif section == "m":
            metrics_rows.append(row)
        elif section == "qh":
            queries_header = [str(c).strip() for c in row]
            section = "q"
        elif section == "q":
            queries_rows.append(row)
        elif section == "wh":
            warehouses_header = [str(c).strip() for c in row]
            section = "w"
        elif section == "w":
            warehouses_rows.append(row)

    meta = _extract_meta(meta_rows)
    return meta, metrics_header, metrics_rows, queries_header, queries_rows, warehouses_header, warehouses_rows


def _sheet_rows_after_header(ws, header_first_cell: str) -> tuple[list[str], list[list[Any]]]:
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    for idx, row in enumerate(rows):
        first = _cell_str(row[0]) if row else ""
        if first == header_first_cell:
            header = [_cell_str(c) for c in row]
            data_rows = [r for r in rows[idx + 1 :] if any(c is not None and str(c).strip() != "" for c in r)]
            return header, data_rows
    return [], []


def _read_xlsx_sections(data_bytes: bytes) -> tuple[dict, list[Any], list[list[Any]], list[Any], list[list[Any]], list[Any], list[list[Any]]]:
    # Некоторые выгрузки WB пишут некорректный <dimension>, из-за чего read_only=True читает только 1 строку.
    wb = load_workbook(BytesIO(data_bytes), data_only=True)
    try:
        meta_rows: list[list[Any]] = []
        if "Общая информация" in wb.sheetnames:
            meta_rows = [list(r) for r in wb["Общая информация"].iter_rows(values_only=True)]
        meta = _extract_meta(meta_rows)

        metrics_header, metrics_rows = (
            _sheet_rows_after_header(wb["Показатели"], "Показатели")
            if "Показатели" in wb.sheetnames
            else ([], [])
        )
        queries_header, queries_rows = (
            _sheet_rows_after_header(wb["Поисковые запросы"], "Поисковый запрос")
            if "Поисковые запросы" in wb.sheetnames
            else ([], [])
        )
        warehouses_header, warehouses_rows = (
            _sheet_rows_after_header(wb["Склады и регионы"], "Название")
            if "Склады и регионы" in wb.sheetnames
            else ([], [])
        )
        return meta, metrics_header, metrics_rows, queries_header, queries_rows, warehouses_header, warehouses_rows
    finally:
        wb.close()


def _extract_meta(meta_rows: list[list[Any]]) -> dict[str, Any]:
    meta: dict[str, Any] = {"period": "", "prev_period": "", "articles_order": []}
    for row in meta_rows:
        if not row:
            continue
        first = _cell_str(row[0])
        val = _cell_str(row[1]) if len(row) > 1 else ""
        if first == "Выбранный период" and val:
            meta["period"] = val
        elif first == "Предыдущий период" and val:
            meta["prev_period"] = val
        elif first.startswith("Выбранная номенклатура") and val:
            digits = re.sub(r"\D+", "", val)
            if digits:
                meta["articles_order"].append(digits)
    return meta


def _build_report_payload(
    meta: dict[str, Any],
    metrics_header: list[Any],
    metrics_rows: list[list[Any]],
    queries_header: list[Any],
    queries_rows: list[list[Any]],
    warehouses_header: list[Any],
    warehouses_rows: list[list[Any]],
) -> dict[str, Any]:
    cur_cols: dict[str, int] = {}
    prev_cols: dict[str, int] = {}
    fallback_order: list[str] = []

    for idx, col in enumerate(metrics_header):
        col_s = str(col).strip()
        m_prev = re.match(r"^Артикул WB (\d+) \(предыдущий период\)$", col_s)
        m_cur = re.match(r"^Артикул WB (\d+)$", col_s)
        if m_prev:
            prev_cols[m_prev.group(1)] = idx
        elif m_cur:
            art = m_cur.group(1)
            cur_cols[art] = idx
            fallback_order.append(art)

    articles_order = meta["articles_order"] or fallback_order
    # Фильтруем и дедуплицируем порядок артикулов, сохраняя исходную последовательность.
    seen_order: set[str] = set()
    clean_order: list[str] = []
    for art in articles_order:
        if art in cur_cols and art not in seen_order:
            seen_order.add(art)
            clean_order.append(art)
    for art in fallback_order:
        if art not in seen_order:
            seen_order.add(art)
            clean_order.append(art)

    if not clean_order or not metrics_rows:
        raise ValueError("Файл не похож на выгрузку WB «Сравнение карточек»: не найдены артикулы или таблица показателей.")

    meta["articles_order"] = clean_order
    period_start, period_end = _parse_period_dates(meta["period"])
    prev_start, prev_end = _parse_period_dates(meta.get("prev_period") or "")
    meta["period_start"] = period_start.isoformat() if period_start else None
    meta["period_end"] = period_end.isoformat() if period_end else None
    meta["prev_period_start"] = prev_start.isoformat() if prev_start else None
    meta["prev_period_end"] = prev_end.isoformat() if prev_end else None

    articles = {
        art: {
            "id": art,
            "name": "",
            "brand": "",
            "category": "",
            "subject": "",
            "created": "",
            "promo": "",
        }
        for art in clean_order
    }

    metrics: list[dict[str, Any]] = []
    for row in metrics_rows:
        name = _cell_str(row[0]) if row else ""
        if not name:
            continue
        if name in INFO_FIELDS:
            field = INFO_FIELDS[name]
            for art, idx in cur_cols.items():
                if art in articles and idx < len(row):
                    articles[art][field] = _cell_str(row[idx])
            continue

        cur_vals, prev_vals, cur_raw, prev_raw = {}, {}, {}, {}
        for art, idx in cur_cols.items():
            raw, num = format_raw_and_number(row[idx] if idx < len(row) else None)
            cur_raw[art] = raw
            cur_vals[art] = num
        for art, idx in prev_cols.items():
            raw, num = format_raw_and_number(row[idx] if idx < len(row) else None)
            prev_raw[art] = raw
            prev_vals[art] = num

        metrics.append({
            "name": name,
            "cur": cur_vals,
            "prev": prev_vals,
            "cur_raw": cur_raw,
            "prev_raw": prev_raw,
        })

    if not metrics:
        raise ValueError("В файле не найдены числовые метрики сравнения карточек.")

    q_idx = {str(h).strip(): i for i, h in enumerate(queries_header)}
    queries: list[dict[str, Any]] = []
    for row in queries_rows:
        def qval(col_name: str):
            i = q_idx.get(col_name)
            return row[i] if i is not None and i < len(row) else None

        art_id = re.sub(r"\D+", "", _cell_str(qval("Артикул WB")))
        query_text = _cell_str(qval("Поисковый запрос"))
        if not query_text or not art_id:
            continue

        clicks_num = format_raw_and_number(qval("Переходы в карточку"))[1]
        cr_cart_num = format_raw_and_number(qval("Конверсия в корзину из поиска, (%)"))[1]
        carts_num = format_raw_and_number(qval("Положили в корзину"))[1]
        cr_order_num = format_raw_and_number(qval("Конверсия в заказ из поиска, (%)"))[1]
        orders_num = format_raw_and_number(qval("Заказы"))[1]
        queries.append({
            "query": query_text,
            "article": art_id,
            "brand": _cell_str(qval("Бренд")),
            "freq": format_raw_and_number(qval("Количество запросов"))[1] or 0,
            "pos": format_raw_and_number(qval("Средняя позиция по запросу"))[1] or 0,
            "clicks": clicks_num or 0,
            "cr_cart": cr_cart_num or 0,
            "carts": carts_num or 0,
            "cr_order": cr_order_num or 0,
            "orders": orders_num or 0,
            "prev_orders": format_raw_and_number(qval("Заказы (предыдущий период)"))[1] or 0,
            "prev_pos": format_raw_and_number(qval("Средняя позиция по запросу (предыдущий период)"))[1] or 0,
            "clicks_num": clicks_num,
            "carts_num": carts_num,
            "orders_num": orders_num,
            "cr_cart_num": cr_cart_num,
            "prev_freq": format_raw_and_number(qval("Количество запросов (предыдущий период)"))[1],
            "prev_clicks": format_raw_and_number(qval("Переходы в карточку (предыдущий период)"))[1],
            "prev_carts": format_raw_and_number(qval("Положили в корзину (предыдущий период)"))[1],
        })

    w_idx = {str(h).strip(): i for i, h in enumerate(warehouses_header)}
    warehouses: list[dict[str, Any]] = []
    for row in warehouses_rows:
        def wval(col_name: str):
            i = w_idx.get(col_name)
            return row[i] if i is not None and i < len(row) else None

        art_id = re.sub(r"\D+", "", _cell_str(wval("Артикул WB")))
        wh_name = _cell_str(wval("Склад"))
        if not art_id or not wh_name:
            continue

        stock = format_raw_and_number(wval("Остатки, шт"))[1] or 0
        avg_day = format_raw_and_number(wval("Среднее количество заказов в день, шт"))[1] or 0
        days_left = round(float(stock) / float(avg_day), 1) if avg_day > 0 else None
        warehouses.append({
            "article": art_id,
            "brand": _cell_str(wval("Бренд")),
            "region": _cell_str(wval("Регион")) or "—",
            "warehouse": wh_name,
            "stock": int(stock) if isinstance(stock, int) or float(stock).is_integer() else stock,
            "to_client": int(format_raw_and_number(wval("В пути к покупателю, шт"))[1] or 0),
            "from_client": int(format_raw_and_number(wval("В пути от покупателя, шт"))[1] or 0),
            "avg_day": round(float(avg_day), 2),
            "days_left": days_left,
        })

    articles_list = [articles[a] for a in clean_order if a in articles]
    return {
        "meta": meta,
        "articles": articles_list,
        "cards": {},
        "metrics": metrics,
        "queries": queries,
        "warehouses": warehouses,
        "daily": [],
    }


def detect_format(filename: str, data_bytes: bytes) -> str:
    lower = (filename or "").lower()
    if lower.endswith(".xlsx") or data_bytes.startswith(b"PK\x03\x04"):
        return "xlsx"
    if lower.endswith(".csv"):
        return "csv"
    # Если имя нестандартное — пробуем текстовый CSV, если не zip.
    return "csv"


def unwrap_wb_archive(filename: str, data_bytes: bytes) -> tuple[str, bytes]:
    """Извлекает внутренний .xlsx/.csv из ZIP-обёртки WB, не трогая прямые XLSX/CSV файлы."""
    if not data_bytes.startswith(b"PK\x03\x04"):
        return filename, data_bytes
    try:
        with zipfile.ZipFile(BytesIO(data_bytes)) as zf:
            if "[Content_Types].xml" in zf.namelist():
                return filename, data_bytes
            candidates = [
                info
                for info in zf.infolist()
                if not info.is_dir()
                and not info.filename.startswith("__MACOSX/")
                and not Path(info.filename).name.startswith(("._", "~$"))
            ]
            chosen = next((i for i in candidates if i.filename.lower().endswith(".xlsx")), None)
            if chosen is None:
                chosen = next((i for i in candidates if i.filename.lower().endswith(".csv")), None)
            if chosen is None:
                raise ValueError("В ZIP-архиве не найден файл .xlsx или .csv выгрузки WB.")
            if chosen.file_size > MAX_UNPACKED_BYTES:
                raise ValueError("Файл внутри ZIP превышает лимит 50 МБ.")
            inner_bytes = zf.read(chosen)
            if len(inner_bytes) > MAX_UNPACKED_BYTES:
                raise ValueError("Файл внутри ZIP превышает лимит 50 МБ.")
            return (Path(chosen.filename).name or filename), inner_bytes
    except zipfile.BadZipFile as exc:
        raise ValueError("Повреждённый ZIP или XLSX архив.") from exc


def parse_wb_compare_bytes(filename: str, data_bytes: bytes) -> tuple[dict[str, Any], str, str]:
    """Парсит CSV, XLSX или ZIP-обёртку выгрузки WB и возвращает (payload, source_format, content_hash)."""
    if not data_bytes:
        raise ValueError("Передан пустой файл.")

    inner_name, inner_bytes = unwrap_wb_archive(filename, data_bytes)
    source_format = detect_format(inner_name, inner_bytes)
    if source_format == "xlsx":
        try:
            sections = _read_xlsx_sections(inner_bytes)
        except Exception as exc:
            raise ValueError(f"Ошибка чтения XLSX-файла: {exc}") from exc
    else:
        sections = _read_csv_sections(inner_bytes)

    payload = _build_report_payload(*sections)
    content_hash = hashlib.sha256(inner_bytes).hexdigest()
    return payload, source_format, content_hash
