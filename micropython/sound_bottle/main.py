# main.py - 时空声景漂流瓶上电自启入口（预留 1.5s Ctrl+C 调试窗口）

import time

try:
    import boot
    if getattr(boot, "SAFE_MODE", False):
        print("[BOTTLE] SAFE_MODE active, main.py skipped.")
        raise SystemExit
except SystemExit:
    raise
except Exception:
    pass

print("[BOTTLE] Starting Soundscape Drift Bottle in 1.5s (Ctrl+C to enter REPL)...")
time.sleep_ms(1500)

from sb_app import SoundBottleApp

app = SoundBottleApp()
app.run_forever()
