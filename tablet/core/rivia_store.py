# rivia_store.py: where each part of Rivia keeps its data.
#
#   core.db          core:    tools (the tool table), calls (the call log)
#   backup-state.db  backup:  the backup's and sign-in check's notes (Drive file ids, hashes, check day)
#
# places.db, approvals.db and scheduler.db were retired on Dec 7, 2026 (their one-time copy
# code was removed in refactor piece 3d). Old DBs may still carry a harmless
# "migrated_from_scheduler" meta row from that earlier copy; nothing reads it.
import os
import sqlite3

RIVIA_DIR = os.path.expanduser(os.environ.get("RIVIA_DIR", "~/rivia"))
META_SCHEMA = "create table if not exists meta(key text primary key, value text);"


def rivia_dir():
    """The data folder. Tests point RIVIA_DIR at a throwaway folder."""
    return RIVIA_DIR


def db_path(name):
    return os.path.join(rivia_dir(), name + ".db")


def connect(name, schema):
    """Open <name>.db (created if needed) with its schema and a meta table."""
    path = db_path(name)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    con.executescript(META_SCHEMA + schema)
    return con


def get_meta(con, key, default=None):
    row = con.execute("select value from meta where key=?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(con, key, value):
    con.execute("insert or replace into meta values(?,?)", (key, str(value)))
