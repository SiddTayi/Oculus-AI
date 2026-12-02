import sqlite3

from oculus_dashboard.memory import MemoryDB
from oculus_dashboard.memory.db import MIGRATIONS


def tables(db):
    return {r[0] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")}


def test_fresh_db_is_fully_migrated(db):
    assert db.schema_version() == len(MIGRATIONS)
    assert {"minute_agg", "hour_agg", "events", "nudges", "conversations", "debriefs", "meta"} <= tables(db)


def test_migrate_is_idempotent(db):
    assert db.migrate() == len(MIGRATIONS)
    assert db.schema_version() == len(MIGRATIONS)


def test_upgrade_from_older_version_keeps_data(tmp_path):
    path = tmp_path / "m.db"
    raw = sqlite3.connect(path)
    for stmt in MIGRATIONS[0].split(";"):
        if stmt.strip():
            raw.execute(stmt)
    raw.execute("PRAGMA user_version=1")
    raw.execute("INSERT INTO nudges (id, ts) VALUES ('a', '2026-01-01T00:00:00Z')")
    raw.commit(); raw.close()
    db = MemoryDB(path)
    assert db.schema_version() == len(MIGRATIONS)
    assert "meta" in tables(db)
    assert db.query("SELECT id FROM nudges")[0]["id"] == "a"


def test_failed_migration_rolls_back(db):
    before = db.schema_version()
    import pytest

    with pytest.raises(sqlite3.OperationalError):
        db.migrate(MIGRATIONS + ["CREATE TABLE ok_t (a); CREATE TABLE ok_t (a)"])
    assert db.schema_version() == before
    assert "ok_t" not in tables(db)


def test_file_db_uses_wal(tmp_path):
    db = MemoryDB(tmp_path / "sub" / "m.db")
    assert db.query("PRAGMA journal_mode")[0][0] == "wal"
