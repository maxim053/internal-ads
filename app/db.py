"""Пул соединений PostgreSQL и идемпотентное применение схемы."""
from pathlib import Path
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def create_pool(dsn: str, min_size: int = 1, max_size: int = 10) -> ConnectionPool:
    """Создаёт пул соединений psycopg без немедленного открытия в момент импорта."""
    return ConnectionPool(
        conninfo=dsn,
        min_size=min_size,
        max_size=max_size,
        open=False,
        check=ConnectionPool.check_connection,
        kwargs={"row_factory": dict_row},
    )


def init_schema(pool: ConnectionPool) -> None:
    """Применяет schema.sql к PostgreSQL."""
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.commit()
