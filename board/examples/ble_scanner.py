"""
BLE Scanner + Crowd Density Estimator
──────────────────────────────────────
Each unique BLE MAC in range ≈ one nearby device (phone, wearable, etc).
Tracking the count over time gives a real-time crowd density proxy.

Deploy with: uv run xiao deploy board/examples/ble_scanner.py

Output (JSON lines, for host collector):
  {"type": "ble", "ts": ..., "address": "aa:bb:...", "rssi": -65, ...}
  {"type": "crowd", "ts": ..., "count": 12, "connectable": 8}
"""
import _bleio
import time
import json
import neopixel
import board

pixel = neopixel.NeoPixel(board.NEOPIXEL, 1, brightness=0.15, auto_write=True)
adapter = _bleio.adapter
if not adapter.enabled:
    adapter.enabled = True

SCAN_DURATION = 5  # seconds per scan window

def parse_name(adv):
    if not adv:
        return None
    i = 0
    while i < len(adv) - 1:
        length = adv[i]
        if length == 0 or (i + length) >= len(adv):
            break
        if adv[i + 1] in (0x08, 0x09):
            try:
                return bytes(adv[i + 2 : i + 1 + length]).decode("utf-8", "replace")
            except Exception:
                pass
        i += 1 + length
    return None

def mac(addr):
    return ":".join("{:02x}".format(b) for b in addr.address_bytes)

def rssi_bar(rssi):
    bars = max(0, min(4, (rssi + 100) // 8))
    return "█" * bars + "░" * (4 - bars)

scan_num = 0

while True:
    scan_num += 1
    pixel[0] = (150, 0, 255)
    seen = {}

    for entry in adapter.start_scan(timeout=SCAN_DURATION, minimum_rssi=-100):
        addr = mac(entry.address)
        if addr not in seen or seen[addr]["rssi"] < entry.rssi:
            seen[addr] = {
                "address":     addr,
                "addr_type":   str(entry.address.type),
                "rssi":        entry.rssi,
                "connectable": entry.connectable,
                "name":        parse_name(entry.advertisement_bytes),
            }
    adapter.stop_scan()

    ts = time.monotonic()
    total      = len(seen)
    connectable = sum(1 for d in seen.values() if d["connectable"])

    # Pretty table
    print(f"\n{'─'*60}")
    print(f"  BLE Scan #{scan_num}  |  {total} devices  |  {ts:.1f}s uptime")
    print(f"{'─'*60}")
    if seen:
        print(f"  {'Address':<20}  {'Sig':>4}  {'C':>1}  Name")
        print(f"  {'─'*20}  {'─'*4}  {'─'*1}  {'─'*20}")
        for d in sorted(seen.values(), key=lambda x: x["rssi"], reverse=True):
            conn_mark = "●" if d["connectable"] else "○"
            name = d["name"] or ""
            print(f"  {d['address']:<20}  {rssi_bar(d['rssi'])}  {conn_mark}  {name[:20]}")
    else:
        print("  No devices found.")

    # Crowd density summary
    print(f"\n  >> Crowd estimate: {total} unique devices ({connectable} connectable)")

    # JSON output for host
    for d in seen.values():
        print(json.dumps({"type": "ble", "ts": ts, **d}))

    # Crowd aggregate record
    print(json.dumps({
        "type":        "crowd",
        "ts":          ts,
        "count":       total,
        "connectable": connectable,
        "passive":     total - connectable,
    }))

    pixel[0] = (0, 20, 0)
    time.sleep(2)
