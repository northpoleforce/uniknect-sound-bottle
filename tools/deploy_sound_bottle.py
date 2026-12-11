# deploy_sound_bottle.py - 基于 MicroPython Raw-Paste 流控协议一键压缩烧录时空声景漂流瓶固件并做真机自检

import argparse
import base64
import glob
import hashlib
import io
import os
import struct
import subprocess
import sys
import time
import tokenize
import serial

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "micropython", "sound_bottle"))


def wait_for_port_free(port, timeout=60.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = subprocess.run(["fuser", port], capture_output=True, text=True)
        if not res.stdout.strip():
            return True
        time.sleep(1.0)
    return False


def _read_exact(ser, n, timeout=10.0):
    deadline = time.monotonic() + timeout
    buf = bytearray()
    while len(buf) < n and time.monotonic() < deadline:
        chunk = ser.read(n - len(buf))
        if chunk:
            buf += chunk
    if len(buf) < n:
        raise TimeoutError(f"Expected {n} bytes, got {len(buf)}")
    return bytes(buf)


def _read_until(ser, marker, timeout=15.0):
    deadline = time.monotonic() + timeout
    buf = bytearray()
    while time.monotonic() < deadline:
        b = ser.read(1)
        if b:
            buf += b
            if buf.endswith(marker):
                return bytes(buf)
    raise TimeoutError(f"Timeout waiting for {marker!r}, tail={bytes(buf[-120:])!r}")


def auto_break_reset_and_enter(ser, boot_wait_timeout=26.0):
    print("[AUTO-RESET] 正在通过 UART Break 自动复位开发板...")
    ser.reset_input_buffer()
    ser.send_break(duration=0.25)
    t0 = time.monotonic()
    deadline = t0 + boot_wait_timeout
    buf = bytearray()
    last_ctrl_c = 0.0
    while time.monotonic() < deadline:
        chunk = ser.read(512)
        if chunk:
            buf += chunk
            if (
                b"KeyboardInterrupt" in buf
                or b"\n>>>" in buf
                or b"\r>>>" in buf
                or b"[BOOT]" in buf
                or b"[BOTTLE]" in buf
                or b"[BIKE-GUARD]" in buf
                or b'Type "help()" for more information.' in buf
            ):
                time.sleep(0.25)
                ser.write(b"\x03\x03")
                time.sleep(0.25)
                ser.reset_input_buffer()
                ser.write(b"\x01")
                _read_until(ser, b"raw REPL; CTRL-B to exit\r\n>", timeout=3.0)
                print(f"[READY] 自动复位并进入 Raw REPL 成功（耗时 {time.monotonic() - t0:.1f}s）")
                return True
        if (time.monotonic() - t0) >= 5.0 and (time.monotonic() - last_ctrl_c) >= 0.45:
            last_ctrl_c = time.monotonic()
            ser.write(b"\x03\x03")
        time.sleep(0.05)
    return False


def enter_raw_repl(ser):
    ser.write(b"\r\x03\x03")
    time.sleep(0.35)
    ser.reset_input_buffer()
    ser.write(b"\x01")
    _read_until(ser, b"raw REPL; CTRL-B to exit\r\n>", timeout=3.0)


def exec_raw_paste(ser, code, timeout=30.0):
    data = code.encode("utf-8")
    ser.reset_input_buffer()
    ser.write(b"\x05A\x01")
    hdr = _read_exact(ser, 2, timeout=3.0)
    if hdr != b"R\x01":
        raise RuntimeError(f"Raw-paste not accepted: {hdr!r}")
    win_size = struct.unpack("<H", _read_exact(ser, 2, timeout=3.0))[0]
    win_rem = 0
    idx = 0
    while idx < len(data):
        while win_rem == 0 or ser.in_waiting:
            ack = _read_exact(ser, 1, timeout=5.0)
            if ack == b"\x01":
                win_rem += win_size
            elif ack == b"\x04":
                ser.write(b"\x04")
                raise RuntimeError("Device aborted raw-paste")
            else:
                raise RuntimeError(f"Unexpected ack: {ack!r}")
        chunk = data[idx : idx + min(win_rem, 64)]
        ser.write(chunk)
        ser.flush()
        idx += len(chunk)
        win_rem -= len(chunk)
    ser.write(b"\x04")
    ser.flush()

    while True:
        b = _read_exact(ser, 1, timeout=5.0)
        if b == b"\x04":
            break
        if b == b"\x01":
            continue
        raise RuntimeError(f"Unexpected pre-exec byte: {b!r}")

    stdout = _read_until(ser, b"\x04", timeout=timeout)[:-1].decode("utf-8", errors="replace")
    stderr = _read_until(ser, b"\x04>", timeout=timeout)[:-2].decode("utf-8", errors="replace")
    if stderr.strip():
        raise RuntimeError(f"Remote error:\n{stderr}\nStdout:\n{stdout}")
    return stdout


def strip_python_source(src_text, filename):
    """使用标准库 tokenize 安全移除注释与文档字符串，保留缩进并经 compile() 校验。"""
    out = []
    prev_toktype = tokenize.INDENT
    last_lineno = -1
    last_col = 0
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(src_text).readline))
    except Exception:
        return src_text.encode("utf-8")

    for tok_type, tok_str, (sline, scol), (eline, ecol), _ in tokens:
        if sline > last_lineno:
            last_col = 0
        if scol > last_col:
            out.append(" " * (scol - last_col))
        if tok_type == tokenize.COMMENT:
            pass
        elif tok_type == tokenize.STRING and prev_toktype in (tokenize.INDENT, tokenize.NEWLINE, tokenize.NL, tokenize.ENCODING):
            if prev_toktype == tokenize.INDENT:
                out.append("pass")
        else:
            out.append(tok_str)
        if tok_type not in (tokenize.NL, tokenize.COMMENT):
            prev_toktype = tok_type
        last_col = ecol
        last_lineno = eline

    compact_lines = [ln.rstrip() for ln in "".join(out).splitlines() if ln.strip()]
    result = ("\n".join(compact_lines) + "\n").encode("utf-8")
    try:
        compile(result, filename, "exec")
        return result
    except SyntaxError:
        return src_text.encode("utf-8")


