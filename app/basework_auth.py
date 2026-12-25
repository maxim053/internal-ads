"""Серверная авторизация BaseWork (embed.v1 / handoff.v1) и токен приёма от расширения."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import secrets
from typing import Any, Callable
from urllib.parse import urlsplit
import uuid

from fastapi import HTTPException, Request
import httpx
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.config import Settings

APP_ID = "internal-ads"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
CHANNEL_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")
BROWSER_SCOPE_RE = re.compile(r"^[a-f0-9]{64}$")

INGEST_ALLOWED_ACTIONS = {"open", "reports.read", "reports.upload"}


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _validate_origin(val: Any, *, allow_http_local: bool) -> str:
    if type(val) is not str:
        raise ValueError("Origin должен быть строкой.")
    parsed = urlsplit(val)
    is_local_http = allow_http_local and parsed.hostname in {"127.0.0.1", "localhost"} and parsed.scheme == "http"
    if (
        (parsed.scheme != "https" and not is_local_http)
        or not parsed.hostname
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
        or "*" in val
        or parsed.netloc != parsed.netloc.lower()
        or any(ch in val for ch in "\r\n\t ")
        or (parsed.port is not None and not 1 <= parsed.port <= 65535)
    ):
        raise ValueError("Конфигурация BaseWork требует точные origin без пути и wildcard.")
    return val


def validate_basework_config(raw: dict[str, Any], *, allow_http_local: bool = True) -> dict[str, Any]:
    """Проверяет конфигурацию центрального моста BaseWork."""
    required = {"shell_origin", "app_origin", "center_origin", "issuer", "credential_id", "credential_secret"}
    if type(raw) is not dict or not required <= set(raw):
        raise ValueError("В BASEWORK_CONFIG_PATH отсутствуют обязательные поля конфигурации.")

    cfg = dict(raw)
    for key in ("shell_origin", "app_origin", "center_origin"):
        cfg[key] = _validate_origin(cfg[key], allow_http_local=allow_http_local)

    if cfg["shell_origin"] == cfg["app_origin"]:
        raise ValueError("shell_origin и app_origin должны различаться.")
    if type(cfg["issuer"]) is not str or not cfg["issuer"].strip() or len(cfg["issuer"]) > 255:
        raise ValueError("Некорректный issuer в конфигурации BaseWork.")
    if str(uuid.UUID(str(cfg["credential_id"]))) != str(cfg["credential_id"]):
        raise ValueError("Некорректный UUID credential_id.")
    if not isinstance(cfg["credential_secret"], str) or not TOKEN_RE.fullmatch(cfg["credential_secret"]):
        raise ValueError("Некорректный credential_secret (ожидается 43-символьный base64url ключ).")
    if "ca_bundle" in cfg and (type(cfg["ca_bundle"]) is not str or not cfg["ca_bundle"]):
        raise ValueError("Некорректный ca_bundle.")
    return cfg


def load_basework_config(path_str: str) -> dict[str, Any] | None:
    if not path_str:
        return None
    p = Path(path_str)
    if not p.is_file():
        raise ValueError(f"Файл конфигурации BaseWork не найден: {p}")
    raw = json.loads(p.read_text(encoding="utf-8"))
    return validate_basework_config(raw, allow_http_local=True)


class BaseWorkBridge:
    """Серверная проверка сессий и прав через центральный узел BaseWork."""

    def __init__(
        self,
        pool: ConnectionPool,
        cfg: dict[str, Any],
        *,
        center_caller: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.pool = pool
        self.cfg = cfg
        self._center_caller = center_caller

    def _call_center(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = {**payload, "aud": APP_ID, "iss": self.cfg["issuer"], "contract": 1}
        if self._center_caller is not None:
            result = self._center_caller(operation, body)
        else:
            url = f"{self.cfg['center_origin']}/api/v1/central/internal/{operation}"
            verify: Any = self.cfg.get("ca_bundle", True)
            try:
                resp = httpx.post(
                    url,
                    json=body,
                    headers={
                        "X-Application": APP_ID,
                        "X-Credential": self.cfg["credential_id"],
                        "Authorization": f"Bearer {self.cfg['credential_secret']}",
                    },
                    timeout=2.0,
                    follow_redirects=False,
                    verify=verify,
                )
            except httpx.HTTPError as exc:
                raise HTTPException(status_code=503, detail="center_unavailable") from exc

            if resp.status_code in (401, 403):
                raise HTTPException(status_code=403, detail="access_denied")
            if resp.status_code != 200:
                raise HTTPException(status_code=503, detail="center_unavailable")
            result = resp.json()

        if (
            type(result) is not dict
            or type(result.get("v")) is not int
            or result.get("v") != 1
            or result.get("aud") != APP_ID
            or result.get("iss") != self.cfg["issuer"]
        ):
            raise HTTPException(status_code=409, detail="incompatible")
        return result

    def create_attempt(self, channel: str) -> dict[str, str]:
        if not isinstance(channel, str) or not CHANNEL_RE.fullmatch(channel):
            raise HTTPException(status_code=400, detail="invalid_request")
        attempt = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(32)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=30)

        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("delete from public.bw_attempts where expires_at <= now()")
                cur.execute("select count(*) as cnt from public.bw_attempts")
                if int(cur.fetchone()["cnt"]) >= 512:
                    raise HTTPException(status_code=503, detail="application_unavailable")
                cur.execute(
                    "insert into public.bw_attempts (attempt, channel, verifier, expires_at) values (%s, %s, %s, %s)",
                    (attempt, channel, verifier, expires_at),
                )
            conn.commit()
        return {"attempt": attempt, "challenge": digest(verifier)}

    def exchange(self, *, attempt: str, code: str, channel: str, contract: int) -> dict[str, Any]:
        if (
            contract != 1
            or not TOKEN_RE.fullmatch(attempt or "")
            or not TOKEN_RE.fullmatch(code or "")
            or not CHANNEL_RE.fullmatch(channel or "")
        ):
            raise HTTPException(status_code=400, detail="invalid_request")

        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    delete from public.bw_attempts
                    where attempt = %s and channel = %s and expires_at > now()
                    returning verifier
                    """,
                    (attempt, channel),
                )
                row = cur.fetchone()
            conn.commit()

        if not row:
            raise HTTPException(status_code=401, detail="session_expired")

        result = self._call_center(
            "redeem",
            {
                "attempt": attempt,
                "code": code,
                "channel": channel,
                "contract": 1,
                "verifier": row["verifier"],
                "origin": self.cfg["app_origin"],
            },
        )
        try:
            subject = str(uuid.UUID(str(result["sub"])))
            expires_dt = datetime.fromisoformat(str(result["expires_at"]).replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            valid = (
                subject == result["sub"]
                and isinstance(result.get("sid"), str)
                and bool(TOKEN_RE.fullmatch(result["sid"]))
                and isinstance(result.get("browser_scope"), str)
                and bool(BROWSER_SCOPE_RE.fullmatch(result["browser_scope"]))
                and result.get("credential_id") == self.cfg["credential_id"]
                and all(
                    type(result.get(k)) is int and result[k] >= 0
                    for k in ("assignment_revision", "session_generation")
                )
                and now < expires_dt <= now + timedelta(seconds=125)
            )
        except (KeyError, TypeError, ValueError):
            valid = False

        if not valid:
            raise HTTPException(status_code=409, detail="incompatible")

        identity = {
            "sid": result["sid"],
            "sub": subject,
            "browser_scope": result["browser_scope"],
            "assignment_revision": result["assignment_revision"],
            "session_generation": result["session_generation"],
            "name": str(result.get("name") or "")[:150],
        }
        self.authorize_identity(identity, "open")

        token = secrets.token_urlsafe(32)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("delete from public.bw_sessions where expires_at <= now()")
                cur.execute(
                    """
                    insert into public.bw_sessions (token_hash, subject, identity_json, expires_at)
                    values (%s, %s::uuid, %s, %s)
                    """,
                    (digest(token), subject, Jsonb(identity), expires_dt),
                )
            conn.commit()

        return {
            "token": token,
            "expires": expires_dt.timestamp(),
            "user": {"id": subject, "name": identity["name"]},
        }

    def authorize_identity(
        self,
        identity: dict[str, Any],
        action: str,
        resource_type: str = "",
        resource_id: str = "",
    ) -> None:
        result = self._call_center(
            "authorize",
            {
                "sid": identity["sid"],
                "sub": identity["sub"],
                "assignment_revision": identity["assignment_revision"],
                "session_generation": identity["session_generation"],
                "action": action,
                "resource_type": resource_type,
                "resource_id": resource_id,
            },
        )
        if (
            result.get("allowed") is not True
            or result.get("subject_uuid") != identity["sub"]
            or result.get("assignment_revision") != identity["assignment_revision"]
            or result.get("session_generation") != identity["session_generation"]
            or result.get("application") != APP_ID
            or result.get("action") != action
            or result.get("resource") != {"type": resource_type, "id": resource_id}
        ):
            raise HTTPException(status_code=403, detail="access_denied")

    def verify_bearer(self, bearer_token: str, action: str) -> dict[str, Any]:
        if not bearer_token or not TOKEN_RE.fullmatch(bearer_token):
            raise HTTPException(status_code=401, detail="session_expired")

        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select identity_json
                    from public.bw_sessions
                    where token_hash = %s and expires_at > now()
                    """,
                    (digest(bearer_token),),
                )
                row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="session_expired")

        identity = row["identity_json"]
        self.authorize_identity(identity, action)
        return identity


def check_access(
    request: Request,
    *,
    settings: Settings,
    bridge: BaseWorkBridge | None,
    action: str,
    allow_ingest: bool = False,
) -> str:
    """Единая проверка доступа для /api/* и /health (токен расширения или сессия BaseWork)."""
    ingest_hdr = request.headers.get("X-Ingest-Token")
    auth_hdr = request.headers.get("Authorization") or ""
    bearer_val = auth_hdr[7:].strip() if auth_hdr.startswith("Bearer ") else ""

    if ingest_hdr is not None:
        if not settings.ingest_api_token or not secrets.compare_digest(ingest_hdr, settings.ingest_api_token):
            raise HTTPException(status_code=401, detail="Неверный токен приёма.")
        if not allow_ingest or action not in INGEST_ALLOWED_ACTIONS:
            raise HTTPException(status_code=403, detail="Токен приёма не даёт прав на это действие.")
        return "extension"

    if (
        allow_ingest
        and action in INGEST_ALLOWED_ACTIONS
        and settings.ingest_api_token
        and bearer_val
        and secrets.compare_digest(bearer_val, settings.ingest_api_token)
    ):
        return "extension"

    if bridge is not None:
        if not bearer_val:
            raise HTTPException(status_code=401, detail="session_required")
        identity = bridge.verify_bearer(bearer_val, action)
        return str(identity["sub"])

    return "local"
