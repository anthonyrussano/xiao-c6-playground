"""
NeoPixel Demo — rainbow, breathing, and status patterns.
Deploy with: uv run xiao deploy board/examples/neopixel_demo.py
"""
import neopixel
import board
import time
import math

pixel = neopixel.NeoPixel(board.NEOPIXEL, 1, brightness=0.3, auto_write=True)

def hsv(h, s=1.0, v=1.0):
    """Convert HSV (0–1 floats) to RGB (0–255 ints)."""
    if s == 0:
        c = int(v * 255)
        return (c, c, c)
    i = int(h * 6) % 6
    f = h * 6 - int(h * 6)
    p, q, t = v*(1-s), v*(1-f*s), v*(1-(1-f)*s)
    r, g, b = [(v,t,p),(q,v,p),(p,v,t),(p,q,v),(t,p,v),(v,p,q)][i]
    return (int(r*255), int(g*255), int(b*255))

def rainbow(duration=8, speed=0.003):
    hue = 0.0
    end = time.monotonic() + duration
    while time.monotonic() < end:
        pixel[0] = hsv(hue % 1.0)
        hue += speed
        time.sleep(0.02)

def breathe(color, duration=6, rate=1.8):
    r, g, b = color
    end = time.monotonic() + duration
    while time.monotonic() < end:
        brightness = (math.sin(time.monotonic() * rate) + 1) / 2
        pixel[0] = (int(r*brightness), int(g*brightness), int(b*brightness))
        time.sleep(0.02)

def strobe(a, b, hz=3, duration=4):
    interval = 0.5 / hz
    end = time.monotonic() + duration
    toggle = True
    while time.monotonic() < end:
        pixel[0] = a if toggle else b
        toggle = not toggle
        time.sleep(interval)

def wipe(color, duration=0.4):
    pixel[0] = color
    time.sleep(duration)

# Status sequence — demonstrates what each colour means in code.py
sequences = [
    lambda: wipe((255, 200, 0), 1.0),       # amber  = boot
    lambda: rainbow(8),                       # cycling = active scanning
    lambda: breathe((0, 80, 255), 5),        # blue   = WiFi
    lambda: breathe((150, 0, 255), 5),       # purple = BLE
    lambda: breathe((0, 40, 0), 4),          # green  = idle
    lambda: strobe((255,20,0),(0,0,0), 4, 3),# red    = error flash
]

while True:
    for seq in sequences:
        seq()
    pixel[0] = (0, 0, 0)
    time.sleep(0.5)
