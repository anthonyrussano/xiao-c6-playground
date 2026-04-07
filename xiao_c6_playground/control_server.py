"""
Control Server — the "brain" of the system.

The Pico keypad polls GET /api/status and POSTs to /api/press/{id}.
Each of the 16 buttons maps to a service, pipeline, or system action.

Run: uv run xiao control --xiao-port /dev/ttyACM1

Button layout (4×4 grid):
  [0]WiFi  [1]BLE   [2]Sys   [3]●Collect
  [4]Dash  [5]Viz   [6]WiFi↑ [7]BLE↑
  [8]Norm  [9]Aggr [10]CSV  [11]Vacuum
 [12]Stats [13]Depl [14]✗Err [15]■Stop
"""
import json
import threading
import subprocess
import time
import sqlite3
import csv
import gc
import sys
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from pathlib import Path
from typing import Optional

import serial
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .db import DB_PATH, get_connection, init_db, start_session
from .db import insert_wifi, insert_ble, insert_crowd, insert_system

# ── States & colours ──────────────────────────────────────────────────────────

class S(str, Enum):
    OFF     = "off"
    PENDING = "pending"   # amber pulse — transitioning
    RUNNING = "running"   # green pulse — active
    FAILED  = "failed"    # red solid
    SUCCESS = "success"   # cyan flash then → off

# Base RGB per state (Pico applies pulse modulation for PENDING/RUNNING)
STATE_RGB = {
    S.OFF:     (25,  25,  25),
    S.PENDING: (200, 120,  0),
    S.RUNNING: (0,  180,  40),
    S.FAILED:  (200,   0,   0),
    S.SUCCESS: (0,  220, 180),
}

PULSE_STATES = {S.PENDING, S.RUNNING}

# Per-button accent colours when RUNNING (overrides green default)
BUTTON_RUN_RGB = {
    0:  (0,   80,  255),   # WiFi  → blue
    1:  (150,  0,  255),   # BLE   → purple
    2:  (0,  160,  80),    # Sys   → teal
    3:  (255, 255, 255),   # All   → white
    4:  (0,  200, 200),    # Dash  → cyan
    5:  (160, 80,  255),   # Viz   → violet
    6:  (0,   80,  255),   # WiFi↑ → blue flash
    7:  (150,  0,  255),   # BLE↑  → purple flash
    8:  (255, 180,  0),    # Norm  → gold
    9:  (255, 120,  0),    # Aggr  → orange
    10: (0,  200, 100),    # CSV   → green
    11: (100, 200, 255),   # Vacum → light blue
    12: (200, 200, 200),   # Stats → white
    13: (255, 200,  0),    # Deploy→ amber
    14: (180, 180, 180),   # ClrErr→ grey
    15: (255,   0,   0),   # Stop  → red
}

# ── Button definitions ────────────────────────────────────────────────────────

BUTTONS = [
    # id, label,            kind      (toggle=persistent, oneshot=momentary, pipeline=bg task)
    (0,  "WiFi Collect",   "toggle"),
    (1,  "BLE Collect",    "toggle"),
    (2,  "Sys Stats",      "toggle"),
    (3,  "Collect All",    "toggle"),
    (4,  "Dashboard",      "toggle"),
    (5,  "Gen Viz",        "pipeline"),
    (6,  "WiFi Scan Now",  "oneshot"),
    (7,  "BLE Scan Now",   "oneshot"),
    (8,  "Normalize",      "pipeline"),
    (9,  "Aggregate",      "pipeline"),
    (10, "Export CSV",     "pipeline"),
    (11, "DB Vacuum",      "pipeline"),
    (12, "DB Stats",       "oneshot"),
    (13, "Deploy XIAO",    "oneshot"),
    (14, "Clear Errors",   "oneshot"),
    (15, "Stop All",       "oneshot"),
]

BTN = {b[0]: {"label": b[1], "kind": b[2]} for b in BUTTONS}

# ── Runtime state ─────────────────────────────────────────────────────────────

