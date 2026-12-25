"""Сборка ZIP-архива Chrome-расширения BaseWork с подстановкой URL сервера."""
from __future__ import annotations

import html
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
import zipfile

EXTENSION_FILES: tuple[str, ...] = (
    "manifest.json",
    "background.js",
    "content.js",
    "content.css",
    "page-hook.js",
    "popup.html",
    "popup.js",
    "popup.css",
)

DEFAULT_EXTENSION_URL = "http://127.0.0.1:8000"
EXTENSION_ARCHIVE_NAME = "basework-wb-compare-extension.zip"
_NETLOC_RE = re.compile(r"^[a-z0-9.-]+(?::\d{1,5})?$")
_FIXED_ZIP_DT = (2026, 1, 1, 0, 0, 0)


def normalize_origin(raw: str | None) -> str | None:
    """Валидирует и нормализует origin вида https://host[:port] без пути и спецсимволов."""
    val = str(raw or "").strip().rstrip("/")
    if not val or any(ch in val for ch in "\r\n\t '\"<>\\"):
        return None
    parsed = urlsplit(val)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        return None
    netloc = parsed.netloc.lower()
    if not _NETLOC_RE.fullmatch(netloc):
        return None
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        return None
    return f"{parsed.scheme}://{netloc}"


def read_extension_version(extension_dir: Path) -> str:
    """Читает версию расширения из extension/manifest.json."""
    manifest_path = extension_dir / "manifest.json"
    if not manifest_path.is_file():
        return "0.2.0"
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        return str(data.get("version") or "0.2.0")
    except (OSError, ValueError):
        return "0.2.0"


def _patch_extension_file(filename: str, raw_bytes: bytes, server_url: str) -> bytes:
    """Подставляет URL сервера в копию файла для архива, не изменяя исходники на диске."""
    if server_url == DEFAULT_EXTENSION_URL:
        return raw_bytes

    if filename in {"background.js", "popup.js"}:
        text = raw_bytes.decode("utf-8")
        js_literal = json.dumps(server_url, ensure_ascii=False)
        patched = text.replace(f'"{DEFAULT_EXTENSION_URL}"', js_literal)
        return patched.encode("utf-8")

    if filename == "popup.html":
        text = raw_bytes.decode("utf-8")
        html_val = html.escape(server_url, quote=True)
        patched = text.replace(f'placeholder="{DEFAULT_EXTENSION_URL}"', f'placeholder="{html_val}"')
        return patched.encode("utf-8")

    if filename == "manifest.json":
        parsed = urlsplit(server_url)
        if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost"}:
            data = json.loads(raw_bytes.decode("utf-8"))
            perms = list(data.get("host_permissions") or [])
            pattern = f"{server_url}/*"
            if pattern not in perms:
                perms.append(pattern)
                data["host_permissions"] = perms
            return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    return raw_bytes


def build_extension_zip(extension_dir: Path, *, server_url: str | None = None) -> bytes:
    """Упаковывает файлы Chrome-расширения в ZIP-архив (файлы в корне архива)."""
    if not extension_dir.is_dir():
        raise FileNotFoundError(f"Каталог расширения не найден: {extension_dir}")

    effective_url = normalize_origin(server_url) or DEFAULT_EXTENSION_URL
    buf = BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_name in EXTENSION_FILES:
            src = extension_dir / rel_name
            if not src.is_file():
                raise FileNotFoundError(f"Отсутствует файл расширения: {src}")
            content = _patch_extension_file(rel_name, src.read_bytes(), effective_url)
            info = zipfile.ZipInfo(filename=rel_name, date_time=_FIXED_ZIP_DT)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, content)
    return buf.getvalue()


def write_repo_extension_zip(app_root: Path, *, server_url: str | None = None) -> Path:
    """Собирает статический ZIP-архив расширения в downloads/ репозитория."""
    out_dir = app_root / "downloads"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / EXTENSION_ARCHIVE_NAME
    out_path.write_bytes(build_extension_zip(app_root / "extension", server_url=server_url))
    return out_path


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    target = write_repo_extension_zip(root)
    print(f"Собран архив расширения: {target}")
