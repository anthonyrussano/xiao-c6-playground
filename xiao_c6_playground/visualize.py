"""
Generate Plotly HTML visualizations from collected SQLite data.
Run with: uv run xiao viz [--open]
"""
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from pathlib import Path
from rich.console import Console

from .db import DB_PATH, get_connection

console = Console()
OUT_DIR = Path(__file__).parent.parent / "data" / "visualizations"

DARK = "plotly_dark"


# ── Data loaders ──────────────────────────────────────────────────────────────

def _load(conn, table, session_id=None):
    q = f"SELECT * FROM {table}"
    params = []
    if session_id:
        q += " WHERE session_id = ?"
        params.append(session_id)
    q += " ORDER BY wall_time"
    return pd.read_sql_query(q, conn, params=params or None, parse_dates=["wall_time"])


# ── WiFi charts ───────────────────────────────────────────────────────────────

def wifi_rssi_timeline(df):
    """Line chart: RSSI over time for the top 12 most-observed SSIDs."""
    top = df["ssid"].value_counts().head(12).index
    sub = df[df["ssid"].isin(top)].copy()
    sub["ssid"] = sub["ssid"].fillna("<hidden>")
    fig = px.line(
        sub, x="wall_time", y="rssi", color="ssid",
        title="WiFi RSSI Over Time — top networks",
        labels={"wall_time": "Time", "rssi": "RSSI (dBm)", "ssid": "Network"},
        markers=True, template=DARK,
    )
    fig.add_hline(y=-70, line_dash="dot", line_color="orange",
                  annotation_text="-70 dBm (good threshold)")
    fig.add_hline(y=-85, line_dash="dot", line_color="red",
                  annotation_text="-85 dBm (poor)")
    return fig


def wifi_rssi_heatmap(df):
    """Heatmap: SSID × 5-min time bin, colour = median RSSI."""
    df2 = df.copy()
    df2["ssid"] = df2["ssid"].fillna("<hidden>")
    df2["bin"] = df2["wall_time"].dt.floor("5min")
    pivot = (df2.groupby(["ssid", "bin"])["rssi"]
               .median().unstack(fill_value=-100))
    fig = go.Figure(go.Heatmap(
        z=pivot.values,
        x=[str(t) for t in pivot.columns],
        y=pivot.index.tolist(),
        colorscale="RdYlGn", zmin=-100, zmax=-30,
        colorbar_title="RSSI (dBm)",
    ))
    fig.update_layout(
        title="WiFi RSSI Heatmap (5-min bins)",
        xaxis_title="Time", yaxis_title="SSID",
        template=DARK, height=max(400, len(pivot) * 26 + 120),
    )
    return fig


def wifi_channel_distribution(df):
    """Bar chart of channel usage, coloured by auth mode."""
    fig = px.histogram(
        df, x="channel", color="auth",
        title="WiFi Channel Distribution",
        labels={"channel": "Channel", "count": "Observations", "auth": "Auth Mode"},
        template=DARK, nbins=14, barmode="stack",
    )
    fig.update_layout(bargap=0.15)
    return fig


def wifi_network_presence(df):
    """Gantt-style chart: when was each network visible?"""
    df2 = df.copy()
    df2["ssid"] = df2["ssid"].fillna("<hidden>")
    summary = (df2.groupby("ssid")["wall_time"]
                  .agg(start="min", end="max", obs="count")
                  .reset_index()
                  .sort_values("obs", ascending=False)
                  .head(25))
    fig = px.timeline(
        summary, x_start="start", x_end="end", y="ssid", color="obs",
        title="WiFi Network Visibility Windows",
        color_continuous_scale="Viridis",
        labels={"ssid": "Network", "obs": "Observations"},
        template=DARK,
    )
    return fig


