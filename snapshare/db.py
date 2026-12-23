"""Lightweight database layer supporting SQLite and PostgreSQL."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - optional when running SQLite-only
    psycopg = None
    dict_row = None


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _qmark_to_pyformat(sql: str) -> str:
    """Translate SQLite '?' placeholders outside quoted literals into '%s'."""
    out: list[str] = []
    in_single = False
    in_double = False
    i = 0
    length = len(sql)
    while i < length:
        ch = sql[i]
        if ch == "'" and not in_double:
            if in_single and i + 1 < length and sql[i + 1] == "'":
                out.append("''")
                i += 2
                continue
            in_single = not in_single
            out.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            out.append(ch)
        elif ch == "?" and not in_single and not in_double:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _sqlite_path_from_url(database_url: str) -> str:
    if database_url == "sqlite:///:memory:":
        return ":memory:"
    if database_url.startswith("sqlite:///"):
        raw = database_url[len("sqlite:///") :]
        path = Path(raw)
        path.parent.mkdir(parents=True, exist_ok=True)
        return str(path)
    raise ValueError(f"Unsupported SQLite URL format: {database_url}")


def _normalize_row(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    d = dict(row)
    for key, val in list(d.items()):
        if isinstance(val, memoryview):
            d[key] = bytes(val)
    return d


class Database:
    """Dual-backend database helper for SQLite and PostgreSQL."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        if database_url.startswith("sqlite://"):
            self.backend = "sqlite"
            self.sqlite_path = _sqlite_path_from_url(database_url)
        elif database_url.startswith("postgresql://"):
            if psycopg is None:
                raise RuntimeError(
                    "PostgreSQL DATABASE_URL configured, but psycopg is not installed."
                )
            self.backend = "postgresql"
            self.sqlite_path = ""
        else:
            raise ValueError(f"Unsupported DATABASE_URL scheme: {database_url}")

    def connect(self):
        if self.backend == "sqlite":
            conn = sqlite3.connect(self.sqlite_path, timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            if self.sqlite_path != ":memory:":
                conn.execute("PRAGMA journal_mode = WAL")
            return conn
        assert psycopg is not None and dict_row is not None
        try:
            return psycopg.connect(
                self.database_url,
                row_factory=dict_row,
                prepare_threshold=None,
                connect_timeout=8,
            )
        except Exception as exc:
            msg = str(exc)
            if ".supabase.co" in self.database_url and "pooler." not in self.database_url:
                msg += (
                    " (Hint: db.<ref>.supabase.co is IPv6-only; on Render use the IPv4 "
                    "Supabase Transaction Pooler URL on pooler.supabase.com:6543.)"
                )
            raise RuntimeError(msg) from exc

    @contextmanager
    def session(self) -> Iterator[Any]:
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _prepare(self, sql: str) -> str:
        return sql if self.backend == "sqlite" else _qmark_to_pyformat(sql)

    def execute(self, sql: str, params: tuple | list = ()) -> int:
        prepared = self._prepare(sql)
        with self.session() as conn:
            cur = conn.cursor()
            cur.execute(prepared, tuple(params))
            return cur.rowcount

    def executescript(self, statements: list[str]) -> None:
        with self.session() as conn:
            cur = conn.cursor()
            for stmt in statements:
                cleaned = stmt.strip()
                if cleaned:
                    cur.execute(self._prepare(cleaned))

    def insert(self, sql: str, params: tuple | list = ()) -> int:
        """Execute an INSERT statement and return the new row id."""
        sql_clean = sql.strip().rstrip(";")
        if "RETURNING" not in sql_clean.upper():
            sql_clean = f"{sql_clean} RETURNING id"
        prepared = self._prepare(sql_clean)
        with self.session() as conn:
            cur = conn.cursor()
            cur.execute(prepared, tuple(params))
            row = cur.fetchone()
            if row is not None:
                if isinstance(row, dict):
                    return int(row["id"])
                return int(row[0])
            return int(cur.lastrowid)

    def query_one(self, sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
        prepared = self._prepare(sql)
        with self.session() as conn:
            cur = conn.cursor()
            cur.execute(prepared, tuple(params))
            return _normalize_row(cur.fetchone())

    def query_all(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        prepared = self._prepare(sql)
        with self.session() as conn:
            cur = conn.cursor()
            cur.execute(prepared, tuple(params))
            rows = cur.fetchall()
            return [_normalize_row(r) for r in rows if r is not None]  # type: ignore[misc]

    def ping(self) -> tuple[bool, str | None]:
        try:
            row = self.query_one("SELECT 1 AS ok")
            return bool(row and row.get("ok") == 1), None
        except Exception as exc:  # pragma: no cover
            return False, str(exc)
