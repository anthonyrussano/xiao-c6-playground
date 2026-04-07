"""
Serial collector — reads JSON lines from the board, stores in SQLite.
Run with: uv run xiao collect
"""
import json
import time
import serial
from pathlib import Path

from rich.console import Console
from rich.live import Live
from rich.table import Table
from rich.panel import Panel
from rich.columns import Columns
from rich import box

from .db import DB_PATH, init_db, start_session, insert_wifi, insert_ble, insert_crowd, insert_system

console = Console()


def _status_panel(counts, port, session_id, elapsed):
    t = Table(box=box.SIMPLE, show_header=False, padding=(0, 2))
    t.add_column("k", style="bold cyan", no_wrap=True)
    t.add_column("v", style="white")
    t.add_row("Port",       port)
    t.add_row("Session",    f"#{session_id}")
    t.add_row("Elapsed",    f"{int(elapsed)}s")
    t.add_row("WiFi obs",   str(counts["wifi"]))
    t.add_row("BLE obs",    str(counts["ble"]))
    t.add_row("Crowd snap", str(counts["crowd"]))
    t.add_row("Sys stats",  str(counts["system"]))
    if counts["error"]:
        t.add_row("[red]Errors[/]", str(counts["error"]))
    return Panel(t, title="[bold green]● Collecting[/]", border_style="green")


def collect(port="/dev/ttyACM0", baud=115200, db_path=None, note=None):
    db_path = Path(db_path) if db_path else DB_PATH
    conn = init_db(db_path)
    session_id = start_session(conn, port, note)
    counts = {"wifi": 0, "ble": 0, "crowd": 0, "system": 0, "error": 0}
    t0 = time.time()

    console.print(f"\n[bold green]Collecting[/] [cyan]{port}[/] → [yellow]{db_path}[/]  session [bold]#{session_id}[/]")
    console.print("[dim]Ctrl+C to stop.[/]\n")

    try:
        ser = serial.Serial(port, baud, timeout=2)
    except Exception as e:
        console.print(f"[red]Cannot open {port}: {e}[/]")
        return

    pending = []
    FLUSH_EVERY = 25  # rows before commit

    with Live(_status_panel(counts, port, session_id, 0),
              refresh_per_second=2, console=console) as live:
        try:
            while True:
                try:
                    raw = ser.readline()
                except Exception:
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
                if   rtype == "wifi":
                    insert_wifi(conn, session_id, rec);   counts["wifi"]   += 1
                elif rtype == "ble":
                    insert_ble(conn, session_id, rec);    counts["ble"]    += 1
                elif rtype == "crowd":
                    insert_crowd(conn, session_id, rec);  counts["crowd"]  += 1
                elif rtype == "system":
                    insert_system(conn, session_id, rec); counts["system"] += 1
                elif rtype == "error":
                    counts["error"] += 1
                    console.log(f"[red]Board error[/] [{rec.get('source')}]: {rec.get('msg')}")
                # boot / unknown: ignore silently

                pending.append(rec)
                if len(pending) >= FLUSH_EVERY:
                    conn.commit()
                    pending.clear()

                live.update(_status_panel(counts, port, session_id, time.time() - t0))

        except KeyboardInterrupt:
            pass

    conn.commit()
    conn.close()
    ser.close()
    console.print(f"\n[bold green]Done.[/] Session #{session_id} — "
                  f"{counts['wifi']} wifi, {counts['ble']} ble, {counts['crowd']} crowd records.")
