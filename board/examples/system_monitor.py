"""
System Monitor — streams CPU temp, memory, uptime over serial.
Great for long-running health checks or spotting thermal patterns.

Deploy with: uv run xiao deploy board/examples/system_monitor.py
"""
import microcontroller
import supervisor
import gc
import time
import json
import neopixel
import board
import math

pixel = neopixel.NeoPixel(board.NEOPIXEL, 1, brightness=0.2, auto_write=True)

INTERVAL = 2  # seconds between readings
HISTORY  = 30  # readings to keep for rolling stats

temp_history = []

def temp_color(t):
    """Green → yellow → red based on CPU temp."""
    if t < 35:
        return (0, 80, 0)
    if t < 45:
        return (80, 80, 0)
    return (150, 0, 0)

sample_num = 0

print(json.dumps({"type": "boot", "ts": time.monotonic(), "note": "system_monitor"}))

while True:
    sample_num += 1
    temp  = microcontroller.cpu.temperature
    mem   = gc.mem_free()
    up    = supervisor.ticks_ms() / 1000

    pixel[0] = temp_color(temp)

    temp_history.append(temp)
    if len(temp_history) > HISTORY:
        temp_history.pop(0)

    avg_temp = sum(temp_history) / len(temp_history)
    min_temp = min(temp_history)
    max_temp = max(temp_history)

    record = {
        "type":       "system",
        "ts":         time.monotonic(),
        "sample":     sample_num,
        "cpu_temp_c": round(temp, 2),
        "avg_temp_c": round(avg_temp, 2),
        "min_temp_c": round(min_temp, 2),
        "max_temp_c": round(max_temp, 2),
        "free_mem_b": mem,
        "free_mem_kb": round(mem / 1024, 1),
        "uptime_s":   round(up, 1),
        "uptime_min": round(up / 60, 2),
    }
    print(json.dumps(record))

    # Human-readable summary every 10 samples
    if sample_num % 10 == 0:
        bar_len = 20
        mem_pct = 1 - (mem / 524288)  # 512KB total
        bar = "█" * int(mem_pct * bar_len) + "░" * (bar_len - int(mem_pct * bar_len))
        print(f"  Temp: {temp:.1f}°C (avg {avg_temp:.1f}°C)  |  Mem used: [{bar}]  |  Up: {up:.0f}s")

    time.sleep(INTERVAL)
