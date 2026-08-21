"""Shared dialect-aware insert helpers for idempotent collectors."""

from sqlalchemy import Table
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session


def build_insert_ignore(table: Table, dialect_name: str):
    """INSERT ... ON CONFLICT DO NOTHING statement factory, portable across
    PostgreSQL (prod) and SQLite (tests); anything else fails fast."""
    if dialect_name == "postgresql":
        return pg_insert(table).on_conflict_do_nothing()
    if dialect_name == "sqlite":
        return sqlite_insert(table).on_conflict_do_nothing()
    raise RuntimeError(f"unsupported dialect: {dialect_name}")


def insert_ignore(session: Session, table: Table, values: list[dict]) -> int:
    """Execute a conflict-skipping batch insert; returns newly inserted rows.

    Handles both DB-level duplicates and duplicates inside the batch itself,
    so callers never need a read-before-write precheck.
    """
    stmt = build_insert_ignore(table, session.bind.dialect.name)
    return session.execute(stmt.values(values)).rowcount