def wifi_signal_distribution(df):
    """Violin plot of RSSI distribution per top SSID."""
    top = df["ssid"].value_counts().head(10).index
    sub = df[df["ssid"].isin(top)].copy()
    sub["ssid"] = sub["ssid"].fillna("<hidden>")
    fig = px.violin(
        sub, y="rssi", x="ssid", box=True, points="outliers",
        title="WiFi Signal Distribution per Network",
        labels={"ssid": "SSID", "rssi": "RSSI (dBm)"},
        template=DARK,
    )
    fig.update_xaxes(tickangle=30)
    return fig


# ── BLE / Crowd charts ────────────────────────────────────────────────────────

def crowd_density_timeline(crowd_df, ble_df):
    """
    Crowd density over time: unique BLE MACs per scan window.
    Combines crowd_snapshots (if present) with raw ble_observations.
    """
    if not crowd_df.empty:
        df = crowd_df.copy()
        fig = px.area(
            df, x="wall_time", y="count",
            title="Crowd Density Over Time (unique BLE devices)",
            labels={"wall_time": "Time", "count": "Unique BLE Devices"},
            template=DARK,
        )
        # Overlay connectable vs passive
        fig.add_trace(go.Scatter(
            x=df["wall_time"], y=df["connectable"],
            mode="lines", name="Connectable (phones etc.)",
            line=dict(color="#58a6ff", dash="dot"),
        ))
    else:
        # Fall back to counting unique MACs per minute from raw ble_observations
        df2 = ble_df.copy()
        df2["bin"] = df2["wall_time"].dt.floor("1min")
        counts = df2.groupby("bin")["address"].nunique().reset_index()
        counts.columns = ["time", "unique_devices"]
        fig = px.area(
            counts, x="time", y="unique_devices",
            title="Crowd Density — Unique BLE Devices per Minute",
            labels={"time": "Time", "unique_devices": "Unique BLE Devices"},
            template=DARK,
        )
    fig.add_hrect(y0=0, y1=5,   fillcolor="green",  opacity=0.07, annotation_text="quiet")
    fig.add_hrect(y0=5, y1=20,  fillcolor="yellow", opacity=0.07, annotation_text="moderate")
    fig.add_hrect(y0=20, y1=999, fillcolor="red",   opacity=0.07, annotation_text="crowded")
    return fig


def ble_device_heatmap(df):
    """Heatmap: top BLE devices (by appearance count) × 2-min bins."""
    df2 = df.copy()
    df2["label"] = df2["name"].fillna(df2["address"])
    df2["bin"] = df2["wall_time"].dt.floor("2min")
    top = df2["address"].value_counts().head(20).index
    df2 = df2[df2["address"].isin(top)]
    pivot = df2.groupby(["label", "bin"])["rssi"].max().unstack(fill_value=None)
    fig = go.Figure(go.Heatmap(
        z=pivot.values,
        x=[str(t) for t in pivot.columns],
        y=pivot.index.tolist(),
        colorscale="Plasma",
        colorbar_title="Max RSSI (dBm)",
    ))
    fig.update_layout(
        title="BLE Device Presence Heatmap (2-min bins)",
        xaxis_title="Time", yaxis_title="Device",
        template=DARK, height=max(400, len(pivot) * 26 + 120),
    )
    return fig


def ble_rssi_scatter(df):
    """Scatter: device × time, dot size/colour by RSSI — shows proximity changes."""
    df2 = df.copy()
    df2["label"] = df2["name"].fillna(df2["address"])
    top = df2["address"].value_counts().head(15).index
    sub = df2[df2["address"].isin(top)]
    fig = px.scatter(
        sub, x="wall_time", y="label", color="rssi",
        title="BLE Device RSSI Scatter (top 15 devices)",
        labels={"wall_time": "Time", "label": "Device", "rssi": "RSSI"},
        color_continuous_scale="RdYlGn", range_color=[-100, -30],
        template=DARK,
    )
    return fig


