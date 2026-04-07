"""
Live web dashboard — FastAPI + Chart.js, auto-refreshes every 10s.
Run with: uv run xiao serve
"""
from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .db import DB_PATH, get_connection

app = FastAPI(title="XIAO C6 Dashboard", docs_url=None, redoc_url=None)


def _cutoff(minutes: int):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


# ── API endpoints ─────────────────────────────────────────────────────────────

@app.get("/api/summary")
def api_summary():
    conn = get_connection()
    def q(sql): return conn.execute(sql).fetchone()[0]
    data = {
        "wifi_observations":  q("SELECT COUNT(*) FROM wifi_observations"),
        "unique_networks":    q("SELECT COUNT(DISTINCT ssid) FROM wifi_observations"),
        "ble_observations":   q("SELECT COUNT(*) FROM ble_observations"),
        "unique_ble_devices": q("SELECT COUNT(DISTINCT address) FROM ble_observations"),
        "crowd_snapshots":    q("SELECT COUNT(*) FROM crowd_snapshots"),
        "system_records":     q("SELECT COUNT(*) FROM system_stats"),
    }
    # Latest crowd count
    row = conn.execute(
        "SELECT count FROM crowd_snapshots ORDER BY wall_time DESC LIMIT 1"
    ).fetchone()
    data["latest_crowd"] = row[0] if row else None
    conn.close()
    return JSONResponse(data)


@app.get("/api/wifi")
def api_wifi(minutes: int = 60):
    conn = get_connection()
    rows = conn.execute("""
        SELECT wall_time, ssid, rssi, channel, auth
        FROM wifi_observations WHERE wall_time >= ?
        ORDER BY wall_time DESC LIMIT 3000
    """, (_cutoff(minutes),)).fetchall()
    conn.close()
    return JSONResponse([dict(r) for r in rows])


@app.get("/api/ble")
def api_ble(minutes: int = 60):
    conn = get_connection()
    rows = conn.execute("""
        SELECT wall_time, address, name, rssi, connectable
        FROM ble_observations WHERE wall_time >= ?
        ORDER BY wall_time DESC LIMIT 3000
    """, (_cutoff(minutes),)).fetchall()
    conn.close()
    return JSONResponse([dict(r) for r in rows])


@app.get("/api/crowd")
def api_crowd(minutes: int = 120):
    conn = get_connection()
    rows = conn.execute("""
        SELECT wall_time, count, connectable, passive
        FROM crowd_snapshots WHERE wall_time >= ?
        ORDER BY wall_time
    """, (_cutoff(minutes),)).fetchall()
    conn.close()
    return JSONResponse([dict(r) for r in rows])


@app.get("/api/system")
def api_system(minutes: int = 60):
    conn = get_connection()
    rows = conn.execute("""
        SELECT wall_time, cpu_temp_c, free_mem_b, uptime_s
        FROM system_stats WHERE wall_time >= ?
        ORDER BY wall_time
    """, (_cutoff(minutes),)).fetchall()
    conn.close()
    return JSONResponse([dict(r) for r in rows])


@app.get("/api/top_networks")
def api_top_networks(limit: int = 10):
    conn = get_connection()
    rows = conn.execute("""
        SELECT ssid,
               COUNT(*)       AS observations,
               AVG(rssi)      AS avg_rssi,
               MAX(rssi)      AS max_rssi,
               MIN(rssi)      AS min_rssi,
               MAX(wall_time) AS last_seen
        FROM wifi_observations
        WHERE ssid IS NOT NULL
        GROUP BY ssid
        ORDER BY observations DESC
        LIMIT ?
    """, (limit,)).fetchall()
    conn.close()
    return JSONResponse([dict(r) for r in rows])


@app.get("/api/top_ble")
def api_top_ble(limit: int = 15):
    conn = get_connection()
    rows = conn.execute("""
        SELECT address, name,
               COUNT(*)       AS appearances,
               AVG(rssi)      AS avg_rssi,
               MAX(rssi)      AS max_rssi,
               MAX(wall_time) AS last_seen,
               connectable
        FROM ble_observations
        GROUP BY address
        ORDER BY appearances DESC
        LIMIT ?
    """, (limit,)).fetchall()
    conn.close()
    return JSONResponse([dict(r) for r in rows])


