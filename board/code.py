"""
XIAO ESP32-C6 — Data Collector (with host command support)
xiao-c6-playground

Streams newline-delimited JSON over serial.
Also accepts single-byte commands from the host:
  w  → force immediate WiFi scan
  b  → force immediate BLE scan
  s  → force immediate system stat emit
  p  → pause all scanning
  r  → resume scanning
  ?  → emit status heartbeat

Data types emitted:
  {"type": "boot",     ...}
  {"type": "status",   "paused": bool, "uptime_s": ...}
  {"type": "system",   "cpu_temp_c": ..., "free_mem_b": ..., "uptime_s": ...}
  {"type": "wifi",     "ssid": ..., "bssid": ..., "rssi": ..., "channel": ..., "auth": ...}
  {"type": "ble",      "address": ..., "rssi": ..., "connectable": ..., "name": ...}
  {"type": "crowd",    "count": ..., "connectable": ..., "passive": ...}
  {"type": "error",    "source": ..., "msg": ...}
"""
import json
import time
import gc
import sys
import wifi
import neopixel
import board
import microcontroller
import supervisor

# ── NeoPixel status indicator ─────────────────────────────────────────────────
pixel = neopixel.NeoPixel(board.NEOPIXEL, 1, brightness=0.15, auto_write=True)

STATUS = {
    "boot":   (255, 200, 0),
    "idle":   (0,   40,  0),
    "wifi":   (0,   80,  255),
    "ble":    (150, 0,   255),
    "paused": (60,  60,  0),
    "error":  (255, 20,  0),
}

# ── Timing ────────────────────────────────────────────────────────────────────
WIFI_EVERY = 30
BLE_EVERY  = 10
SYS_EVERY  = 5

# ── Runtime flags ─────────────────────────────────────────────────────────────
paused = False

# ── Helpers ───────────────────────────────────────────────────────────────────
def emit(record):
    print(json.dumps(record))

def mac_str(raw_bytes):
    return ":".join("{:02x}".format(b) for b in raw_bytes)

def _parse_ble_name(adv_bytes):
    if not adv_bytes:
        return None
    i = 0
    while i < len(adv_bytes) - 1:
        length = adv_bytes[i]
        if length == 0 or (i + length) >= len(adv_bytes):
            break
        if adv_bytes[i + 1] in (0x08, 0x09):
            try:
                return bytes(adv_bytes[i + 2 : i + 1 + length]).decode("utf-8", "replace")
            except Exception:
                pass
        i += 1 + length
    return None

# ── Data collectors ───────────────────────────────────────────────────────────
def collect_system():
    return {
        "type":       "system",
        "ts":         time.monotonic(),
        "cpu_temp_c": microcontroller.cpu.temperature,
        "free_mem_b": gc.mem_free(),
        "uptime_s":   supervisor.ticks_ms() / 1000,
    }

def collect_wifi():
    records = []
    try:
        pixel[0] = STATUS["wifi"]
        ts = time.monotonic()
        for net in wifi.radio.start_scanning_networks():
            records.append({
                "type":    "wifi",
                "ts":      ts,
                "ssid":    net.ssid,
                "bssid":   mac_str(net.bssid),
                "rssi":    net.rssi,
                "channel": net.channel,
                "auth":    str(net.authmode),
            })
        wifi.radio.stop_scanning_networks()
    except Exception as e:
        emit({"type": "error", "source": "wifi", "msg": str(e), "ts": time.monotonic()})
    return records

def collect_ble():
    records = []
    try:
        import _bleio
        pixel[0] = STATUS["ble"]
        adapter = _bleio.adapter
        if not adapter.enabled:
            adapter.enabled = True
        ts = time.monotonic()
        seen = {}
        for entry in adapter.start_scan(timeout=4, minimum_rssi=-100):
            addr = mac_str(entry.address.address_bytes)
            if addr not in seen or seen[addr]["rssi"] < entry.rssi:
                seen[addr] = {
                    "type":        "ble",
                    "ts":          ts,
                    "address":     addr,
                    "addr_type":   str(entry.address.type),
                    "rssi":        entry.rssi,
                    "connectable": entry.connectable,
                    "name":        _parse_ble_name(entry.advertisement_bytes),
                }
        adapter.stop_scan()
        records = list(seen.values())
        # Emit crowd aggregate
        total = len(seen)
        conn_count = sum(1 for d in seen.values() if d["connectable"])
        emit({
            "type":        "crowd",
            "ts":          ts,
            "count":       total,
            "connectable": conn_count,
            "passive":     total - conn_count,
        })
    except Exception as e:
        emit({"type": "error", "source": "ble", "msg": str(e), "ts": time.monotonic()})
    return records

def emit_status():
    emit({
        "type":     "status",
        "ts":       time.monotonic(),
        "paused":   paused,
        "uptime_s": supervisor.ticks_ms() / 1000,
    })

# ── Boot ──────────────────────────────────────────────────────────────────────
pixel[0] = STATUS["boot"]
emit({"type": "boot", "ts": time.monotonic(), "board": "seeed_xiao_esp32c6"})
time.sleep(1)

t_wifi = -WIFI_EVERY
t_ble  = -BLE_EVERY
t_sys  = -SYS_EVERY

# ── Main loop ─────────────────────────────────────────────────────────────────
while True:
    # ── Process incoming commands from host ───────────────────────────────────
    if supervisor.runtime.serial_bytes_available:
        try:
            cmd = sys.stdin.read(1)
            if   cmd == 'w': t_wifi = -WIFI_EVERY          # force WiFi scan
            elif cmd == 'b': t_ble  = -BLE_EVERY           # force BLE scan
            elif cmd == 's': emit(collect_system())         # emit system stats
            elif cmd == 'p': paused = True;  emit_status()  # pause
            elif cmd == 'r': paused = False; emit_status()  # resume
            elif cmd == '?': emit_status()                  # heartbeat
        except Exception:
            pass

    if paused:
        pixel[0] = STATUS["paused"]
        time.sleep(1)
        continue

    now = time.monotonic()

    if now - t_sys >= SYS_EVERY:
        emit(collect_system())
        t_sys = now

    if now - t_ble >= BLE_EVERY:
        for rec in collect_ble():
            emit(rec)
        t_ble = now

    if now - t_wifi >= WIFI_EVERY:
        for rec in collect_wifi():
            emit(rec)
        t_wifi = now

    pixel[0] = STATUS["idle"]
    gc.collect()
    time.sleep(1)