def clean_flash(ser):
    code = r"""
import gc, os
try:
    from quectel import Log
    Log().set_level(Log.NONE)
except Exception:
    pass
keep = {"pybcdc.inf", "README.txt"}
removed = []
vis_bytes = 0
for name in os.listdir("/flash"):
    p = "/flash/" + name
    if name not in keep and (name.endswith(".py") or name.endswith(".json")):
        try:
            os.remove(p)
            removed.append(name)
        except Exception:
            pass
    else:
        try:
            vis_bytes += os.stat(p)[6]
        except Exception:
            pass
gc.collect()
sv = os.statvfs("/flash")
total_b = sv[0] * sv[2]
free_b = sv[0] * sv[3]
leaked_b = max(0, total_b - free_b - vis_bytes)
reformatted = False
if leaked_b > 24576 or free_b < 160000:
    try:
        import pyb
        bdev = pyb.Flash(start=0)
        os.umount("/flash")
        os.VfsFat.mkfs(bdev)
        os.mount(bdev, "/flash")
        sv = os.statvfs("/flash")
        free_b = sv[0] * sv[3]
        reformatted = True
    except Exception as _e:
        print("MKFS_WARN:", _e)
print("CLEANED:", len(removed), "FREE:", free_b, "TOTAL:", total_b, "REFORMATTED:", reformatted)
"""
    print("[FLASH]", exec_raw_paste(ser, code, timeout=25.0).strip())


def upload_file(ser, local_path, remote_name, compact=True):
    raw_text = open(local_path, "r", encoding="utf-8").read()
    data = strip_python_source(raw_text, remote_name) if (compact and local_path.endswith(".py")) else raw_text.encode("utf-8")
    sha = hashlib.sha256(data).hexdigest()
    remote_path = f"/flash/{remote_name}"

    exec_raw_paste(
        ser,
        f"import binascii, gc, hashlib, os\n"
        f"try:\n    _f.close()\nexcept Exception:\n    pass\n"
        f"_f = None\ngc.collect()\n"
        f"_f = open({remote_path!r}, 'wb')\n",
        timeout=15.0,
    )
    chunk_size = 512
    for off in range(0, len(data), chunk_size):
        b64 = base64.b64encode(data[off : off + chunk_size]).decode("ascii")
        exec_raw_paste(ser, f"_f.write(binascii.a2b_base64('{b64}'))\n", timeout=15.0)

    verify_code = (
        f"_f.close()\n_f = None\ngc.collect()\n"
        f"if hasattr(os, 'sync'): os.sync()\n"
        f"h = hashlib.sha256()\n"
        f"with open({remote_path!r}, 'rb') as rf:\n"
        f"    while True:\n"
        f"        c = rf.read(512)\n"
        f"        if not c: break\n"
        f"        h.update(c)\n"
        f"print(binascii.hexlify(h.digest()).decode(), os.stat({remote_path!r})[6])\n"
    )
    out = exec_raw_paste(ser, verify_code, timeout=15.0).strip().split()
    if not out or out[0] != sha:
        raise RuntimeError(f"SHA256 mismatch for {remote_name}: expected {sha}, got {out}")
    print(f"  [OK] {remote_name:18s} {len(data):6d} bytes (orig {len(raw_text.encode('utf-8')):6d}) sha={sha[:10]}")
    return len(data)


