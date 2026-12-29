import sqlite3

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import memory_db
from app.main import app
from app.memory import Memory
from app.migrate_memory import migrate


def test_invalid_database_does_not_fall_back(monkeypatch, tmp_path, caplog):
    path = tmp_path / "fallback.sqlite"
    monkeypatch.setenv("MEMORY_DB", str(path))
    monkeypatch.setenv("DATABASE_URL", "invalid://private-password")
    response = TestClient(app).get("/api/threads?project_id=demo")
    assert response.status_code == 503
    assert "private-password" not in response.text + caplog.text
    assert not path.exists()


def test_neon_connection_settings(monkeypatch):
    url = "postgresql://user:example@demo-pooler.example.neon.tech/db?sslmode=require&channel_binding=require"
    monkeypatch.setattr(memory_db.psycopg, "connect", lambda dsn, **kw: (dsn, kw))
    dsn, settings = memory_db._connect(url)
    assert dsn == url
    assert settings["sslmode"] == "verify-full"
    assert settings["prepare_threshold"] is None


def test_neon_migration_and_api(monkeypatch, tmp_path):
    pgserver = pytest.importorskip("pgserver")
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "original.sqlite"))
    monkeypatch.setenv("RECENT_TURNS", "1")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    memory = Memory("owner", "project")
    tid = memory.create()
    memory.save(tid, "I prefer examples", "OK", [], "abc")
    memory.save(
        tid,
        "Where is authentication?",
        "See auth.py",
        [{"file_path": "auth.py"}],
        "abc",
    )
    before = memory.history(tid)
    with pgserver.get_server(tmp_path / "pg") as server:
        monkeypatch.setenv("DATABASE_URL", server.get_uri())
        # Fail after the threads and turns have been inserted.
        broken = tmp_path / "broken.sqlite"
        broken.write_bytes((tmp_path / "original.sqlite").read_bytes())
        with sqlite3.connect(broken) as db:
            db.execute("DROP TABLE notes")
        db.close()
        with monkeypatch.context() as patch:
            patch.setenv("MEMORY_DB", str(broken))
            with pytest.raises(sqlite3.OperationalError):
                migrate()
        assert memory.threads() == []
        assert migrate() == {"threads": 1, "turns": 2, "notes": 2}
        with pytest.raises(ValueError, match="already contains"):
            migrate()
        assert memory.threads()[0]["thread_id"] == tid
        assert memory.history(tid)["turns"][-1]["sources"] == [{"file_path": "auth.py"}]
        assert memory.history(tid)["summary"] == before["summary"]
        assert "authentication" in memory.context(tid, "Where is it?", "abc")[0]
        assert len(memory.notes()) == 2
        assert not Memory("other", "project").threads()
        with pytest.raises(HTTPException):
            Memory("owner", "other").history(tid)
        memory.save(tid, "I prefer examples", "Of course", [], "abc")
        assert len(memory.history(tid)["turns"]) == 3
        assert len(memory.notes()) == 2
        note = memory.notes()[0]["id"]
        memory.edit(note, "changed")
        assert memory.notes("changed")[0]["content"] == "changed"
        memory.edit(note)
        memory.clear(tid, delete=True)
        assert not memory.threads() and not memory.notes()
        client = TestClient(app)
        url = "/api/threads"
        params = {"project_id": "test"}
        new = client.post(url, params=params).json()["thread_id"]
        assert client.get(url, params=params).json()[0]["thread_id"] == new
        assert TestClient(app).get(url + "/" + new, params=params).status_code == 404
        assert (
            client.delete(url + "/" + new + "/memory", params=params).status_code == 200
        )
        assert client.delete(url + "/" + new, params=params).status_code == 200
    monkeypatch.delenv("DATABASE_URL")
    assert memory.history(tid) == before
