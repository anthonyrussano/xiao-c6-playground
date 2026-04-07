"""CLI entry point — `uv run xiao <command>`"""
import sys
import subprocess
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from .db import DB_PATH, get_connection, init_db

console = Console()


@click.group()
def cli():
    """XIAO ESP32-C6 data collection and visualization toolkit."""


# ── collect ───────────────────────────────────────────────────────────────────

@cli.command()
@click.option("--port", default="/dev/ttyACM0", show_default=True)
@click.option("--baud", default=115200, show_default=True)
@click.option("--db",   default=None, help="Override SQLite path")
@click.option("--note", default=None, help="Label for this session")
def collect(port, baud, db, note):
    """Stream data from the board into SQLite."""
    from .collector import collect as _collect
    _collect(port=port, baud=baud, db_path=db, note=note)


# ── viz ───────────────────────────────────────────────────────────────────────

@cli.command()
@click.option("--db",      default=None)
@click.option("--session", default=None, type=int, help="Filter to one session ID")
@click.option("--open",    "open_browser", is_flag=True, help="Open charts in browser")
def viz(db, session, open_browser):
    """Generate Plotly HTML visualizations from collected data."""
    from .visualize import run_all
    files = run_all(db_path=db, session_id=session)
    if open_browser and files:
        import webbrowser
        for f in files:
            webbrowser.open(f.as_uri())


# ── serve ─────────────────────────────────────────────────────────────────────

@cli.command()
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", default=8000, show_default=True)
def serve(host, port):
    """Start the live web dashboard (auto-refreshes every 10s)."""
    import uvicorn
    console.print(f"[bold green]Dashboard →[/] http://{host}:{port}")
    uvicorn.run("xiao_c6_playground.dashboard:app", host=host, port=port, reload=False)


# ── deploy ────────────────────────────────────────────────────────────────────

@cli.command()
@click.argument("script", default="board/code.py")
@click.option("--port", "serial_port", default="/dev/ttyACM0", show_default=True)
def deploy(script, serial_port):
    """Deploy a CircuitPython script to the board as /code.py."""
    src = Path(script)
    if not src.exists():
        console.print(f"[red]Not found: {script}[/]")
        sys.exit(1)

    console.print(f"Deploying [cyan]{script}[/] → [yellow]{serial_port}:/code.py[/] …")
    r = subprocess.run(
        ["mpremote", "connect", serial_port, "cp", str(src), ":code.py"],
        capture_output=True, text=True,
    )
    if r.returncode == 0:
        console.print("[bold green]✓ Deployed.[/] Board will restart automatically.")
        # Trigger soft reload
        subprocess.run(
            ["mpremote", "connect", serial_port, "exec",
             "import supervisor; supervisor.reload()"],
            capture_output=True,
        )
    else:
        console.print(f"[red]Failed:[/]\n{r.stderr}")


# ── stats ─────────────────────────────────────────────────────────────────────

@cli.command()
@click.option("--db", default=None)
def stats(db):
    """Quick stats summary from the database."""
    db_path = Path(db) if db else DB_PATH
    if not db_path.exists():
        console.print(f"[yellow]No database at {db_path}. Run 'collect' first.[/]")
        return

    conn = get_connection(db_path)

    def q(sql, *params):
        return conn.execute(sql, params).fetchone()[0]

    summary = Table(title="Collection Summary", header_style="bold cyan")
    summary.add_column("Metric", style="bold")
    summary.add_column("Value", justify="right")
    summary.add_row("WiFi observations",   str(q("SELECT COUNT(*) FROM wifi_observations")))
    summary.add_row("Unique SSIDs",        str(q("SELECT COUNT(DISTINCT ssid) FROM wifi_observations")))
    summary.add_row("BLE observations",    str(q("SELECT COUNT(*) FROM ble_observations")))
    summary.add_row("Unique BLE devices",  str(q("SELECT COUNT(DISTINCT address) FROM ble_observations")))
    summary.add_row("Crowd snapshots",     str(q("SELECT COUNT(*) FROM crowd_snapshots")))
    summary.add_row("System stat records", str(q("SELECT COUNT(*) FROM system_stats")))
    summary.add_row("Sessions",            str(q("SELECT COUNT(*) FROM sessions")))
    console.print(summary)

    top = conn.execute("""
        SELECT ssid, COUNT(*) obs, ROUND(AVG(rssi),1) avg, MIN(rssi) mn, MAX(rssi) mx
        FROM wifi_observations WHERE ssid IS NOT NULL
        GROUP BY ssid ORDER BY obs DESC LIMIT 10
    """).fetchall()
    if top:
        t = Table(title="Top WiFi Networks", header_style="bold cyan")
        for col in ("SSID", "Obs", "Avg RSSI", "Min", "Max"):
            t.add_column(col, justify="right" if col != "SSID" else "left")
        for r in top:
            t.add_row(r[0], str(r[1]), str(r[2]), str(r[3]), str(r[4]))
        console.print(t)

    peak = conn.execute("""
        SELECT wall_time, count FROM crowd_snapshots ORDER BY count DESC LIMIT 1
    """).fetchone()
    if peak:
        console.print(f"\n[bold]Peak crowd:[/] {peak[1]} devices at {peak[0]}")

    conn.close()


# ── control ───────────────────────────────────────────────────────────────────

@cli.command()
@click.option("--xiao-port", default="/dev/ttyACM1", show_default=True,
              help="Serial port for the XIAO ESP32-C6")
@click.option("--host", default="0.0.0.0", show_default=True)
@click.option("--port", default=8888, show_default=True)
@click.option("--db",   default=None)
def control(xiao_port, host, port, db):
    """Start the keypad control server — Pico polls this over WiFi.

    \b
    Button layout (4×4):
      [0]WiFi  [1]BLE   [2]Sys   [3]●Collect
      [4]Dash  [5]Viz   [6]WiFi↑ [7]BLE↑
      [8]Norm  [9]Aggr [10]CSV  [11]Vacuum
     [12]Stats [13]Depl [14]✗Err [15]■Stop
    """
    import uvicorn
    from .control_server import rt, app
    rt.xiao_port = xiao_port
    if db:
        rt.db_path = Path(db)
    console.print(f"\n[bold green]Control server[/] → http://{host}:{port}")
    console.print(f"[dim]XIAO port : {xiao_port}")
    console.print(f"DB path   : {rt.db_path}[/]")
    console.print(f"\n[yellow]Set in pico/config.py:[/]  CONTROL_SERVER = \"http://<your-ip>:{port}\"")
    console.print("[dim]Ctrl+C to stop.[/]\n")
    uvicorn.run(app, host=host, port=port, log_level="warning")


# ── deploy-pico ───────────────────────────────────────────────────────────────

@cli.command("deploy-pico")
@click.option("--port", "serial_port", default="/dev/ttyACM0", show_default=True,
              help="Serial port for the Pico W")
def deploy_pico(serial_port):
    """Deploy pico/main.py + pico/config.py to the Pico W."""
    files = [Path("pico/config.py"), Path("pico/main.py")]
    for src in files:
        if not src.exists():
            console.print(f"[red]Not found: {src}[/]")
            return
        dest = f":{src.name}"
        console.print(f"  Copying [cyan]{src}[/] → [yellow]{dest}[/]")
        r = subprocess.run(
            ["mpremote", "connect", serial_port, "cp", str(src), dest],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            console.print(f"  [red]Failed:[/] {r.stderr.strip()}")
            return
    console.print("[bold green]✓ Deployed.[/] Resetting Pico…")
    subprocess.run(["mpremote", "connect", serial_port, "reset"], capture_output=True)
