"""FastAPI-приложение сервиса сравнения карточек WB для BaseWork."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import date, timedelta
import json
import logging
from pathlib import Path
from typing import Any, Callable

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from app.ads_stats import fetch_wb_ads_range, parse_ads_stats_bytes
from app.analysis import build_card_review
from app.basework_auth import BaseWorkBridge, check_access, load_basework_config
from app.config import Settings, load_settings
from app.daily_sync import list_daily_snapshots, run_daily_sync
from app.db import create_pool, init_schema
from app.extension_bundle import (
    DEFAULT_EXTENSION_URL,
    EXTENSION_ARCHIVE_NAME,
    build_extension_zip,
    normalize_origin,
    read_extension_version,
)
from app.parser import _parse_period_dates, parse_wb_compare_bytes
from app.repository import (
    add_our_brand,
    count_reports,
    delete_our_brand,
    delete_preset,
    delete_report,
    get_article_review_profile,
    get_content_events_for_period,
    get_known_our_ids_for_report,
    get_report,
    get_timeline,
    list_our_brands,
    list_our_products,
    list_presets,
    list_reports,
    reconcile_reports_for_our_brands,
    resolve_known_our_article,
    save_preset,
    save_report,
    seed_default_our_rules,
    update_report,
    update_report_ads_stats,
    update_report_payload_cards,
)
from app.wb_cards import fetch_wb_card_cdn, inject_card_metrics, load_or_fetch_cards

logger = logging.getLogger(__name__)


class ReportPatchRequest(BaseModel):
    title: str | None = None
    our_article_id: int | None = None
    profile_nm_id: int | None = None
    review_context: dict[str, Any] | None = None


class AdsSyncRequest(BaseModel):
    our_article_id: int | None = None
    baseline_report_id: int | None = None


class PresetCreateRequest(BaseModel):
    name: str
    our_article_id: int
    competitor_ids: list[int] = []
    auto_track_daily: bool = True


class DailySyncRequest(BaseModel):
    target_date: date | None = None
    article_ids: list[int] | None = None


class BrandCreateRequest(BaseModel):
    brand: str


class AttemptRequest(BaseModel):
    channel: str


class ExchangeRequest(BaseModel):
    attempt: str
    code: str
    channel: str
    contract: int


def _to_date_or_none(val: Any) -> date | None:
    if isinstance(val, date):
        return val
    s = str(val or "").strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _report_period_bounds(rep: dict[str, Any]) -> tuple[date | None, date | None, date | None, date | None]:
    payload = rep.get("payload") or {}
    meta = payload.get("meta") or {}
    cur_start = _to_date_or_none(meta.get("period_start") or rep.get("period_start"))
    cur_end = _to_date_or_none(meta.get("period_end") or rep.get("period_end"))
    if (cur_start is None or cur_end is None) and (meta.get("period") or rep.get("period_label")):
        ps, pe = _parse_period_dates(str(meta.get("period") or rep.get("period_label") or ""))
        cur_start = cur_start or ps
        cur_end = cur_end or pe

    prev_start = _to_date_or_none(meta.get("prev_period_start"))
    prev_end = _to_date_or_none(meta.get("prev_period_end"))
    if (prev_start is None or prev_end is None) and (meta.get("prev_period") or rep.get("prev_period_label")):
        ps, pe = _parse_period_dates(str(meta.get("prev_period") or rep.get("prev_period_label") or ""))
        prev_start = prev_start or ps
        prev_end = prev_end or pe
    return cur_start, cur_end, prev_start, prev_end


def create_app(
    settings: Settings | None = None,
    *,
    card_fetcher: Callable[[str], dict[str, Any] | None] | None = fetch_wb_card_cdn,
    funnel_fetcher: Callable[[date], dict[int, dict[str, Any]]] | None = None,
    ads_fetcher: Callable[[int, tuple[date, date], tuple[date, date] | None], dict[str, Any]] | None = None,
    center_caller: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    public_dir = cfg.app_root / "public"
    extension_dir = cfg.app_root / "extension"
    pool = create_pool(cfg.database_url, min_size=cfg.pool_min_size, max_size=cfg.pool_max_size)
    bridge_cfg = load_basework_config(cfg.basework_config_path)
    bridge = BaseWorkBridge(pool, bridge_cfg, center_caller=center_caller) if bridge_cfg else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool.open()
        init_schema(pool)
        app.state.pool = pool
        app.state.settings = cfg
        app.state.card_fetcher = card_fetcher
        app.state.funnel_fetcher = funnel_fetcher
        app.state.ads_fetcher = ads_fetcher
        app.state.bridge = bridge

        seed_default_our_rules(pool, [*cfg.our_brands, *cfg.our_sellers])

        # Для локального стенда при пустой базе можно автозагрузить sample_compare.csv.
        if cfg.seed_sample_on_empty and count_reports(pool) == 0:
            sample_csv = cfg.app_root / "tests" / "fixtures" / "sample_compare.csv"
            if sample_csv.exists():
                payload, fmt, content_hash = parse_wb_compare_bytes(
                    sample_csv.name, sample_csv.read_bytes()
                )
                cards = load_or_fetch_cards(
                    pool, [a["id"] for a in payload["articles"]], fetcher=card_fetcher
                )
                payload["cards"] = cards
                payload["metrics"] = inject_card_metrics(
                    payload["articles"], payload["metrics"], cards
                )
                save_report(
                    pool,
                    payload,
                    filename=sample_csv.name,
                    source_format=fmt,
                    content_hash=content_hash,
                    created_by="seed",
                )

        sync_task: asyncio.Task | None = None
        if cfg.daily_sync_interval_minutes > 0:
            async def _daily_sync_loop():
                interval = max(60, cfg.daily_sync_interval_minutes * 60)
                while True:
                    await asyncio.sleep(interval)
                    try:
                        await asyncio.to_thread(
                            run_daily_sync,
                            pool,
                            settings=cfg,
                            card_fetcher=card_fetcher,
                            funnel_fetcher=funnel_fetcher,
                        )
                    except Exception:
                        logger.exception("Ошибка фонового ежедневного автоснимка")

            sync_task = asyncio.create_task(_daily_sync_loop())

        try:
            yield
        finally:
            if sync_task is not None:
                sync_task.cancel()
                with suppress(asyncio.CancelledError):
                    await sync_task
            pool.close()

    app = FastAPI(title="BaseWork — Сравнение карточек WB", version=cfg.app_version, lifespan=lifespan)

    allowed_origins = sorted(
        {
            x
            for x in (
                cfg.basework_origin,
                bridge_cfg.get("shell_origin") if bridge_cfg else "",
                bridge_cfg.get("app_origin") if bridge_cfg else "",
            )
            if x
        }
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_origin_regex=r"^(chrome-extension://.*|http://127\.0\.0\.1(:\d+)?|http://localhost(:\d+)?)$",
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Ingest-Token"],
        allow_private_network=True,
    )

    def _frame_headers(response: HTMLResponse) -> HTMLResponse:
        frame_origin = (bridge_cfg["shell_origin"] if bridge_cfg else cfg.basework_origin) or ""
        if frame_origin:
            response.headers["Content-Security-Policy"] = f"frame-ancestors 'self' {frame_origin}"
        return response

    def _resolve_public_origin(request: Request) -> str:
        if bridge_cfg and bridge_cfg.get("app_origin"):
            origin = normalize_origin(bridge_cfg["app_origin"])
            if origin:
                return origin
        fwd_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
        fwd_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if fwd_host:
            proto = fwd_proto if fwd_proto in {"http", "https"} else request.url.scheme
            origin = normalize_origin(f"{proto}://{fwd_host}")
            if origin:
                return origin
        base_origin = normalize_origin(f"{request.url.scheme}://{request.url.netloc}")
        return base_origin or DEFAULT_EXTENSION_URL

    def _render_index(request: Request, *, route_path: str = "/overview", embedded: bool = False) -> HTMLResponse:
        index_html = (public_dir / "index.html").read_text(encoding="utf-8")
        conf = {
            "application": "internal-ads",
            "version": cfg.app_version,
            "contract": 1,
            "issuer": (bridge_cfg["issuer"] if bridge_cfg else cfg.basework_issuer),
            "shellOrigin": (bridge_cfg["shell_origin"] if bridge_cfg else cfg.basework_origin),
            "appOrigin": _resolve_public_origin(request),
            "authRequired": bool(bridge_cfg),
            "ingestTokenRequired": bool(cfg.ingest_api_token),
            "extensionVersion": read_extension_version(extension_dir),
            "extensionDownloadUrl": f"/downloads/{EXTENSION_ARCHIVE_NAME}",
            "path": route_path,
            "embedded": embedded,
        }
        raw_conf = (
            json.dumps(conf, ensure_ascii=False)
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("&", "\\u0026")
        )
        rendered = index_html.replace("__CONFIG__", raw_conf)
        return _frame_headers(HTMLResponse(rendered))

    def _guard(request: Request, action: str, *, allow_ingest: bool = False) -> str:
        return check_access(
            request,
            settings=cfg,
            bridge=app.state.bridge,
            action=action,
            allow_ingest=allow_ingest,
        )

    @app.get("/health")
    def health(request: Request):
        if request.headers.get("X-Ingest-Token") is not None:
            _guard(request, "open", allow_ingest=True)
        with app.state.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("select 1 as ok")
                row = cur.fetchone()
        return {"status": "ok", "db": "ok" if row and row.get("ok") == 1 else "error", "version": cfg.app_version}

    @app.post("/basework/attempt")
    def basework_attempt(body: AttemptRequest):
        if app.state.bridge is None:
            raise HTTPException(status_code=503, detail="center_unavailable")
        return app.state.bridge.create_attempt(body.channel)

    @app.post("/basework/exchange")
    def basework_exchange(body: ExchangeRequest):
        if app.state.bridge is None:
            raise HTTPException(status_code=503, detail="center_unavailable")
        return app.state.bridge.exchange(
            attempt=body.attempt,
            code=body.code,
            channel=body.channel,
            contract=body.contract,
        )

    @app.get("/basework/check")
    def basework_check(request: Request):
        actor = _guard(request, "open")
        return {"ok": True, "user": actor}

    @app.get("/", response_class=HTMLResponse)
    def root_page(request: Request):
        if bridge_cfg:
            return RedirectResponse(url=f"{bridge_cfg['shell_origin']}/apps/internal-ads/overview", status_code=302)
        return _render_index(request, route_path="/overview", embedded=False)

    @app.get("/embed/", response_class=HTMLResponse)
    @app.get("/embed/{subpath:path}", response_class=HTMLResponse)
    def embed_page(request: Request, subpath: str = ""):
        clean = f"/{subpath.strip('/')}" if subpath.strip("/") else "/overview"
        return _render_index(request, route_path=clean, embedded=True)

    @app.get("/overview", response_class=HTMLResponse)
    @app.get("/history", response_class=HTMLResponse)
    @app.get("/guide", response_class=HTMLResponse)
    def route_pages(request: Request):
        if bridge_cfg:
            target = "/history" if request.url.path == "/history" else "/overview"
            return RedirectResponse(url=f"{bridge_cfg['shell_origin']}/apps/internal-ads{target}", status_code=302)
        return _render_index(request, route_path=request.url.path, embedded=False)

    @app.get(f"/downloads/{EXTENSION_ARCHIVE_NAME}")
    def download_extension(request: Request):
        origin = _resolve_public_origin(request)
        try:
            archive_bytes = build_extension_zip(extension_dir, server_url=origin)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Файлы расширения не найдены на сервере") from exc
        return Response(
            content=archive_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{EXTENSION_ARCHIVE_NAME}"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/assets/{asset_name}")
    def serve_asset(asset_name: str):
        safe = Path(asset_name).name
        target = public_dir / safe
        if not target.is_file() or safe not in {"styles.css", "app.js", "embed-bridge.js"}:
            raise HTTPException(status_code=404, detail="Файл не найден")
        media = "text/css; charset=utf-8" if safe.endswith(".css") else "application/javascript; charset=utf-8"
        return FileResponse(target, media_type=media)

    @app.get("/api/reports")
    def api_list_reports(
        request: Request,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        q: str = Query(default=""),
        nm_id: int | None = Query(default=None),
    ):
        _guard(request, "reports.read")
        items = list_reports(app.state.pool, limit=limit, offset=offset, q=q, nm_id=nm_id)
        return {"items": items, "total": len(items)}

    @app.get("/api/products")
    def api_list_products(request: Request):
        _guard(request, "reports.read")
        items = list_our_products(app.state.pool)
        return {"items": items}

    @app.get("/api/brands")
    def api_list_brands(request: Request):
        _guard(request, "reports.read")
        return {"items": list_our_brands(app.state.pool)}

    @app.post("/api/brands")
    def api_add_brand(request: Request, body: BrandCreateRequest):
        _guard(request, "reports.upload")
        try:
            item = add_our_brand(app.state.pool, body.brand)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        reconciled = int(item.pop("reconciled_reports", 0))
        return {"brand": item, "reconciled_reports": reconciled}

    @app.delete("/api/brands/{brand_key}")
    def api_delete_brand(request: Request, brand_key: str):
        _guard(request, "reports.upload")
        if not delete_our_brand(app.state.pool, brand_key):
            raise HTTPException(status_code=404, detail="Бренд не найден")
        return {"deleted": True, "brand_key": brand_key.strip().lower()}

    @app.post("/api/reports/upload")
    async def api_upload_report(
        request: Request,
        file: UploadFile = File(...),
        title: str | None = Form(default=None),
        our_article_id: int | None = Form(default=None),
        seller_hint: str | None = Form(default=None),
    ):
        actor = _guard(request, "reports.upload", allow_ingest=True)
        raw_bytes = await file.read()
        if len(raw_bytes) > 25 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Файл превышает лимит 25 МБ.")
        filename = file.filename or "wb_compare.csv"
        try:
            payload, source_format, content_hash = parse_wb_compare_bytes(filename, raw_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        article_ids = [a["id"] for a in payload["articles"]]
        if our_article_id is not None and str(our_article_id) not in article_ids:
            raise HTTPException(status_code=422, detail=f"Артикул {our_article_id} отсутствует в загруженном отчёте.")

        cards = load_or_fetch_cards(app.state.pool, article_ids, fetcher=app.state.card_fetcher)
        payload["cards"] = cards
        payload["metrics"] = inject_card_metrics(payload["articles"], payload["metrics"], cards)

        resolved_our_id = (
            our_article_id
            if our_article_id is not None
            else resolve_known_our_article(
                app.state.pool,
                payload["articles"],
                cards,
                seller_hint=seller_hint,
            )
        )

        saved = save_report(
            app.state.pool,
            payload,
            filename=filename,
            source_format=source_format,
            content_hash=content_hash,
            our_article_id=resolved_our_id,
            title=title,
            created_by=actor,
        )
        return {"report": saved, "payload": payload}

    @app.get("/api/reports/{report_id}")
    def api_get_report(request: Request, report_id: int):
        _guard(request, "reports.read")
        rep = get_report(app.state.pool, report_id)
        if not rep:
            raise HTTPException(status_code=404, detail="Отчёт не найден")
        return rep

    @app.patch("/api/reports/{report_id}")
    def api_patch_report(request: Request, report_id: int, body: ReportPatchRequest):
        _guard(request, "reports.upload")
        current = get_report(app.state.pool, report_id, merge_profile=False)
        if not current:
            raise HTTPException(status_code=404, detail="Отчёт не найден")

        if body.our_article_id is not None:
            valid_ids = {int(a["id"]) for a in (current["payload"].get("articles") or [])}
            if body.our_article_id not in valid_ids:
                raise HTTPException(status_code=422, detail="Выбранный артикул не принадлежит отчёту")

        updated = update_report(
            app.state.pool,
            report_id,
            title=body.title,
            our_article_id=body.our_article_id,
            review_context=body.review_context,
            profile_nm_id=body.profile_nm_id,
        )
        return {"report": updated}

    @app.get("/api/reports/{report_id}/analysis")
    def api_get_report_analysis(
        request: Request,
        report_id: int,
        our_article_id: int | None = Query(default=None),
        competitors: str = Query(default=""),
        baseline_report_id: int | None = Query(default=None),
        analysis_mode: str = Query(default=""),
        benchmark_mode: str = Query(default=""),
        role_profile: str = Query(default=""),
        query_mode: str = Query(default=""),
    ):
        _guard(request, "reports.read")
        rep = get_report(app.state.pool, report_id, merge_profile=False)
        if not rep:
            raise HTTPException(status_code=404, detail="Отчёт не найден")

        payload = rep.get("payload") or {}
        articles = payload.get("articles") or []
        eff_our_id = str(our_article_id or rep.get("our_article_id") or (articles[0]["id"] if articles else ""))

        # Автоматическая догрузка описания и заголовка с WB CDN для старых отчётов из кэша.
        cards_dict = payload.get("cards") or {}
        our_c = cards_dict.get(eff_our_id) or {}
        needs_desc = bool(eff_our_id) and (
            eff_our_id not in cards_dict
            or (int(our_c.get("desc_len") or 0) > 0 and not str(our_c.get("description_text") or "").strip())
        )
        if needs_desc and app.state.card_fetcher is not None and articles:
            try:
                article_ids = [str(a["id"]) for a in articles]
                refreshed = load_or_fetch_cards(app.state.pool, article_ids, fetcher=app.state.card_fetcher)
                new_our_c = refreshed.get(eff_our_id) or {}
                if refreshed and (
                    eff_our_id not in cards_dict
                    or str(new_our_c.get("description_text") or "").strip()
                    or str(new_our_c.get("title_text") or "").strip()
                ):
                    payload["cards"] = refreshed
                    payload["metrics"] = inject_card_metrics(articles, payload.get("metrics") or [], refreshed)
                    update_report_payload_cards(app.state.pool, report_id, payload, int(rep["our_article_id"]))
            except Exception:
                logger.exception("Не удалось автоматически догрузить текст карточки WB для отчёта %s", report_id)

        ctx = rep.get("review_context") or {}
        eff_baseline_id = (
            None
            if baseline_report_id == 0
            else (baseline_report_id if baseline_report_id is not None else ctx.get("baseline_report_id"))
        )
        baseline_rep = None
        if eff_baseline_id and int(eff_baseline_id) != report_id:
            baseline_rep = get_report(app.state.pool, int(eff_baseline_id), merge_profile=False)

        vis_comps: list[str] | None = None
        if competitors.strip():
            vis_comps = [c.strip() for c in competitors.split(",") if c.strip().isdigit()]
        elif "competitors" in request.query_params:
            vis_comps = []

        profile = get_article_review_profile(app.state.pool, int(eff_our_id)) if eff_our_id.isdigit() else {}

        cur_start, cur_end, prev_start, prev_end = _report_period_bounds(rep)
        starts = [d for d in (cur_start, prev_start) if d is not None]
        ends = [d for d in (cur_end, prev_end) if d is not None]
        if baseline_rep:
            b_s, b_e, _, _ = _report_period_bounds(baseline_rep)
            if b_s:
                starts.append(b_s)
            if b_e:
                ends.append(b_e)
        ev_start = min(starts) if starts else None
        ev_end = max(ends) if ends else None
        all_nm_ints = [int(a["id"]) for a in articles if str(a.get("id") or "").isdigit()]
        events = get_content_events_for_period(app.state.pool, all_nm_ints, ev_start, ev_end)

        known_our = get_known_our_ids_for_report(app.state.pool, rep)
        overrides = {
            k: v
            for k, v in {
                "analysis_mode": analysis_mode.strip(),
                "benchmark_mode": benchmark_mode.strip(),
                "role_profile": role_profile.strip(),
                "query_mode": query_mode.strip(),
            }.items()
            if v
        }
        wb_ads_api_configured = bool(app.state.ads_fetcher or (cfg.wb_api_base_url and cfg.wb_api_token))
        return build_card_review(
            rep,
            our_article_id=str(our_article_id) if our_article_id is not None else None,
            visible_competitor_ids=vis_comps,
            baseline_report=baseline_rep,
            overrides=overrides,
            known_our_ids=known_our,
            article_profile=profile,
            content_events=events,
            wb_ads_api_configured=wb_ads_api_configured,
        )

    @app.post("/api/reports/{report_id}/ads/upload")
    async def api_upload_report_ads(
        request: Request,
        report_id: int,
        file: UploadFile = File(...),
        our_article_id: int | None = Form(default=None),
    ):
        _guard(request, "reports.upload")
        rep = get_report(app.state.pool, report_id, merge_profile=False)
        if not rep:
            raise HTTPException(status_code=404, detail="Отчёт не найден")
        raw_bytes = await file.read()
        if len(raw_bytes) > 25 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Файл превышает лимит 25 МБ.")

        target_art = str(our_article_id or rep["our_article_id"])
        cur_start, cur_end, prev_start, prev_end = _report_period_bounds(rep)
        stats = parse_ads_stats_bytes(
            file.filename or "ads_stats.csv",
            raw_bytes,
            our_article_id=target_art,
            cur_start=cur_start,
            cur_end=cur_end,
            prev_start=prev_start,
            prev_end=prev_end,
        )
        saved = update_report_ads_stats(app.state.pool, report_id, stats)
        return {"ads_stats": saved}

    @app.post("/api/reports/{report_id}/ads/sync")
    def api_sync_report_ads(
        request: Request,
        report_id: int,
        body: AdsSyncRequest | None = Body(default=None),
    ):
        _guard(request, "reports.upload")
        rep = get_report(app.state.pool, report_id, merge_profile=False)
        if not rep:
            raise HTTPException(status_code=404, detail="Отчёт не найден")
        if app.state.ads_fetcher is None and not (cfg.wb_api_base_url and cfg.wb_api_token):
            raise HTTPException(
                status_code=422,
                detail="Подключение к WB API (WB_API_BASE_URL / WB_API_TOKEN) не настроено — загрузите CSV или XLSX выгрузку из рекламного кабинета WB.",
            )

        target_nm = int(body.our_article_id) if (body and body.our_article_id) else int(rep["our_article_id"])
        cur_start, cur_end, prev_start, prev_end = _report_period_bounds(rep)
        if not cur_start or not cur_end:
            r_date = _to_date_or_none(rep.get("report_date")) or date.today()
            cur_end = cur_end or r_date
            cur_start = cur_start or (cur_end - timedelta(days=6))

        prev_range: tuple[date, date] | None = None
        if body and body.baseline_report_id and body.baseline_report_id != report_id:
            base_rep = get_report(app.state.pool, int(body.baseline_report_id), merge_profile=False)
            if base_rep:
                bs, be, _, _ = _report_period_bounds(base_rep)
                if bs and be:
                    prev_range = (bs, be)
        if prev_range is None and prev_start and prev_end:
            prev_range = (prev_start, prev_end)

        if app.state.ads_fetcher is not None:
            stats = app.state.ads_fetcher(target_nm, (cur_start, cur_end), prev_range)
        else:
            stats = fetch_wb_ads_range(
                cfg.wb_api_base_url,
                cfg.wb_api_token,
                target_nm,
                (cur_start, cur_end),
                prev_range,
            )
        saved = update_report_ads_stats(app.state.pool, report_id, stats)
        return {"ads_stats": saved}

    @app.delete("/api/reports/{report_id}/ads")
    def api_clear_report_ads(request: Request, report_id: int):
        _guard(request, "reports.upload")
        rep = get_report(app.state.pool, report_id, merge_profile=False)
        if not rep:
            raise HTTPException(status_code=404, detail="Отчёт не найден")
        update_report_ads_stats(app.state.pool, report_id, {})
        return {"cleared": True}

    @app.post("/api/reports/{report_id}/refresh-cards")
    def api_refresh_report_cards(request: Request, report_id: int):
        _guard(request, "reports.upload")
        rep = get_report(app.state.pool, report_id)
        if not rep:
            raise HTTPException(status_code=404, detail="Отчёт не найден")
        payload = rep["payload"]
        article_ids = [a["id"] for a in (payload.get("articles") or [])]
        cards = load_or_fetch_cards(
            app.state.pool, article_ids, force_refresh=True, fetcher=app.state.card_fetcher
        )
        payload["cards"] = cards
        payload["metrics"] = inject_card_metrics(payload.get("articles") or [], payload.get("metrics") or [], cards)
        update_report_payload_cards(app.state.pool, report_id, payload, int(rep["our_article_id"]))
        reconcile_reports_for_our_brands(app.state.pool)
        return {"report_id": report_id, "cards_loaded": len(cards), "payload": payload}

    @app.delete("/api/reports/{report_id}")
    def api_delete_report(request: Request, report_id: int):
        _guard(request, "reports.delete")
        if not delete_report(app.state.pool, report_id):
            raise HTTPException(status_code=404, detail="Отчёт не найден")
        return {"deleted": True, "id": report_id}

    @app.get("/api/history")
    def api_history(request: Request, articles: str = Query(default="")):
        _guard(request, "reports.read")
        article_ids: list[int] | None = None
        if articles.strip():
            parsed = [int(x.strip()) for x in articles.split(",") if x.strip().isdigit()]
            if not parsed:
                return {"items": []}
            article_ids = parsed
        items = get_timeline(app.state.pool, article_ids=article_ids)
        return {"items": items}

    @app.get("/api/presets")
    def api_list_presets(request: Request):
        _guard(request, "reports.read", allow_ingest=True)
        items = list_presets(app.state.pool)
        return {"items": items, "total": len(items)}

    @app.post("/api/presets")
    def api_save_preset(request: Request, body: PresetCreateRequest):
        _guard(request, "reports.upload", allow_ingest=True)
        preset = save_preset(
            app.state.pool,
            name=body.name,
            our_article_id=body.our_article_id,
            competitor_ids=body.competitor_ids,
            auto_track_daily=body.auto_track_daily,
        )
        return {"preset": preset}

    @app.delete("/api/presets/{preset_id}")
    def api_delete_preset(request: Request, preset_id: int):
        _guard(request, "reports.delete")
        if not delete_preset(app.state.pool, preset_id):
            raise HTTPException(status_code=404, detail="Набор не найден")
        return {"deleted": True, "id": preset_id}

    @app.get("/api/daily")
    def api_daily_snapshots(
        request: Request,
        articles: str = Query(default=""),
        days: int = Query(default=90, ge=1, le=365),
    ):
        _guard(request, "reports.read")
        article_ids: list[int] | None = None
        if articles.strip():
            parsed = [int(x.strip()) for x in articles.split(",") if x.strip().isdigit()]
            if not parsed:
                return {"items": []}
            article_ids = parsed
        items = list_daily_snapshots(app.state.pool, article_ids=article_ids, limit_days=days)
        return {"items": items}

    @app.post("/api/daily/sync")
    def api_daily_sync(
        request: Request,
        body: DailySyncRequest | None = Body(default=None),
    ):
        _guard(request, "reports.upload")
        summary = run_daily_sync(
            app.state.pool,
            settings=cfg,
            target_date=body.target_date if body else None,
            article_ids=body.article_ids if body else None,
            card_fetcher=app.state.card_fetcher,
            funnel_fetcher=app.state.funnel_fetcher,
        )
        return summary

    @app.exception_handler(ValueError)
    async def value_error_handler(_req: Request, exc: ValueError):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    return app


app = create_app()