class Runtime:
    def __init__(self):
        self.lock       = threading.Lock()
        self.states     = {i: S.OFF for i in range(16)}
        self.log        = deque(maxlen=200)
        self.xiao_port  = "/dev/ttyACM1"
        self.db_path    = DB_PATH

        # Collector
        self._col_thread: Optional[threading.Thread] = None
        self._col_serial: Optional[serial.Serial]    = None
        self._col_stop   = threading.Event()
        self._col_flags  = {"wifi": True, "ble": True, "sys": True}
        self._session_id: Optional[int]              = None

        # Dashboard subprocess
        self._dash_proc: Optional[subprocess.Popen] = None

        # Pipeline executor
        self._executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="pipeline")

    # ── Helpers ───────────────────────────────────────────────────────────────

    def set_state(self, btn_id: int, state: S):
        with self.lock:
            self.states[btn_id] = state

    def get_state(self, btn_id: int) -> S:
        with self.lock:
            return self.states[btn_id]

    def append_log(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        entry = f"[{ts}] {msg}"
        self.log.append(entry)
        print(entry, flush=True)

    # ── Collector thread ──────────────────────────────────────────────────────

    def _collector_worker(self):
        conn = init_db(self.db_path)
        self._session_id = start_session(conn, self.xiao_port, note="control_server")
        sid = self._session_id
        pending = []
        FLUSH = 20

        try:
            ser = serial.Serial(self.xiao_port, 115200, timeout=2)
            self._col_serial = ser
            self.append_log(f"Collector: opened {self.xiao_port}")

            while not self._col_stop.is_set():
                try:
                    raw = ser.readline()
                except Exception as e:
                    self.append_log(f"Collector serial error: {e}")
                    break

                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("{"):
                    continue

                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue

                rtype = rec.get("type")
                flags = self._col_flags

                if   rtype == "wifi"   and flags["wifi"]: insert_wifi(conn, sid, rec)
                elif rtype == "ble"    and flags["ble"]:  insert_ble(conn, sid, rec)
                elif rtype == "crowd"  and flags["ble"]:  insert_crowd(conn, sid, rec)
                elif rtype == "system" and flags["sys"]:  insert_system(conn, sid, rec)
                elif rtype == "error":
                    self.append_log(f"XIAO error [{rec.get('source')}]: {rec.get('msg')}")

                pending.append(rec)
                if len(pending) >= FLUSH:
                    conn.commit()
                    pending.clear()

        except Exception as e:
            self.append_log(f"Collector failed: {e}")
            self.set_state(3, S.FAILED)
        finally:
            try:
                conn.commit()
                conn.close()
                if self._col_serial:
                    self._col_serial.close()
                    self._col_serial = None
            except Exception:
                pass

        self.append_log("Collector: stopped.")

    def start_collector(self):
        if self._col_thread and self._col_thread.is_alive():
            return
        self._col_stop.clear()
        self._col_thread = threading.Thread(
            target=self._collector_worker, daemon=True, name="collector"
        )
        self._col_thread.start()

    def stop_collector(self):
        self._col_stop.set()
        # Signal XIAO to pause
        try:
            if self._col_serial and self._col_serial.is_open:
                self._col_serial.write(b'p')
        except Exception:
            pass
        if self._col_thread:
            self._col_thread.join(timeout=5)
        self._col_thread = None

    def send_xiao_cmd(self, cmd: bytes):
        """Send a single-byte command to the XIAO over its serial port."""
        try:
            if self._col_serial and self._col_serial.is_open:
                self._col_serial.write(cmd)
                return True
            else:
                # Briefly open port just to send command
                ser = serial.Serial(self.xiao_port, 115200, timeout=1)
                ser.write(cmd)
                ser.close()
                return True
        except Exception as e:
            self.append_log(f"Failed to send XIAO cmd {cmd}: {e}")
            return False

    # ── Dashboard subprocess ──────────────────────────────────────────────────

    def start_dashboard(self):
        if self._dash_proc and self._dash_proc.poll() is None:
            return
        self._dash_proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn",
             "xiao_c6_playground.dashboard:app",
             "--host", "0.0.0.0", "--port", "8000"],
            cwd=str(Path(__file__).parent.parent),
        )
        self.append_log("Dashboard started at http://0.0.0.0:8000")

    def stop_dashboard(self):
        if self._dash_proc:
            self._dash_proc.terminate()
            try:
                self._dash_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._dash_proc.kill()
            self._dash_proc = None
        self.append_log("Dashboard stopped.")

    def dashboard_running(self) -> bool:
        return bool(self._dash_proc and self._dash_proc.poll() is None)


# ── Pipeline functions (run in executor threads) ──────────────────────────────

