"""SQLite schema, connection helpers, and insert functions."""
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

DB_PATH = Path(__file__).parent.parent / "data" / "xiao.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT    NOT NULL,
    port        TEXT,
    note        TEXT
);

-- One row per network per scan sweep
CREATE TABLE IF NOT EXISTS wifi_observations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    wall_time   TEXT    NOT NULL,
    session_id  INTEGER REFERENCES sessions(id),
    board_ts    REAL,
    ssid        TEXT,
    bssid       TEXT,
    rssi        INTEGER,
    channel     INTEGER,
    auth        TEXT
);

-- One row per unique BLE device per scan window
CREATE TABLE IF NOT EXISTS ble_observations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    wall_time   TEXT    NOT NULL,
    session_id  INTEGER REFERENCES sessions(id),
    board_ts    REAL,
    address     TEXT,
    addr_type   TEXT,
    rssi        INTEGER,
    connectable INTEGER,
    name        TEXT
);

-- Aggregate crowd density snapshot per BLE scan window
CREATE TABLE IF NOT EXISTS crowd_snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    wall_time   TEXT    NOT NULL,
    session_id  INTEGER REFERENCES sessions(id),
    board_ts    REAL,
    count       INTEGER,     -- unique BLE MACs = proxy for nearby devices/people
    connectable INTEGER,
    passive     INTEGER
);

-- Board system stats
CREATE TABLE IF NOT EXISTS system_stats (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    wall_time   TEXT    NOT NULL,
    session_id  INTEGER REFERENCES sessions(id),
    board_ts    REAL,
    cpu_temp_c  REAL,
    free_mem_b  INTEGER,
    uptime_s    REAL
);

CREATE INDEX IF NOT EXISTS idx_wifi_time    ON wifi_observations(wall_time);
CREATE INDEX IF NOT EXISTS idx_wifi_ssid    ON wifi_observations(ssid);
CREATE INDEX IF NOT EXISTS idx_ble_time     ON ble_observations(wall_time);
CREATE INDEX IF NOT EXISTS idx_ble_addr     ON ble_observations(address);
CREATE INDEX IF NOT EXISTS idx_crowd_time   ON crowd_snapshots(wall_time);
CREATE INDEX IF NOT EXISTS idx_sys_time     ON system_stats(wall_time);
"""


def get_connection(db_path=None):
    path = Path(db_path) if db_path else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db(db_path=None):
    conn = get_connection(db_path)
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def start_session(conn, port, note=None):
    cur = conn.execute(
        "INSERT INTO sessions (started_at, port, note) VALUES (?, ?, ?)",
        (now_iso(), port, note),
    )
    conn.commit()
    return cur.lastrowid


def insert_wifi(conn, session_id, rec):
    conn.execute(
        """INSERT INTO wifi_observations
           (wall_time, session_id, board_ts, ssid, bssid, rssi, channel, auth)
           VALUES (?,?,?,?,?,?,?,?)""",
        (now_iso(), session_id, rec.get("ts"), rec.get("ssid"), rec.get("bssid"),
         rec.get("rssi"), rec.get("channel"), rec.get("auth")),
    )


def insert_ble(conn, session_id, rec):
    conn.execute(
        """INSERT INTO ble_observations
           (wall_time, session_id, board_ts, address, addr_type, rssi, connectable, name)
           VALUES (?,?,?,?,?,?,?,?)""",
        (now_iso(), session_id, rec.get("ts"), rec.get("address"), rec.get("addr_type"),
         rec.get("rssi"), int(bool(rec.get("connectable"))), rec.get("name")),
    )


def insert_crowd(conn, session_id, rec):
    conn.execute(
        """INSERT INTO crowd_snapshots
           (wall_time, session_id, board_ts, count, connectable, passive)
           VALUES (?,?,?,?,?,?)""",
        (now_iso(), session_id, rec.get("ts"), rec.get("count"),
         rec.get("connectable"), rec.get("passive")),
    )


def insert_system(conn, session_id, rec):
    conn.execute(
        """INSERT INTO system_stats
           (wall_time, session_id, board_ts, cpu_temp_c, free_mem_b, uptime_s)
           VALUES (?,?,?,?,?,?)""",
        (now_iso(), session_id, rec.get("ts"), rec.get("cpu_temp_c"),
         rec.get("free_mem_b"), rec.get("uptime_s")),
    )
