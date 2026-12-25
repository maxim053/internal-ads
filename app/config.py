"""Конфигурация сервиса сравнения карточек WB."""
from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    """Параметры запуска FastAPI-сервиса и подключения к PostgreSQL."""

    app_root: Path
    database_url: str
    app_version: str
    basework_issuer: str
    basework_origin: str
    seed_sample_on_empty: bool
    pool_min_size: int
    pool_max_size: int
    basework_config_path: str = ""
    ingest_api_token: str = ""
    wb_api_base_url: str = ""
    wb_api_token: str = ""
    daily_sync_interval_minutes: int = 0
    our_brands: tuple[str, ...] = ()
    our_sellers: tuple[str, ...] = ()


def load_settings() -> Settings:
    """Читает настройки из переменных окружения с безопасными значениями для локального запуска."""
    app_root = Path(__file__).resolve().parent.parent
    return Settings(
        app_root=app_root,
        database_url=os.getenv(
            "DATABASE_URL",
            "postgresql://basework:basework@127.0.0.1:5435/wb_compare",
        ),
        app_version=os.getenv("APP_VERSION", "0.2.0"),
        basework_issuer=os.getenv("BASEWORK_ISSUER", "").strip().rstrip("/"),
        basework_origin=os.getenv("BASEWORK_ORIGIN", "").strip().rstrip("/"),
        seed_sample_on_empty=os.getenv("SEED_SAMPLE_ON_EMPTY", "0").strip() in {"1", "true", "yes"},
        pool_min_size=int(os.getenv("PG_POOL_MIN_SIZE", "1")),
        pool_max_size=int(os.getenv("PG_POOL_MAX_SIZE", "10")),
        basework_config_path=os.getenv("BASEWORK_CONFIG_PATH", "").strip(),
        ingest_api_token=os.getenv("INGEST_API_TOKEN", "").strip(),
        wb_api_base_url=os.getenv("WB_API_BASE_URL", "").strip().rstrip("/"),
        wb_api_token=os.getenv("WB_API_TOKEN", "").strip(),
        daily_sync_interval_minutes=int(os.getenv("DAILY_SYNC_INTERVAL_MINUTES", "0")),
        our_brands=tuple(b.strip() for b in os.getenv("OUR_BRANDS", "DEMO_BRAND").split(",") if b.strip()),
        our_sellers=tuple(s.strip() for s in os.getenv("OUR_SELLERS", "").split(",") if s.strip()),
    )