def _pipeline_normalize(db_path: Path, log):
    log("Normalize: starting…")
    conn = get_connection(db_path)
    conn.execute("UPDATE wifi_observations SET ssid='<hidden>' WHERE ssid IS NULL OR ssid=''")
    # Standardize auth mode strings
    for src, dst in [("WPA3","WPA3"),("WPA2","WPA2"),("WPA","WPA"),("OPEN","OPEN"),("NONE","OPEN")]:
        conn.execute(
            f"UPDATE wifi_observations SET auth=? WHERE auth LIKE ? AND auth NOT LIKE ?",
            (dst, f"%{src}%", f"%WPA3%" if src == "WPA2" else "%~%")
        )
    # Remove sub-second duplicate WiFi rows (same bssid within 1s)
    conn.execute("""
        DELETE FROM wifi_observations WHERE id NOT IN (
            SELECT MIN(id) FROM wifi_observations
            GROUP BY bssid, CAST(board_ts AS INTEGER)
        )
    """)
    n = conn.execute("SELECT changes()").fetchone()[0]
    conn.commit()
    conn.close()
    log(f"Normalize: done. {n} duplicate rows removed.")

def _pipeline_aggregate(db_path: Path, log):
    log("Aggregate: building hourly summaries…")
    conn = get_connection(db_path)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS hourly_crowd (
            hour        TEXT PRIMARY KEY,
            avg_count   REAL,
            max_count   INTEGER,
            min_count   INTEGER,
            samples     INTEGER
        );
        CREATE TABLE IF NOT EXISTS hourly_wifi (
            hour        TEXT,
            ssid        TEXT,
            avg_rssi    REAL,
            max_rssi    INTEGER,
            samples     INTEGER,
            PRIMARY KEY (hour, ssid)
        );
    """)
    conn.execute("""
        INSERT OR REPLACE INTO hourly_crowd (hour, avg_count, max_count, min_count, samples)
        SELECT
            strftime('%Y-%m-%dT%H:00:00', wall_time) AS hour,
            AVG(count), MAX(count), MIN(count), COUNT(*)
        FROM crowd_snapshots
        GROUP BY hour
    """)
    conn.execute("""
        INSERT OR REPLACE INTO hourly_wifi (hour, ssid, avg_rssi, max_rssi, samples)
        SELECT
            strftime('%Y-%m-%dT%H:00:00', wall_time) AS hour,
            ssid, AVG(rssi), MAX(rssi), COUNT(*)
        FROM wifi_observations
        WHERE ssid IS NOT NULL
        GROUP BY hour, ssid
    """)
    conn.commit()
    conn.close()
    log("Aggregate: done.")

def _pipeline_export_csv(db_path: Path, log):
    out = db_path.parent / "exports"
    out.mkdir(exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    tables = ["wifi_observations", "ble_observations", "crowd_snapshots",
              "system_stats", "sessions"]
    for tbl in tables:
        try:
            path = out / f"{tbl}.csv"
            rows = conn.execute(f"SELECT * FROM {tbl}").fetchall()
            cols = [d[0] for d in conn.execute(f"SELECT * FROM {tbl} LIMIT 0").description]
            with open(path, "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows(rows)
            log(f"Export: {tbl}.csv ({len(rows)} rows)")
        except Exception as e:
            log(f"Export {tbl} error: {e}")
    conn.close()
    log(f"Export: done → {out}")

def _pipeline_vacuum(db_path: Path, log):
    log("Vacuum: running VACUUM + ANALYZE…")
    conn = sqlite3.connect(str(db_path))
    conn.execute("VACUUM")
    conn.execute("ANALYZE")
    conn.close()
    log("Vacuum: done.")

def _pipeline_gen_viz(db_path: Path, log):
    log("Gen Viz: generating charts…")
    from .visualize import run_all
    files = run_all(db_path=db_path)
    log(f"Gen Viz: {len(files)} charts generated.")

def _pipeline_deploy_xiao(log):
    src = Path(__file__).parent.parent / "board" / "code.py"
    port = rt.xiao_port
    log(f"Deploy: {src} → {port}:/code.py")
    r = subprocess.run(
        ["mpremote", "connect", port, "cp", str(src), ":code.py"],
        capture_output=True, text=True,
    )
    if r.returncode == 0:
        log("Deploy: success. Reloading XIAO…")
        subprocess.run(
            ["mpremote", "connect", port, "exec",
             "import supervisor; supervisor.reload()"],
            capture_output=True,
        )
    else:
        raise RuntimeError(r.stderr.strip())

def _db_stats(db_path: Path, log):
    conn = sqlite3.connect(str(db_path))
    def q(sql): return conn.execute(sql).fetchone()[0]
    log(f"DB Stats ─────────────────────────────")
    log(f"  WiFi obs:      {q('SELECT COUNT(*) FROM wifi_observations')}")
    log(f"  Unique SSIDs:  {q('SELECT COUNT(DISTINCT ssid) FROM wifi_observations')}")
    log(f"  BLE obs:       {q('SELECT COUNT(*) FROM ble_observations')}")
    log(f"  Unique BLE:    {q('SELECT COUNT(DISTINCT address) FROM ble_observations')}")
    log(f"  Crowd snaps:   {q('SELECT COUNT(*) FROM crowd_snapshots')}")
    peak = conn.execute("SELECT count, wall_time FROM crowd_snapshots ORDER BY count DESC LIMIT 1").fetchone()
    if peak:
        log(f"  Peak crowd:    {peak[0]} @ {peak[1]}")
    log(f"──────────────────────────────────────")
    conn.close()


# ── Global runtime instance ───────────────────────────────────────────────────

rt = Runtime()

# ── FastAPI app ───────────────────────────────────────────────────────────────

app = FastAPI(title="XIAO Control Server", docs_url=None)


def _button_response(btn_id: int):
    """Build the RGB + state dict for a single button."""
    state = rt.get_state(btn_id)
    r, g, b = STATE_RGB[state]
    if state == S.RUNNING and btn_id in BUTTON_RUN_RGB:
        r, g, b = BUTTON_RUN_RGB[btn_id]
    return {
        "id":    btn_id,
        "label": BTN[btn_id]["label"],
        "state": state.value,
        "r": r, "g": g, "b": b,
        "pulse": state in PULSE_STATES,
    }


@app.get("/api/status")
def api_status():
    return JSONResponse([_button_response(i) for i in range(16)])


@app.get("/api/log")
def api_log(n: int = 50):
    return JSONResponse(list(rt.log)[-n:])


@app.post("/api/press/{btn_id}")
def api_press(btn_id: int):
    if btn_id not in BTN:
        return JSONResponse({"ok": False, "error": "invalid button"}, status_code=400)

    kind  = BTN[btn_id]["kind"]
    state = rt.get_state(btn_id)

    # ── toggles ───────────────────────────────────────────────────────────────
    if kind == "toggle":
        if btn_id == 3:   # Master collector
            _toggle_collector()
        elif btn_id in (0, 1, 2):   # Per-type filter
            _toggle_type_flag(btn_id)
        elif btn_id == 4:   # Dashboard
            _toggle_dashboard()

    # ── oneshots ──────────────────────────────────────────────────────────────
    elif kind == "oneshot":
        if btn_id == 6:   # WiFi scan now
            _oneshot(btn_id, lambda: rt.send_xiao_cmd(b'w'))
        elif btn_id == 7:  # BLE scan now
            _oneshot(btn_id, lambda: rt.send_xiao_cmd(b'b'))
        elif btn_id == 12:  # DB stats
            _oneshot(btn_id, lambda: _db_stats(rt.db_path, rt.append_log))
        elif btn_id == 13:  # Deploy XIAO
            _run_pipeline(btn_id, lambda: _pipeline_deploy_xiao(rt.append_log))
        elif btn_id == 14:  # Clear errors
            _clear_errors()
        elif btn_id == 15:  # Stop all
            _stop_all()

    # ── pipelines ─────────────────────────────────────────────────────────────
    elif kind == "pipeline":
        if   btn_id == 5:  _run_pipeline(btn_id, lambda: _pipeline_gen_viz(rt.db_path, rt.append_log))
        elif btn_id == 8:  _run_pipeline(btn_id, lambda: _pipeline_normalize(rt.db_path, rt.append_log))
        elif btn_id == 9:  _run_pipeline(btn_id, lambda: _pipeline_aggregate(rt.db_path, rt.append_log))
        elif btn_id == 10: _run_pipeline(btn_id, lambda: _pipeline_export_csv(rt.db_path, rt.append_log))
        elif btn_id == 11: _run_pipeline(btn_id, lambda: _pipeline_vacuum(rt.db_path, rt.append_log))

    return JSONResponse({"ok": True, "state": rt.get_state(btn_id).value})


# ── Action helpers ────────────────────────────────────────────────────────────

def _toggle_collector():
    state = rt.get_state(3)
    if state in (S.OFF, S.FAILED):
        rt.set_state(3, S.PENDING)
        rt.append_log("Starting collector…")

        def _start():
            try:
                rt.start_collector()
                time.sleep(1)
                rt.set_state(3, S.RUNNING)
                # Sync sub-button states
                for i, key in [(0,"wifi"),(1,"ble"),(2,"sys")]:
                    rt.set_state(i, S.RUNNING if rt._col_flags[key] else S.OFF)
                rt.send_xiao_cmd(b'r')  # resume XIAO if it was paused
                rt.append_log("Collector running.")
            except Exception as e:
                rt.set_state(3, S.FAILED)
                rt.append_log(f"Collector start failed: {e}")

        threading.Thread(target=_start, daemon=True).start()
    else:
        rt.set_state(3, S.PENDING)
        rt.append_log("Stopping collector…")

        def _stop():
            rt.stop_collector()
            rt.set_state(3, S.OFF)
            for i in (0, 1, 2):
                rt.set_state(i, S.OFF)
            rt.append_log("Collector stopped.")

        threading.Thread(target=_stop, daemon=True).start()


def _toggle_type_flag(btn_id: int):
    key = {0: "wifi", 1: "ble", 2: "sys"}[btn_id]
    # Only functional when master collector is running
    if rt.get_state(3) != S.RUNNING:
        rt.append_log(f"Start 'Collect All' first (key 3).")
        return
    current = rt._col_flags[key]
    rt._col_flags[key] = not current
    rt.set_state(btn_id, S.OFF if current else S.RUNNING)
    rt.append_log(f"{BTN[btn_id]['label']}: {'enabled' if not current else 'disabled'}")


def _toggle_dashboard():
    if rt.get_state(4) in (S.OFF, S.FAILED):
        rt.set_state(4, S.PENDING)
        def _start():
            try:
                rt.start_dashboard()
                time.sleep(2)
                if rt.dashboard_running():
                    rt.set_state(4, S.RUNNING)
                    rt.append_log("Dashboard: http://0.0.0.0:8000")
                else:
                    rt.set_state(4, S.FAILED)
            except Exception as e:
                rt.set_state(4, S.FAILED)
                rt.append_log(f"Dashboard failed: {e}")
        threading.Thread(target=_start, daemon=True).start()
    else:
        rt.stop_dashboard()
        rt.set_state(4, S.OFF)


def _oneshot(btn_id: int, fn):
    if rt.get_state(btn_id) == S.RUNNING:
        return
    def _run():
        rt.set_state(btn_id, S.RUNNING)
        try:
            fn()
            rt.set_state(btn_id, S.SUCCESS)
            time.sleep(1.5)
            rt.set_state(btn_id, S.OFF)
        except Exception as e:
            rt.set_state(btn_id, S.FAILED)
            rt.append_log(f"Button {btn_id} error: {e}")
    threading.Thread(target=_run, daemon=True).start()


def _run_pipeline(btn_id: int, fn):
    if rt.get_state(btn_id) in (S.RUNNING, S.PENDING):
        rt.append_log(f"Pipeline {btn_id} already running.")
        return
    def _run():
        rt.set_state(btn_id, S.PENDING)
        try:
            fn()
            rt.set_state(btn_id, S.SUCCESS)
            rt.append_log(f"Pipeline {BTN[btn_id]['label']}: complete.")
            time.sleep(2)
            rt.set_state(btn_id, S.OFF)
        except Exception as e:
            rt.set_state(btn_id, S.FAILED)
            rt.append_log(f"Pipeline {BTN[btn_id]['label']} failed: {e}")
    rt._executor.submit(_run)


def _clear_errors():
    cleared = 0
    for i in range(16):
        if rt.get_state(i) == S.FAILED:
            rt.set_state(i, S.OFF)
            cleared += 1
    rt.append_log(f"Cleared {cleared} error state(s).")


def _stop_all():
    rt.append_log("Stop All triggered.")
    # Flash button 15 red
    rt.set_state(15, S.RUNNING)

    def _do_stop():
        try:
            rt.stop_collector()
            rt.stop_dashboard()
        except Exception:
            pass
        for i in range(16):
            rt.set_state(i, S.OFF)
        rt.append_log("All services stopped.")

    threading.Thread(target=_do_stop, daemon=True).start()
