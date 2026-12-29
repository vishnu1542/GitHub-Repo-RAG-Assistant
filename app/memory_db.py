"""Storage for private conversation memory, independent of the code index."""

import logging
import os
import sqlite3
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import certifi
import psycopg
from fastapi import HTTPException
from psycopg.rows import dict_row

log = logging.getLogger(__name__)


def schema(postgres):
    seq = "BIGINT GENERATED ALWAYS AS IDENTITY" if postgres else "INTEGER"
    timestamp = "TIMESTAMPTZ" if postgres else "TEXT"
    return f"""
CREATE TABLE IF NOT EXISTS threads(
 id TEXT PRIMARY KEY, owner TEXT NOT NULL, project TEXT NOT NULL, title TEXT DEFAULT 'New conversation',
 summary TEXT DEFAULT '', updated {timestamp} DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS scope ON threads(owner,project);
CREATE TABLE IF NOT EXISTS turns(
 seq {seq} PRIMARY KEY, thread TEXT REFERENCES threads ON DELETE CASCADE,
 question TEXT, answer TEXT, sources TEXT, sha TEXT, created {timestamp} DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS history ON turns(thread, seq);
CREATE TABLE IF NOT EXISTS notes(
 id TEXT PRIMARY KEY, thread TEXT REFERENCES threads ON DELETE CASCADE,
 kind TEXT, content TEXT, sha TEXT, updated {timestamp} DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(thread,kind,content));
"""


def sqlite_path():
    return Path(os.getenv("MEMORY_DB", "data/memory.sqlite3"))


class Session:
    def __init__(self, connection, postgres):
        self.connection = connection
        self.postgres = postgres

    def execute(self, sql, args=()):
        # All placeholders are for values in our own static queries.
        if self.postgres:
            sql = sql.replace("?", "%s")
        return self.connection.execute(sql, args)


def _connect(url):
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise HTTPException(503, "Invalid DATABASE_URL.") from None
    if parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname:
        raise HTTPException(503, "Invalid PostgreSQL DATABASE_URL.")
    kwargs = {}
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        kwargs["sslmode"] = "verify-full"
        kwargs["sslrootcert"] = certifi.where()
    return psycopg.connect(
        url, row_factory=dict_row, connect_timeout=12, prepare_threshold=None, **kwargs
    )


@lru_cache(maxsize=1)
def _initialize(url):
    # Transaction-scoped locks and settings also work with Neon's pooler.
    with _connect(url) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(871027346)")
        conn.execute("CREATE SCHEMA IF NOT EXISTS rag_memory")
        conn.execute("SET LOCAL search_path TO rag_memory")
        for statement in schema(True).split(";"):
            if statement.strip():
                conn.execute(statement)


@contextmanager
def database(*, write=False):
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        try:
            _initialize(url)
            with _connect(url) as conn:
                conn.execute("SET LOCAL search_path TO rag_memory")
                conn.execute("SET LOCAL TIME ZONE 0")
                yield Session(conn, True)
        except psycopg.Error as exc:
            # Never include connection strings or private rows in API/log output.
            log.error("PostgreSQL memory error (%s)", type(exc).__name__)
            raise HTTPException(
                503,
                "Conversation database unavailable. Check DATABASE_URL and Neon access.",
            ) from None
        return

    path = sqlite_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(schema(False))
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield Session(db, False)
    finally:
        db.close()
