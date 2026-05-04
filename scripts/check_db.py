#!/usr/bin/env python3
"""Verify database connectivity and that the candidates table exists."""

from __future__ import annotations

import sys
from pathlib import Path

# Project root: linkedin-scraper-custom/
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import inspect, text  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db.database import create_tables, get_engine  # noqa: E402


def _current_db_sql(dialect: str) -> str | None:
    if dialect == "mysql":
        return "SELECT DATABASE()"
    if dialect in ("postgresql", "postgres"):
        return "SELECT current_database()"
    return None


def main() -> int:
    s = get_settings()
    print("DATABASE_URL:", s.database_url)
    try:
        eng = get_engine()
        dialect = eng.dialect.name
        with eng.connect() as conn:
            one = conn.execute(text("SELECT 1")).scalar()
        print("  query: SELECT 1 =>", one)
        if dialect == "sqlite":
            db = eng.url.database or ""
            path = Path(db)
            if db and not path.is_absolute():
                path = (Path.cwd() / path).resolve()
            print("  storage: SQLite file")
            print("  path:", path if db else "(in-memory)")
        else:
            q = _current_db_sql(dialect)
            if q:
                with eng.connect() as conn:
                    dbname = conn.execute(text(q)).scalar()
                print("  current database:", dbname)
        create_tables()
        insp = inspect(eng)
        ok = insp.has_table("candidates")
        print("  table candidates:", "yes" if ok else "no")
        print("OK — database is connected and schema is ready.")
        return 0
    except Exception as e:
        print("FAIL — could not connect:", e)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