def ble_new_devices_over_time(df):
    """
    Cumulative new BLE device discovery — useful for studying how quickly
    new devices appear in a location over a session.
    """
    df2 = df.sort_values("wall_time").copy()
    seen = set()
    rows = []
    for _, row in df2.iterrows():
        if row["address"] not in seen:
            seen.add(row["address"])
            rows.append({"wall_time": row["wall_time"], "cumulative_new": len(seen)})
    if not rows:
        return None
    cdf = pd.DataFrame(rows)
    fig = px.line(
        cdf, x="wall_time", y="cumulative_new",
        title="Cumulative New BLE Devices Discovered",
        labels={"wall_time": "Time", "cumulative_new": "Total Unique Devices"},
        template=DARK,
    )
    return fig


# ── System charts ─────────────────────────────────────────────────────────────

def system_overview(df):
    """CPU temp and free memory over time."""
    fig = make_subplots(
        rows=2, cols=1, shared_xaxes=True,
        subplot_titles=("CPU Temperature (°C)", "Free Memory (KB)"),
        vertical_spacing=0.1,
    )
    fig.add_trace(go.Scatter(
        x=df["wall_time"], y=df["cpu_temp_c"], name="CPU Temp",
        line=dict(color="tomato"), fill="tozeroy", fillcolor="rgba(255,80,60,0.15)",
    ), row=1, col=1)
    fig.add_trace(go.Scatter(
        x=df["wall_time"], y=df["free_mem_b"] / 1024, name="Free Mem KB",
        line=dict(color="dodgerblue"), fill="tozeroy", fillcolor="rgba(30,144,255,0.15)",
    ), row=2, col=1)
    fig.update_layout(title="Board System Stats Over Time", template=DARK, showlegend=False)
    return fig


# ── Master runner ─────────────────────────────────────────────────────────────

def run_all(db_path=None, session_id=None):
    db_path = Path(db_path) if db_path else DB_PATH
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    if not db_path.exists():
        console.print(f"[yellow]No database at {db_path}. Run 'collect' first.[/]")
        return []

    conn = get_connection(db_path)
    wifi_df  = _load(conn, "wifi_observations",  session_id)
    ble_df   = _load(conn, "ble_observations",   session_id)
    crowd_df = _load(conn, "crowd_snapshots",    session_id)
    sys_df   = _load(conn, "system_stats",       session_id)
    conn.close()

    charts = []

    if not wifi_df.empty:
        console.print("[cyan]WiFi charts...[/]")
        charts += [
            ("wifi_rssi_timeline.html",      wifi_rssi_timeline(wifi_df)),
            ("wifi_rssi_heatmap.html",       wifi_rssi_heatmap(wifi_df)),
            ("wifi_channel_distribution.html", wifi_channel_distribution(wifi_df)),
            ("wifi_network_presence.html",   wifi_network_presence(wifi_df)),
            ("wifi_signal_distribution.html", wifi_signal_distribution(wifi_df)),
        ]

    if not ble_df.empty:
        console.print("[cyan]BLE / crowd charts...[/]")
        charts.append(("crowd_density.html", crowd_density_timeline(crowd_df, ble_df)))
        charts.append(("ble_device_heatmap.html", ble_device_heatmap(ble_df)))
        charts.append(("ble_rssi_scatter.html", ble_rssi_scatter(ble_df)))
        new_devices = ble_new_devices_over_time(ble_df)
        if new_devices:
            charts.append(("ble_new_devices.html", new_devices))

    if not sys_df.empty:
        console.print("[cyan]System charts...[/]")
        charts.append(("system_overview.html", system_overview(sys_df)))

    saved = []
    for name, fig in charts:
        out = OUT_DIR / name
        fig.write_html(str(out), include_plotlyjs="cdn")
        console.print(f"  [green]✓[/] {out.name}")
        saved.append(out)

    console.print(f"\n[bold green]{len(saved)} charts → {OUT_DIR}[/]")
    return saved
