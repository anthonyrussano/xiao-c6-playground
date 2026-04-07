"""
Pico W — RGB Keypad Control Panel
xiao-c6-playground

Each key maps to a service/pipeline on the host control server.
Key colours show live state: off / pending (amber pulse) / running (colour pulse)
                              / failed (red) / success (cyan flash).

Requires Pimoroni MicroPython firmware (picokeypad library built-in).
Deploy: uv run xiao deploy-pico
"""
import network
import urequests
import time
import math
from picokeypad import PicoKeypad

try:
    from config import SSID, PASSWORD, CONTROL_SERVER, BRIGHTNESS, POLL_INTERVAL
except ImportError:
    raise RuntimeError("Copy pico/config.py to the Pico and fill in your WiFi + server IP.")

# ── Keypad setup ──────────────────────────────────────────────────────────────
pad = PicoKeypad()
pad.set_brightness(BRIGHTNESS)
NUM_KEYS = pad.get_num_pads()   # 16

# ── State cache ───────────────────────────────────────────────────────────────
status_cache = None
last_poll    = -999
prev_btns    = 0
connecting   = True

# ── Animation ─────────────────────────────────────────────────────────────────
def pulse_brightness(t, speed=3.0, lo=0.25, hi=1.0):
    """Sinusoidal brightness 0→1 for pulsing LEDs."""
    return lo + (hi - lo) * (math.sin(t * speed) * 0.5 + 0.5)

def apply_status(status, t):
    """Render all 16 keys from the server's status response."""
    for btn in status:
        i = btn["id"]
        r, g, b = btn["r"], btn["g"], btn["b"]
        if btn.get("pulse"):
            br = pulse_brightness(t)
            r, g, b = int(r * br), int(g * br), int(b * br)
        pad.illuminate(i, r, g, b)
    pad.update()

def show_connecting(t):
    """Amber slow pulse on all keys while connecting / server unreachable."""
    br = pulse_brightness(t, speed=1.5, lo=0.1, hi=0.6)
    for i in range(NUM_KEYS):
        pad.illuminate(i, int(180 * br), int(80 * br), 0)
    pad.update()

def flash_press(key_id, r, g, b, duration=0.12):
    """Brief bright flash on a key when pressed."""
    pad.illuminate(key_id, r, g, b)
    pad.update()
    time.sleep(duration)

# ── WiFi ──────────────────────────────────────────────────────────────────────
def connect_wifi():
    sta = network.WLAN(network.STA_IF)
    sta.active(True)
    if sta.isconnected():
        return sta
    print(f"Connecting to {SSID}…")
    # Boot animation: sweep all keys amber
    for i in range(NUM_KEYS):
        pad.illuminate(i, 100, 50, 0)
        pad.update()
        time.sleep(0.05)
    sta.connect(SSID, PASSWORD)
    timeout = 20
    while not sta.isconnected() and timeout > 0:
        time.sleep(0.5)
        timeout -= 1
    if sta.isconnected():
        ip = sta.ifconfig()[0]
        print(f"Connected: {ip}")
        # Success sweep — green
        for i in range(NUM_KEYS):
            pad.illuminate(i, 0, 150, 0)
            pad.update()
            time.sleep(0.03)
        time.sleep(0.3)
    else:
        print("WiFi failed — running offline (server unreachable).")
    return sta

# ── Server comms ──────────────────────────────────────────────────────────────
def fetch_status():
    try:
        r = urequests.get(CONTROL_SERVER + "/api/status", timeout=2)
        data = r.json()
        r.close()
        return data
    except Exception as e:
        print("Status fetch error:", e)
        return None

def send_press(btn_id):
    try:
        r = urequests.post(f"{CONTROL_SERVER}/api/press/{btn_id}", timeout=2)
        r.close()
    except Exception as e:
        print(f"Press {btn_id} error:", e)

# ── Boot ──────────────────────────────────────────────────────────────────────
wlan = connect_wifi()

# ── Main loop ─────────────────────────────────────────────────────────────────
while True:
    now_ms = time.ticks_ms()
    t      = now_ms / 1000.0   # float seconds for animation

    # ── Poll server ───────────────────────────────────────────────────────────
    if t - last_poll >= POLL_INTERVAL:
        new_status = fetch_status()
        if new_status is not None:
            status_cache = new_status
            connecting   = False
        else:
            connecting = True
            # Try to reconnect WiFi if lost
            if not wlan.isconnected():
                wlan.connect(SSID, PASSWORD)
        last_poll = t

    # ── Render LEDs ───────────────────────────────────────────────────────────
    if connecting or status_cache is None:
        show_connecting(t)
    else:
        apply_status(status_cache, t)

    # ── Button handling (rising-edge detection) ───────────────────────────────
    current_btns = pad.get_button_states()
    pressed      = current_btns & ~prev_btns

    if pressed:
        for i in range(NUM_KEYS):
            if (pressed >> i) & 1:
                # Brief visual feedback — invert colour
                pad.illuminate(i, 255, 255, 255)
                pad.update()
                send_press(i)
                # Force immediate status refresh after press
                new_status = fetch_status()
                if new_status:
                    status_cache = new_status
                last_poll = t

    prev_btns = current_btns
    time.sleep(0.05)   # ~20 fps animation
