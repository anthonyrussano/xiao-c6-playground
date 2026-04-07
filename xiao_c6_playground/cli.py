"""CLI entry point — `uv run xiao <command>`"""
import sys
import subprocess
import tempfile
import os
from pathlib import Path

import click
from dotenv import dotenv_values
from rich.console import Console
from rich.table import Table

from .db import DB_PATH, get_connection, init_db

console = Console()

ENV_FILE = Path(__file__).parent.parent / ".env"


def load_env() -> dict:
    """Load .env from project root, fall back to environment variables."""
    values = {}
    if ENV_FILE.exists():
        values = dotenv_values(ENV_FILE)
    # Environment variables take precedence over .env file
    for key in ("WIFI_SSID", "WIFI_PASSWORD", "CONTROL_SERVER",
                "XIAO_PORT", "PICO_PORT", "KEYPAD_BRIGHTNESS", "POLL_INTERVAL"):
        if key in os.environ:
            values[key] = os.environ[key]
    return values


# ── collect ───────────────────────────────────────────────────────────────────

@click.group()
def cli():
    """XIAO ESP32-C6 data collection and visualization toolkit."""


@cli.command()
@click.option("--port", default=None, show_default=True,
              help="Serial port (default: XIAO_PORT from .env or /dev/ttyACM1)")
@click.option("--baud", default=115200, show_default=True)
@click.option("--db",   default=None, help="Override SQLite path")
@click.option("--note", default=None, help="Label for this session")
def collect(port, baud, db, note):
    """Stream data from the board into SQLite."""
    env = load_env()
    port = port or env.get("XIAO_PORT", "/dev/ttyACM1")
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
@click.option("--port", "serial_port", default=None,
              help="Serial port (default: XIAO_PORT from .env or /dev/ttyACM1)")
def deploy(script, serial_port):
    """Deploy a CircuitPython script to the XIAO as /code.py."""
    env = load_env()
    serial_port = serial_port or env.get("XIAO_PORT", "/dev/ttyACM1")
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

    peak = conn.execute(
        "SELECT wall_time, count FROM crowd_snapshots ORDER BY count DESC LIMIT 1"
    ).fetchone()
    if peak:
        console.print(f"\n[bold]Peak crowd:[/] {peak[1]} devices at {peak[0]}")

    conn.close()


# ── control ───────────────────────────────────────────────────────────────────

@cli.command()
@click.option("--xiao-port", default=None,
              help="Serial port for the XIAO (default: XIAO_PORT from .env)")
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
    env = load_env()
    rt.xiao_port = xiao_port or env.get("XIAO_PORT", "/dev/ttyACM1")
    if db:
        rt.db_path = Path(db)
    console.print(f"\n[bold green]Control server[/] → http://{host}:{port}")
    console.print(f"[dim]XIAO port : {rt.xiao_port}")
    console.print(f"DB path   : {rt.db_path}[/]")
    console.print(f"\n[yellow]Pico config.py should have:[/]  "
                  f"CONTROL_SERVER = \"{env.get('CONTROL_SERVER', f'http://<ip>:{port}')}\"")
    console.print("[dim]Ctrl+C to stop.[/]\n")
    uvicorn.run(app, host=host, port=port, log_level="warning")


# ── deploy-pico ───────────────────────────────────────────────────────────────

@cli.command("deploy-pico")
@click.option("--port", "serial_port", default=None,
              help="Serial port for the Pico W (default: PICO_PORT from .env)")
def deploy_pico(serial_port):
    """Generate config.py from .env and deploy to the Pico W.

    Reads credentials from .env — never stores secrets in the repo.
    """
    env = load_env()
    serial_port = serial_port or env.get("PICO_PORT", "/dev/ttyACM0")

    # Validate required keys
    missing = [k for k in ("WIFI_SSID", "WIFI_PASSWORD", "CONTROL_SERVER")
               if not env.get(k) or "your_" in env.get(k, "")]
    if missing:
        console.print(f"[red]Missing or placeholder values in .env: {', '.join(missing)}[/]")
        console.print("[dim]Copy .env.example → .env and fill in your values.[/]")
        sys.exit(1)

    # Generate config.py content from .env values
    config_content = f"""# Auto-generated by 'uv run xiao deploy-pico' — do not edit manually.
# Edit .env and re-run deploy-pico to update.
SSID           = {env['WIFI_SSID']!r}
PASSWORD       = {env['WIFI_PASSWORD']!r}
CONTROL_SERVER = {env['CONTROL_SERVER']!r}
BRIGHTNESS     = {float(env.get('KEYPAD_BRIGHTNESS', 0.4))}
POLL_INTERVAL  = {float(env.get('POLL_INTERVAL', 0.5))}
"""

    # Write generated config to a temp file, deploy it, then clean up
    with tempfile.NamedTemporaryFile(mode="w", suffix="_pico_config.py",
                                     delete=False) as tmp:
        tmp.write(config_content)
        tmp_path = tmp.name

    try:
        console.print(f"Deploying generated [cyan]config.py[/] (from .env) → "
                      f"[yellow]{serial_port}:/config.py[/]")
        r = subprocess.run(
            ["mpremote", "connect", serial_port, "cp", tmp_path, ":config.py"],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            console.print(f"[red]config.py deploy failed:[/] {r.stderr.strip()}")
            return

        console.print(f"Deploying [cyan]pico/main.py[/] → [yellow]{serial_port}:/main.py[/]")
        r = subprocess.run(
            ["mpremote", "connect", serial_port, "cp", "pico/main.py", ":main.py"],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            console.print(f"[red]main.py deploy failed:[/] {r.stderr.strip()}")
            return

        console.print("[bold green]✓ Deployed.[/] Resetting Pico…")
        subprocess.run(["mpremote", "connect", serial_port, "reset"], capture_output=True)
    finally:
        os.unlink(tmp_path)
