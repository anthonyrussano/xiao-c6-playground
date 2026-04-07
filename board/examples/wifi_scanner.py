"""
WiFi Scanner — pretty table + JSON output for host collection.
Deploy with: uv run xiao deploy board/examples/wifi_scanner.py
"""
import wifi
import time
import json
import neopixel
import board

pixel = neopixel.NeoPixel(board.NEOPIXEL, 1, brightness=0.1, auto_write=True)

def rssi_bar(rssi):
    if rssi >= -50: return "████ excellent"
    if rssi >= -65: return "███░ good     "
    if rssi >= -75: return "██░░ fair     "
    if rssi >= -85: return "█░░░ weak     "
    return               "░░░░ poor     "

def auth_short(auth_str):
    s = str(auth_str).upper()
    for tag in ("WPA3", "WPA2", "WPA", "OPEN", "NONE"):
        if tag in s:
            return tag
    return "????"

def mac(b):
    return ":".join("{:02x}".format(x) for x in b)

scan_num = 0

while True:
    scan_num += 1
    pixel[0] = (0, 80, 255)

    print(f"\n{'─'*72}")
    print(f"  WiFi Scan #{scan_num}  —  {time.monotonic():.1f}s uptime")
    print(f"{'─'*72}")

    try:
        nets = []
        for net in wifi.radio.start_scanning_networks():
            nets.append({
                "ssid":    net.ssid,
                "bssid":   mac(net.bssid),
                "rssi":    net.rssi,
                "channel": net.channel,
                "auth":    auth_short(net.authmode),
            })
        wifi.radio.stop_scanning_networks()
        nets.sort(key=lambda n: n["rssi"], reverse=True)

        print(f"  {'SSID':<28}  {'Ch':>3}  {'RSSI':>5}  {'Signal':<20}  {'Auth':<6}  BSSID")
        print(f"  {'─'*28}  {'─'*3}  {'─'*5}  {'─'*20}  {'─'*6}  {'─'*17}")
        for n in nets:
            name = (n["ssid"][:26] + "..") if len(n["ssid"]) > 28 else n["ssid"]
            print(f"  {name:<28}  {n['channel']:>3}  {n['rssi']:>5}  {rssi_bar(n['rssi'])}  {n['auth']:<6}  {n['bssid']}")

        print(f"\n  {len(nets)} networks found.")

        # JSON output for host collector
        ts = time.monotonic()
        for n in nets:
            print(json.dumps({"type": "wifi", "ts": ts, **n}))

    except Exception as e:
        print(f"  Error: {e}")
        print(json.dumps({"type": "error", "source": "wifi", "msg": str(e)}))

    pixel[0] = (0, 20, 0)
    time.sleep(15)
