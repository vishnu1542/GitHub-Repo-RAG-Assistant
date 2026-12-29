"""Copy a local memory snapshot into an empty PostgreSQL memory schema."""

import os
import sqlite3
from contextlib import closing

from dotenv import load_dotenv
from fastapi import HTTPException

from app.memory_db import database, sqlite_path


def migrate():
    if not os.getenv("DATABASE_URL", "").strip():
        raise ValueError(
            "Set DATABASE_URL to your Neon connection string before migrating."
        )
    path = sqlite_path().resolve()
    if not path.is_file():
        raise ValueError("No existing SQLite database found at MEMORY_DB.")
    counts = {}
    with (
        closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source,
        database(write=True) as target,
    ):
        source.execute("BEGIN")
        target.execute("LOCK TABLE threads, turns, notes IN EXCLUSIVE MODE")
        if target.execute("SELECT 1 FROM threads LIMIT 1").fetchone():
            raise ValueError(
                "Destination already contains conversations. Nothing was copied."
            )
        for table, columns, order in (
            ("threads", "id,owner,project,title,summary,updated", "rowid"),
            ("turns", "thread,question,answer,sources,sha,created", "seq"),
            ("notes", "id,thread,kind,content,sha,updated", "rowid"),
        ):
            rows = source.execute(f"SELECT {columns} FROM {table} ORDER BY {order}")
            placeholders = ",".join(["%s"] * len(columns.split(",")))
            with target.connection.cursor() as cursor:
                cursor.executemany(
                    f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", rows
                )
            count = target.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
            if count != source.execute(f"SELECT count(*) FROM {table}").fetchone()[0]:
                raise RuntimeError("Row count mismatch. Migration rolled back.")
            counts[table] = count
    return counts


if __name__ == "__main__":
    load_dotenv()
    try:
        print("Copied to PostgreSQL", migrate())
    except HTTPException as exc:
        raise SystemExit(exc.detail) from None
    except (ValueError, sqlite3.Error, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
