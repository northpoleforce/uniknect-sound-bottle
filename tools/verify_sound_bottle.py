# verify_sound_bottle.py - 时空声景漂流瓶静态语法、前端 JS 语法、单元测试与公网 HTTPS 端到端验活脚本

import argparse
import glob
import json
import os
import py_compile
import re
import subprocess
import sys
import urllib.request

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def check_python():
    files = (
        glob.glob(os.path.join(ROOT_DIR, "micropython", "sound_bottle", "*.py"))
        + glob.glob(os.path.join(ROOT_DIR, "server", "*.py"))
        + glob.glob(os.path.join(ROOT_DIR, "tools", "*.py"))
        + glob.glob(os.path.join(ROOT_DIR, "tests", "*.py"))
    )
    for fp in sorted(set(files)):
        py_compile.compile(fp, doraise=True)
    print(f"[OK] Python 静态语法校验通过（{len(set(files))} 个文件）")


def check_shell():
    scripts = sorted(glob.glob(os.path.join(ROOT_DIR, "scripts", "*.sh")))
    if scripts:
        res = subprocess.run(["bash", "-n", *scripts])
        if res.returncode != 0:
            raise RuntimeError("bash -n failed")
        print(f"[OK] Shell 脚本语法校验通过（{len(scripts)} 个文件）")


def check_js():
    html_path = os.path.join(ROOT_DIR, "web", "sound_bottle.html")
    html = open(html_path, encoding="utf-8").read()
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
    js = "\n".join(s for s in scripts if s.strip())
    p = subprocess.run(["node", "--check"], input=js, text=True, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("Frontend JS syntax error:\n" + p.stderr)
    print("[OK] 前端 sound_bottle.html 内联 JS 语法校验通过")


def run_pytest():
    res = subprocess.run([
        sys.executable, "-m", "pytest", "-v",
        os.path.join(ROOT_DIR, "tests"),
    ])
    if res.returncode != 0:
        raise RuntimeError("pytest failed")


def _fetch_bytes(url, retries=4):
    last_err = None
    for _ in range(retries):
        p = subprocess.run(
            ["curl", "-4", "-fsS", "--connect-timeout", "12", "--max-time", "25", url],
            capture_output=True,
        )
        if p.returncode == 0:
            return p.stdout
        last_err = p.stderr.decode("utf-8", errors="replace")
    raise RuntimeError(f"GET {url} failed: {last_err}")


def check_https(url):
    base = url.rstrip("/") + "/"
    data = json.loads(_fetch_bytes(base + "api/health").decode("utf-8"))
    assert data.get("status") == "ok"
    print("[OK] 公网 HTTPS 健康检查通过:", json.dumps(data, ensure_ascii=False))
    st = json.loads(_fetch_bytes(base + "api/state").decode("utf-8"))
    caps = st.get("capsules", [])
    devs = st.get("devices", [])
    print(f"[OK] 公网胶囊数: {len(caps)}, 在线/演示设备: {[d['device_id'] for d in devs]}")
    if caps:
        cid = caps[0]["capsule_id"]
        raw = _fetch_bytes(base + f"api/capsules/{cid}/audio.wav")
        assert raw[:4] == b"RIFF" and len(raw) > 10000
        print(f"[OK] 公网 WAV 原声流校验通过: {cid} ({len(raw)} 字节)")
    js_vendor = _fetch_bytes(base + "vendor/leaflet.min.js")
    assert len(js_vendor) > 50000
    print(f"[OK] 公网子路径 Leaflet 静态资源正常 ({len(js_vendor)} 字节)")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--https-url", default="")
    args = parser.parse_args()
    check_python()
    check_shell()
    check_js()
    run_pytest()
    if args.https_url:
        check_https(args.https_url)


if __name__ == "__main__":
    main()