def run_hw_self_test(ser, live_audio_test=False):
    code = r"""
import gc, json, os, time
try:
    from quectel import Log
    Log().set_level(Log.NONE)
except Exception:
    pass
from sb_app import SoundBottleApp
app = SoundBottleApp()
rep = app.boot()
sv = os.statvfs("/flash")
rep["flash_free_bytes"] = sv[0] * sv[3]
rep["flash_total_bytes"] = sv[0] * sv[2]
print("SELF_TEST_JSON:" + json.dumps(rep))
"""
    if live_audio_test:
        code += r"""
# 1. 真机 MIC1 实录 2.6 秒 WAV -> 4G HTTPS 2KB 分块上传至公网云端
t0 = time.ticks_ms()
ok_rec, msg_rec = app.begin_recording(
    meta_override={
        "title": "真机实录·UniKnect MIC1 声景胶囊",
        "author": "UniKnect真机",
        "scene_tag": "真机封存",
        "place_name": "张江桌面联调实验室",
        "note_text": "由 STM32+EC200U 开发板 MIC1 现场录制并通过 4G HTTPS 2KB 分块上传的真实 8kHz 原声 WAV。",
    },
    target_duration_s=2.6,
)
time.sleep_ms(2700)
ok_seal, res_seal = app.finish_recording_and_seal()
t_up_ms = time.ticks_diff(time.ticks_ms(), t0)
gc.collect()
print("LIVE_UPLOAD_JSON:" + json.dumps({
    "ok_rec": ok_rec,
    "ok_seal": ok_seal,
    "elapsed_ms": t_up_ms,
    "mem_free_after_upload": gc.mem_free(),
    "capsule_id": res_seal.get("capsule_id") if isinstance(res_seal, dict) else None,
    "uploaded_bytes": res_seal.get("uploaded_bytes") if isinstance(res_seal, dict) else None,
    "error": res_seal.get("error") if isinstance(res_seal, dict) else str(res_seal),
}))

# 2. 真机步入 50 米围栏 -> 彩屏雷达亮起 -> 4G HTTPS Keep-Alive 8KB Range 分段下载 -> TTS 播报 + Audio.play_local() 原声播放
t1 = time.ticks_ms()
res_walk = app.handle_command({
    "action": "walk_to",
    "lat": 31.204650,
    "lon": 121.587700,
    "label": "祖冲之路晨光驿站50米围栏内",
})
while not app.audio.poll_playback_finished():
    time.sleep_ms(120)
t_dl_ms = time.ticks_diff(time.ticks_ms(), t1)
gc.collect()
print("LIVE_FENCE_PLAY_JSON:" + json.dumps({
    "walk_ok": res_walk.get("ok") if isinstance(res_walk, dict) else False,
    "fsm_state": app.state,
    "in_fence": bool(app.ranked_capsules and app.ranked_capsules[0].get("in_fence")),
    "nearest_capsule_id": app.ranked_capsules[0].get("capsule_id") if app.ranked_capsules else None,
    "nearest_dist_m": app.ranked_capsules[0].get("dist_m") if app.ranked_capsules else None,
    "play_wav_path": app.storage.play_wav_path,
    "play_wav_bytes": app.storage.wav_size(app.storage.play_wav_path),
    "elapsed_ms": t_dl_ms,
    "mem_free_after_play": gc.mem_free(),
    "note": app.last_note,
}))
"""
    out = exec_raw_paste(ser, code, timeout=160.0)
    print(out)


def main():
    parser = argparse.ArgumentParser(description="烧录时空声景漂流瓶固件至 STM32 /flash")
    parser.add_argument("--port", default="/dev/ttyACM0")
    parser.add_argument("--no-compact", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--live-audio-test", action="store_true")
    parser.add_argument("--no-reboot", action="store_true")
    args = parser.parse_args()

    wait_for_port_free(args.port, 30.0)
    ser = serial.Serial(args.port, 115200, timeout=0.5)
    try:
        try:
            enter_raw_repl(ser)
            print("[READY] 直接进入 Raw REPL")
        except Exception:
            if not auto_break_reset_and_enter(ser):
                raise RuntimeError("无法进入 Raw REPL")

        clean_flash(ser)
        files = sorted(glob.glob(os.path.join(SRC_DIR, "*.py")))
        total_written = 0
        for fp in files:
            total_written += upload_file(ser, fp, os.path.basename(fp), compact=not args.no_compact)

        sv_out = exec_raw_paste(
            ser,
            "import os\nif hasattr(os,'sync'): os.sync()\nsv=os.statvfs('/flash')\nprint(sv[0]*sv[3], sv[0]*sv[2])\n",
        ).strip()
        print(f"[DONE] 已写入 {len(files)} 个模块，共 {total_written} 字节，/flash 余量/总量: {sv_out}")

        if args.self_test or args.live_audio_test:
            print("=== 运行真机硬件全链路自检与 4G 音频闭环实测 ===")
            run_hw_self_test(ser, live_audio_test=args.live_audio_test)

        if not args.no_reboot:
            print("[REBOOT] 发送 Ctrl-B + Ctrl-D 重启运行 main.py...")
            ser.write(b"\x02")
            time.sleep(0.2)
            ser.write(b"\x04")
            time.sleep(1.5)
    finally:
        ser.close()


if __name__ == "__main__":
    main()