# ── Dashboard HTML ────────────────────────────────────────────────────────────

HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>XIAO C6 Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4/dist/chart.umd.min.js"></script>
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  body{background:#0d1117;color:#e6edf3;font-family:'Segoe UI',system-ui,sans-serif;padding:24px}
  h1{color:#58a6ff;font-size:22px;margin-bottom:4px}
  .sub{color:#8b949e;font-size:13px;margin-bottom:24px}
  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin-bottom:24px}
  .card{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:16px}
  .card h3{color:#8b949e;font-size:11px;text-transform:uppercase;letter-spacing:1px;margin-bottom:8px}
  .card .val{font-size:28px;font-weight:700;color:#58a6ff}
  .card .val.crowd{color:#3fb950}
  .chart-card{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:20px;margin-bottom:16px}
  .chart-card h2{font-size:15px;margin-bottom:16px;color:#e6edf3}
  canvas{max-height:280px}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th{color:#8b949e;text-align:left;padding:6px 8px;border-bottom:1px solid #30363d;font-weight:600}
  td{padding:5px 8px;border-bottom:1px solid #21262d}
  .ts{color:#8b949e;font-size:12px;margin-bottom:20px}
  .grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:16px}
  @media(max-width:700px){.grid2{grid-template-columns:1fr}}
</style>
</head>
<body>
<h1>XIAO ESP32-C6 Dashboard</h1>
<p class="sub">Real-time RF environment · crowd density · system health</p>
<p class="ts" id="ts">Connecting…</p>

<div class="grid">
  <div class="card"><h3>Crowd Now</h3><div class="val crowd" id="s-crowd">—</div></div>
  <div class="card"><h3>WiFi Networks</h3><div class="val" id="s-nets">—</div></div>
  <div class="card"><h3>WiFi Obs</h3><div class="val" id="s-wifi">—</div></div>
  <div class="card"><h3>BLE Devices</h3><div class="val" id="s-bdev">—</div></div>
  <div class="card"><h3>BLE Obs</h3><div class="val" id="s-ble">—</div></div>
</div>

<div class="chart-card">
  <h2>Crowd Density — Unique BLE Devices Over Time</h2>
  <canvas id="crowdChart"></canvas>
</div>

<div class="grid2">
  <div class="chart-card">
    <h2>WiFi RSSI — Top Networks</h2>
    <canvas id="wifiChart"></canvas>
  </div>
  <div class="chart-card">
    <h2>CPU Temperature (°C)</h2>
    <canvas id="tempChart"></canvas>
  </div>
</div>

<div class="grid2">
  <div class="chart-card">
    <h2>Top WiFi Networks</h2>
    <table><thead><tr><th>SSID</th><th>Obs</th><th>Avg RSSI</th><th>Ch</th></tr></thead>
    <tbody id="wifi-table"></tbody></table>
  </div>
  <div class="chart-card">
    <h2>Top BLE Devices</h2>
    <table><thead><tr><th>Device</th><th>Seen</th><th>Avg RSSI</th><th>Conn</th></tr></thead>
    <tbody id="ble-table"></tbody></table>
  </div>
</div>

<script>
const C=['#58a6ff','#3fb950','#f78166','#d2a8ff','#ffa657','#79c0ff','#56d364','#ff7b72','#bc8cff'];
const OPTS={responsive:true,animation:false,
  plugins:{legend:{labels:{color:'#e6edf3',boxWidth:12}}},
  scales:{x:{ticks:{color:'#8b949e',maxTicksLimit:8},grid:{color:'#21262d'}},
          y:{ticks:{color:'#8b949e'},grid:{color:'#21262d'}}}};

function mkChart(id,type,labels,datasets,extra={}){
  return new Chart(document.getElementById(id).getContext('2d'),
    {type,data:{labels,datasets},options:{...OPTS,...extra}});
}

let crowdChart,wifiChart,tempChart;

function floor(ts,mins){
  const d=new Date(ts);d.setSeconds(0,0);
  d.setMinutes(Math.floor(d.getMinutes()/mins)*mins);
  return d.toISOString();
}
function groupBy(arr,fn){return arr.reduce((a,v)=>{const k=fn(v);(a[k]=a[k]||[]).push(v);return a;},{})}

async function refresh(){
  try{
    const [sum,crowd,wifi,sys,topNets,topBle]=await Promise.all([
      fetch('/api/summary').then(r=>r.json()),
      fetch('/api/crowd?minutes=180').then(r=>r.json()),
      fetch('/api/wifi?minutes=90').then(r=>r.json()),
      fetch('/api/system?minutes=60').then(r=>r.json()),
      fetch('/api/top_networks?limit=10').then(r=>r.json()),
      fetch('/api/top_ble?limit=10').then(r=>r.json()),
    ]);

    document.getElementById('s-crowd').textContent=sum.latest_crowd??'—';
    document.getElementById('s-nets').textContent=sum.unique_networks;
    document.getElementById('s-wifi').textContent=sum.wifi_observations;
    document.getElementById('s-bdev').textContent=sum.unique_ble_devices;
    document.getElementById('s-ble').textContent=sum.ble_observations;
    document.getElementById('ts').textContent='Last update: '+new Date().toLocaleTimeString();

    // Crowd chart
    const cLabels=crowd.map(r=>r.wall_time);
    const cCounts=crowd.map(r=>r.count);
    const cConn  =crowd.map(r=>r.connectable);
    if(!crowdChart){
      crowdChart=mkChart('crowdChart','line',cLabels,[
        {label:'Total BLE devices',data:cCounts,borderColor:'#3fb950',
         backgroundColor:'rgba(63,185,80,.15)',fill:true,tension:.3,pointRadius:2},
        {label:'Connectable',data:cConn,borderColor:'#58a6ff',
         borderDash:[4,4],fill:false,tension:.3,pointRadius:0},
      ]);
    }else{
      crowdChart.data.labels=cLabels;
      crowdChart.data.datasets[0].data=cCounts;
      crowdChart.data.datasets[1].data=cConn;
      crowdChart.update();
    }

    // WiFi chart — top 7 SSIDs, mean RSSI per 5-min bin
    const bySSID=groupBy(wifi,r=>r.ssid||'<hidden>');
    const topSSIDs=Object.entries(bySSID).sort((a,b)=>b[1].length-a[1].length).slice(0,7).map(e=>e[0]);
    const bins=[...new Set(wifi.map(r=>floor(r.wall_time,5)))].sort();
    const wDatasets=topSSIDs.map((s,i)=>{
      const byBin=groupBy(bySSID[s],r=>floor(r.wall_time,5));
      return{label:s,data:bins.map(b=>{const g=byBin[b];return g?g.reduce((a,r)=>a+r.rssi,0)/g.length:null;}),
             borderColor:C[i%C.length],backgroundColor:'transparent',spanGaps:true,tension:.3,pointRadius:2};
    });
    if(!wifiChart){wifiChart=mkChart('wifiChart','line',bins,wDatasets);}
    else{wifiChart.data.labels=bins;wifiChart.data.datasets=wDatasets;wifiChart.update();}

    // Temp chart
    const tLabels=sys.map(r=>r.wall_time);
    const tData  =sys.map(r=>r.cpu_temp_c);
    if(!tempChart){
      tempChart=mkChart('tempChart','line',tLabels,[
        {label:'CPU °C',data:tData,borderColor:'#f78166',
         backgroundColor:'rgba(247,129,102,.15)',fill:true,tension:.4,pointRadius:0}
      ]);
    }else{tempChart.data.labels=tLabels;tempChart.data.datasets[0].data=tData;tempChart.update();}

    // Top networks table
    document.getElementById('wifi-table').innerHTML=topNets.map(r=>`
      <tr><td>${r.ssid||'<hidden>'}</td><td>${r.observations}</td>
          <td>${r.avg_rssi.toFixed(1)}</td></tr>`).join('');

    // Top BLE table
    document.getElementById('ble-table').innerHTML=topBle.map(r=>`
      <tr><td title="${r.address}">${r.name||r.address.slice(0,14)+'…'}</td>
          <td>${r.appearances}</td><td>${r.avg_rssi.toFixed(1)}</td>
          <td>${r.connectable?'●':'○'}</td></tr>`).join('');

  }catch(e){console.error(e);}
}

refresh();
setInterval(refresh,10000);
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def dashboard():
    return HTML
