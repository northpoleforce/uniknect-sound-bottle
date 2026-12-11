# sound_bottle_server.py - 时空声景漂流瓶云端 HTTPS 音频服务、双 Broker MQTT 桥接与 5 场景实景寻宝演练台

import argparse
import base64
import json
import mimetypes
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.abspath(os.path.join(SERVER_DIR, ".."))
MP_SB_DIR = os.path.join(ROOT_DIR, "micropython", "sound_bottle")
for p in (SERVER_DIR, MP_SB_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import sb_config
import sb_geo
from mqtt_lite import MQTTLiteClient
from sound_bottle_engine import SoundBottleStore, synthesize_soundscape_wav

WEB_HTML_PATH = os.path.abspath(os.path.join(ROOT_DIR, "web", "sound_bottle.html"))
VENDOR_DIR = os.path.abspath(os.path.join(ROOT_DIR, "web", "vendor"))


class SoundBottleMQTTBridge:
    """将 4G Cat.1 寻宝盒 MQTT 主题与 SQLite 空间胶囊库双向绑定，支持本地 Mosquitto + 公网 EMQX 双 Broker。"""

    def __init__(
        self,
        store,
        broker="127.0.0.1",
        port=1883,
        topic_prefix="uniknect/sound_bottle",
        enable_mqtt=True,
        extra_brokers=None,
    ):
        self.store = store
        self.broker = broker
        self.port = int(port)
        self.topic_prefix = topic_prefix.rstrip("/")
        self._clients = []
        self._broker_states = {}
        self.mqtt_status = {"connected": False, "detail": "disabled" if not enable_mqtt else "initializing", "brokers": {}}

        if enable_mqtt:
            endpoints = [(self.broker, self.port)]
            for spec in (extra_brokers or []):
                spec = str(spec).strip()
                if not spec:
                    continue
                if ":" in spec:
                    h, p = spec.rsplit(":", 1)
                    ep = (h.strip(), int(p))
                else:
                    ep = (spec, 1883)
                if ep not in endpoints:
                    endpoints.append(ep)

            base_cid = f"sound_bottle_srv_{int(time.time()) % 100000}"
            for idx, (h, p) in enumerate(endpoints):
                label = f"{h}:{p}"
                self._broker_states[label] = {"connected": False, "detail": "initializing"}
                cli = MQTTLiteClient(
                    client_id=base_cid if idx == 0 else f"{base_cid}_{idx}",
                    host=h,
                    port=p,
                    keepalive=45,
                )
                cli.on_message = self._on_mqtt_message
                cli.on_status = self._make_status_cb(label)
                self._clients.append((label, cli))

    def _make_status_cb(self, label):
        def _cb(ok, detail):
            self._broker_states[label] = {"connected": bool(ok), "detail": str(detail)}
            any_ok = any(st["connected"] for st in self._broker_states.values())
            connected_labels = [k for k, v in self._broker_states.items() if v["connected"]]
            self.mqtt_status = {
                "connected": any_ok,
                "detail": ", ".join(connected_labels) if connected_labels else str(detail),
                "brokers": dict(self._broker_states),
            }
            print(f"[SB-MQTT][{label}] connected={ok} ({detail})")
        return _cb

    def start(self):
        if not self._clients:
            return
        topics = [
            f"{self.topic_prefix}/+/state",
            f"{self.topic_prefix}/+/event",
            f"{self.topic_prefix}/+/heartbeat",
        ]
        for _, cli in self._clients:
            cli.start_background(topics)

    def stop(self):
        for _, cli in self._clients:
            cli.stop()

    def _on_mqtt_message(self, topic, payload):
        parts = topic.split("/")
        if len(parts) < 3:
            return
        kind = parts[-1]
        device_id = parts[-2]
        try:
            data = json.loads(payload.decode("utf-8", errors="replace"))
            if not isinstance(data, dict):
                return
        except Exception:
            return

        if kind in ("state", "heartbeat"):
            self.store.upsert_device_state(device_id, data, is_demo=False)
        elif kind == "event":
            ev_type = str(data.get("type") or "event")
            detail = data.get("detail") or {}
            if ev_type == "capsule_unlocked" and detail.get("capsule_id"):
                self.store.record_unlock(
                    detail["capsule_id"],
                    device_id=device_id,
                    dist_m=detail.get("dist_m", 0.0),
                    method=detail.get("method", "auto_fence_4g"),
                    audio_bytes=detail.get("audio_bytes", 0),
                )
            summary = f"[{device_id}] {ev_type}"
            if detail.get("capsule_id"):
                summary += f" ({detail['capsule_id']})"
            self.store.record_event(device_id, ev_type, summary, data)

    def publish_command(self, device_id, cmd_dict):
        topic = f"{self.topic_prefix}/{device_id}/cmd"
        body = json.dumps(cmd_dict, ensure_ascii=False).encode("utf-8")
        delivered = []
        for label, cli in self._clients:
            if cli.connected:
                try:
                    cli.publish(topic, body)
                    delivered.append(label)
                except Exception as e:
                    print(f"[SB-MQTT][{label}] publish_command error: {e}")
        self.store.record_command(device_id, str(cmd_dict.get("action", "cmd")), cmd_dict, ",".join(delivered))
        return delivered


class SoundBottleDemoDirector:
    """
    公网访客与评审实景寻宝演练导演台（demo_explorer_02），绝不干扰在线真机 sound_bottle_01：
    1. campus_walk   : 校园银杏林荫漫步 -> 雷达由 175m 逼近 50m 围栏 -> 亮起自动 4G 拉取并播放学长留言
    2. cycling_trail : 滨江夜骑实景寻宝 -> 连续穿过川杨河与祖冲之路两枚胶囊围栏自动接力拆封
    3. bury_bottle   : 现场模拟 MIC1 录制并封存一枚新的实时地理语音胶囊（带环境快照落点地图）
    4. offline_cache : 地下通道断网录音暂存 UFS -> 走出隧道恢复 4G 自动补传封存
    5. reset         : 重置演练寻宝盒回探索起点
    """

    DEMO_ID = "demo_explorer_02"
    START_LAT = 31.204100
    START_LON = 121.586850

    def __init__(self, store):
        self.store = store
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread = None
        self.active_scenario = "idle"
        self.step_note = "就绪（可点击地图任意坐标点模拟漫步，或一键启动实景寻宝演练）"
        self._seq = 1

    def _sleep(self, sec):
        return not self._stop_evt.wait(sec)

    def _update_demo_pos(self, lat, lon, fsm_state="EXPLORING", note="", env=None, active_cid=None, net_ok=True, pending=0):
        all_caps = self.store.list_capsules(limit=80)
        ranked = sb_geo.rank_capsules(lat, lon, all_caps, fence_radius_m=50.0, radar_range_m=500.0)
        nearest = ranked[0] if ranked else None
        radar_targets = [
            {
                "capsule_id": c["capsule_id"],
                "title": c["title"],
                "dist_m": c["dist_m"],
                "bearing_deg": c["bearing_deg"],
                "dir_cn": c["dir_cn"],
                "dir_en": c["dir_en"],
                "in_fence": c["in_fence"],
            }
            for c in ranked[:8]
        ]
        e = env or {"temp_c": 22.4, "humi_pct": 51.2, "light_v": 1.06, "light_lux": 430, "light_label": "明亮自然光"}
        self.store.upsert_device_state(
            self.DEMO_ID,
            {
                "device_name": "互动演练寻宝盒·2号机",
                "author_name": "体验访客",
                "fsm_state": fsm_state,
                "note": note,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "loc_source": "gnss_live" if net_ok else "gnss_cached",
                "satellites": 11 if net_ok else 0,
                "temp_c": e["temp_c"],
                "humi_pct": e["humi_pct"],
                "light_v": e["light_v"],
                "light_lux": e["light_lux"],
                "light_label": e["light_label"],
                "fence_radius_m": 50.0,
                "radar_range_m": 500.0,
                "auto_play_in_fence": True,
                "in_fence": bool(nearest and nearest["in_fence"]),
                "nearest_capsule_id": nearest["capsule_id"] if nearest else None,
                "nearest_title": nearest["title"] if nearest else None,
                "nearest_dist_m": nearest["dist_m"] if nearest else None,
                "nearest_bearing_deg": nearest["bearing_deg"] if nearest else None,
                "nearest_dir_cn": nearest["dir_cn"] if nearest else None,
                "nearby_count": len(ranked),
                "radar_targets": radar_targets,
                "active_capsule_id": active_cid,
                "pending_offline_count": pending,
                "media": "UFS",
                "media_free_bytes": 542000,
                "mem_free_bytes": 118400,
                "net_online": net_ok,
                "mqtt_online": net_ok,
                "active_broker": "broker.emqx.io:1883",
                "ip_addr": "10.0.0.102",
                "rsrp": -84 if net_ok else -118,
                "csq": 15 if net_ok else 0,
                "sinr": 16.2 if net_ok else 0.0,
                "audio_available": True,
                "lcd_available": True,
                "speaker_volume": 4,
                "record_max_s": 8.0,
                "fw_version": sb_config.FW_VERSION,
            },
            is_demo=True,
        )
        return nearest

    def seed_demo_explorer(self, force_reset=False):
        if not force_reset and self.store.get_device(self.DEMO_ID) is not None:
            return
        self._update_demo_pos(
            self.START_LAT,
            self.START_LON,
            fsm_state="EXPLORING",
            note="位于张江科学城起点，彩屏雷达正在扫描 500 米内语音胶囊",
        )

    def handle_demo_walk(self, lat, lon, label="地图漫步点"):
        self.stop_scenario()
        nearest = self._update_demo_pos(lat, lon, fsm_state="EXPLORING", note=f"漫步至 {label}")
        unlocked = None
        if nearest and nearest["in_fence"]:
            self._update_demo_pos(
                lat,
                lon,
                fsm_state="PLAYING_CAPSULE",
                note=f"步入 50m 围栏（距 {nearest['dist_m']}m），彩屏雷达亮起并自动 4G 拉取《{nearest['title']}》",
                active_cid=nearest["capsule_id"],
            )
            self.store.record_unlock(
                nearest["capsule_id"],
                device_id=self.DEMO_ID,
                dist_m=nearest["dist_m"],
                method="auto_fence_4g",
            )
            self.store.record_event(
                self.DEMO_ID,
                "capsule_unlocked",
                f"演练寻宝盒步入 50m 围栏自动拆封《{nearest['title']}》（{nearest['dist_m']}m）",
                {"capsule_id": nearest["capsule_id"], "dist_m": nearest["dist_m"]},
            )
            unlocked = nearest
        return {"device": self.store.get_device(self.DEMO_ID), "unlocked": unlocked}

    def stop_scenario(self):
        self._stop_evt.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._stop_evt = threading.Event()
        self.active_scenario = "idle"

    def trigger(self, scenario):
        sc = str(scenario or "reset").strip().lower()
        with self._lock:
            self.stop_scenario()
            if sc == "reset":
                self.seed_demo_explorer(force_reset=True)
                self.active_scenario = "idle"
                self.step_note = "已重置演练寻宝盒回探索起点"
                return {"ok": True, "scenario": "reset", "note": self.step_note}
            self.active_scenario = sc
            self._thread = threading.Thread(target=self._run_scenario, args=(sc,), daemon=True)
            self._thread.start()
            return {"ok": True, "scenario": sc}

    def _run_scenario(self, sc):
        try:
            if sc == "campus_walk":
                pts = [
                    (31.204320, 121.587350, "沿科苑路林荫道出发，雷达捕获东北方向校园胶囊"),
                    (31.204760, 121.588020, "距离目标缩至 115 米，方位东北 52°"),
                    (31.205120, 121.588560, "距离目标 52 米，即将踏入 50 米声景围栏"),
                    (31.205360, 121.588860, "踏入 50 米围栏（11 米）！彩屏雷达内环高亮并闪烁蓝灯"),
                ]
                env = {"temp_c": 19.6, "humi_pct": 47.0, "light_v": 1.32, "light_lux": 265, "light_label": "林荫柔和光"}
                for idx, (la, lo, note) in enumerate(pts):
                    self.step_note = note
                    st = "FENCE_LOCKED" if idx == len(pts) - 1 else "EXPLORING"
                    self._update_demo_pos(la, lo, fsm_state=st, note=note, env=env)
                    if not self._sleep(1.3):
                        return
                # 自动 4G 拉取并播放
                self.step_note = "4G HTTPS 分块拉取《银杏大道·毕业季慢走留言》8kHz WAV（67 KB）..."
                self._update_demo_pos(31.205360, 121.588860, fsm_state="FETCHING_AUDIO", note=self.step_note, env=env, active_cid="cap_demo_campus")
                if not self._sleep(1.2):
                    return
                self.step_note = "TTS 播报时空铭牌后原声播放：2026-12-09 19.2°C 林荫柔和光"
                self._update_demo_pos(31.205360, 121.588860, fsm_state="PLAYING_CAPSULE", note=self.step_note, env=env, active_cid="cap_demo_campus")
                self.store.record_unlock("cap_demo_campus", device_id=self.DEMO_ID, dist_m=10.8, method="auto_fence_4g")
                self.store.record_event(self.DEMO_ID, "capsule_unlocked", "校园寻宝步入 50m 围栏，自动 4G 拉取播放《银杏大道·毕业季慢走留言》")
                if not self._sleep(3.5):
                    return
                self.step_note = "原声留言播放完毕，雷达继续待机探索"
                self._update_demo_pos(31.205360, 121.588860, fsm_state="FENCE_LOCKED", note=self.step_note, env=env)

            elif sc == "cycling_trail":
                env = {"temp_c": 14.5, "humi_pct": 65.0, "light_v": 2.55, "light_lux": 18, "light_label": "夜色星光"}
                steps = [
                    (31.204150, 121.588520, "EXPLORING", "滨江夜骑出发，车把寻宝盒切换夜色雷达视图", None),
                    (31.203780, 121.589650, "FETCHING_AUDIO", "骑入川杨河第 18 公里 50m 围栏（19m），4G 拉取夜骑路书", "cap_demo_cycling"),
                    (31.203710, 121.589790, "PLAYING_CAPSULE", "正在播放《川杨河夜骑·第 18 公里补给点》原声提示", "cap_demo_cycling"),
                    (31.204260, 121.588850, "EXPLORING", "继续沿绿道骑行，雷达指向西北 118m 晨光驿站", None),
                    (31.204640, 121.587820, "PLAYING_CAPSULE", "连续闯入第二枚 50m 围栏（9m），自动接力播报《祖冲之路·晨光第一班车》", "cap_demo_morning"),
                ]
                for la, lo, st, note, cid in steps:
                    self.step_note = note
                    self._update_demo_pos(la, lo, fsm_state=st, note=note, env=env, active_cid=cid)
                    if st == "PLAYING_CAPSULE" and cid:
                        self.store.record_unlock(cid, device_id=self.DEMO_ID, dist_m=14.0, method="auto_fence_4g")
                    if not self._sleep(1.8):
                        return
                self.step_note = "夜骑双点实景寻宝接力完成"
                self._update_demo_pos(31.204640, 121.587820, fsm_state="FENCE_LOCKED", note=self.step_note, env=env)

            elif sc == "bury_bottle":
                self._seq += 1
                la, lo = 31.204960, 121.587120
                env = {"temp_c": 23.8, "humi_pct": 44.6, "light_v": 0.94, "light_lux": 510, "light_label": "明亮自然光"}
                self.step_note = "长按 SW 键：MIC1 正在录制 4.5 秒时空声景胶囊..."
                self._update_demo_pos(la, lo, fsm_state="RECORDING", note=self.step_note, env=env)
                if not self._sleep(1.8):
                    return
                self.step_note = "松键封存：2KB 分块通过 4G HTTPS 上传录音与环境快照..."
                self._update_demo_pos(la, lo, fsm_state="SEALING_UPLOAD", note=self.step_note, env=env)
                if not self._sleep(1.2):
                    return
                wav_b, _, _, _ = synthesize_soundscape_wav("sunset", duration_s=4.0)
                cap = self.store.create_capsule(
                    {
                        "title": f"现地封存·阳光广场微风 #{self._seq}",
                        "author": "体验访客",
                        "scene_tag": "文旅打卡",
                        "place_name": "张江科学城·漫步广场",
                        "note_text": "由演练寻宝盒采集温湿度与光照后实时 4G 封存的声景漂流瓶。",
                        "lat": la,
                        "lon": lo,
                        "temp_c": env["temp_c"],
                        "humi_pct": env["humi_pct"],
                        "light_v": env["light_v"],
                        "light_lux": env["light_lux"],
                        "light_label": env["light_label"],
                        "device_id": self.DEMO_ID,
                    },
                    wav_b,
                    is_demo=False,
                    skip_normalize=True,
                )
                self.store.record_event(self.DEMO_ID, "capsule_sealed", f"现场封存新胶囊《{cap['title']}》（{cap['audio_bytes']} B）", {"capsule_id": cap["capsule_id"]})
                self.step_note = f"封存完成！新胶囊 {cap['capsule_id']} 已落点地图"
                self._update_demo_pos(la, lo, fsm_state="EXPLORING", note=self.step_note, env=env)

            elif sc == "offline_cache":
                self._seq += 1
                la, lo = 31.203520, 121.587950
                env = {"temp_c": 18.2, "humi_pct": 72.0, "light_v": 2.48, "light_lux": 24, "light_label": "暮色黄昏光"}
                self.step_note = "进入桥下盲区（4G 信号中断），MIC1 录音先暂存 EC200U 内部 UFS"
                self._update_demo_pos(la, lo, fsm_state="RECORDING", note=self.step_note, env=env, net_ok=False, pending=1)
                if not self._sleep(1.6):
                    return
                self.step_note = "断网队列已落盘 1 枚离线语音胶囊，等待走出盲区自动补传..."
                self._update_demo_pos(la, lo, fsm_state="EXPLORING", note=self.step_note, env=env, net_ok=False, pending=1)
                if not self._sleep(1.8):
                    return
                self.step_note = "走出桥洞恢复 4G LTE（RSRP -84 dBm），正在自动 2KB 分块补传离线录音..."
                self._update_demo_pos(la, lo, fsm_state="SEALING_UPLOAD", note=self.step_note, env=env, net_ok=True, pending=1)
                if not self._sleep(1.2):
                    return
                wav_b, _, _, _ = synthesize_soundscape_wav("rain", duration_s=3.8)
                cap = self.store.create_capsule(
                    {
                        "title": f"隧道口断网补传胶囊 #{self._seq}",
                        "author": "体验访客",
                        "scene_tag": "骑行路书",
                        "place_name": "川杨河下穿通道东侧",
                        "note_text": "断网期间先暂存 EC200U UFS，恢复 4G 后自动补传封存至真实录音坐标。",
                        "lat": la,
                        "lon": lo,
                        "temp_c": env["temp_c"],
                        "humi_pct": env["humi_pct"],
                        "light_v": env["light_v"],
                        "light_lux": env["light_lux"],
                        "light_label": env["light_label"],
                        "device_id": self.DEMO_ID,
                        "backfilled": True,
                    },
                    wav_b,
                    is_demo=False,
                    skip_normalize=True,
                )
                self.store.record_event(self.DEMO_ID, "capsule_backfilled", f"断网恢复后自动补传胶囊《{cap['title']}》", {"capsule_id": cap["capsule_id"]})
                self.step_note = f"离线语音胶囊补传成功（{cap['capsule_id']}）"
                self._update_demo_pos(la, lo, fsm_state="EXPLORING", note=self.step_note, env=env, net_ok=True, pending=0)
        finally:
            self.active_scenario = "idle"


class SoundBottleAppContext:
    def __init__(self, store, bridge, director, public_url=""):
        self.store = store
        self.bridge = bridge
        self.director = director
        self.public_url = public_url


def make_handler(ctx):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _send_bytes(self, code, data, content_type, extra_headers=None):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _send_json(self, code, obj):
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self._send_bytes(code, raw, "application/json; charset=utf-8")

        def _read_body(self, max_bytes=4 * 1024 * 1024):
            try:
                cl = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                raise ValueError("Invalid Content-Length")
            if cl < 0:
                raise ValueError("Negative Content-Length")
            if cl == 0:
                return b""
            if cl > max_bytes:
                raise OverflowError("Payload too large")
            buf = bytearray()
            while len(buf) < cl:
                chunk = self.rfile.read(min(65536, cl - len(buf)))
                if not chunk:
                    break
                buf.extend(chunk)
            return bytes(buf)

        def _read_json_post(self, max_bytes=65536):
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send_json(415, {"ok": False, "error": "Content-Type must be application/json"})
                return None
            try:
                body = self._read_body(max_bytes=max_bytes)
                data = json.loads(body.decode("utf-8")) if body else {}
            except OverflowError:
                self._send_json(413, {"ok": False, "error": "request body too large"})
                return None
            except Exception as e:
                self._send_json(400, {"ok": False, "error": f"invalid json: {e}"})
                return None
            if not isinstance(data, dict):
                self._send_json(400, {"ok": False, "error": "JSON object required"})
                return None
            return data

        def do_OPTIONS(self):
            self.send_response(405)
            self.send_header("Allow", "GET, HEAD, POST, DELETE")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html", "/sound_bottle.html"):
                if not os.path.isfile(WEB_HTML_PATH):
                    self._send_json(404, {"error": "dashboard html missing"})
                    return
                with open(WEB_HTML_PATH, "rb") as f:
                    data = f.read()
                self._send_bytes(200, data, "text/html; charset=utf-8")
                return

            if path.startswith("/vendor/"):
                rel = os.path.normpath(path[len("/vendor/") :]).lstrip("/\\")
                if ".." in rel:
                    self._send_json(403, {"error": "forbidden"})
                    return
                fp = os.path.join(VENDOR_DIR, rel)
                if not os.path.isfile(fp):
                    self._send_json(404, {"error": "asset not found"})
                    return
                ctype = mimetypes.guess_type(fp)[0] or "application/octet-stream"
                with open(fp, "rb") as f:
                    data = f.read()
                self._send_bytes(200, data, ctype, {"Cache-Control": "public, max-age=86400"})
                return

            if path == "/api/health":
                stats = ctx.store.stats_summary()
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "service": "quectel-sound-bottle",
                        "fw_compat": sb_config.FW_VERSION,
                        "public_url": ctx.public_url,
                        "mqtt": ctx.bridge.mqtt_status,
                        "stats": stats,
                        "server_ts": int(time.time()),
                    },
                )
                return

            if path == "/api/state":
                self._send_json(
                    200,
                    {
                        "devices": ctx.store.list_devices(),
                        "capsules": ctx.store.list_capsules(limit=120),
                        "unlock_logs": ctx.store.list_unlock_logs(limit=40),
                        "events": ctx.store.list_events(limit=50),
                        "stats": ctx.store.stats_summary(),
                        "mqtt": ctx.bridge.mqtt_status,
                        "demo": {
                            "device_id": ctx.director.DEMO_ID,
                            "active_scenario": ctx.director.active_scenario,
                            "step_note": ctx.director.step_note,
                        },
                        "server_ts": int(time.time()),
                    },
                )
                return

            if path == "/api/capsules/nearby":
                try:
                    lat = float(qs.get("lat", [31.204620])[0])
                    lon = float(qs.get("lon", [121.587610])[0])
                    radius_m = float(qs.get("radius_m", [500.0])[0])
                    limit = int(qs.get("limit", [12])[0])
                except Exception:
                    self._send_json(400, {"error": "invalid query params"})
                    return
                caps = ctx.store.query_nearby(lat, lon, radius_m=radius_m, limit=limit)
                self._send_json(200, {"count": len(caps), "radius_m": radius_m, "capsules": caps})
                return

            if path.startswith("/api/capsules/") and path.endswith("/audio.wav"):
                cid = path[len("/api/capsules/") : -len("/audio.wav")].strip("/")
                fpath = ctx.store.get_capsule_audio_path(cid)
                if not fpath:
                    self._send_json(404, {"error": "audio_not_found"})
                    return
                with open(fpath, "rb") as f:
                    data = f.read()
                total_len = len(data)
                rng_hdr = (self.headers.get("Range") or "").strip()
                if rng_hdr.startswith("bytes="):
                    try:
                        spec = rng_hdr[6:].split(",", 1)[0].strip()
                        s_part, e_part = spec.split("-", 1)
                        start = int(s_part) if s_part else 0
                        end = int(e_part) if e_part else (total_len - 1)
                        start = max(0, min(total_len - 1, start))
                        end = max(start, min(total_len - 1, end))
                        part = data[start : end + 1]
                        self._send_bytes(
                            206,
                            part,
                            "audio/wav",
                            {
                                "Accept-Ranges": "bytes",
                                "Content-Range": f"bytes {start}-{end}/{total_len}",
                                "X-Total-Bytes": str(total_len),
                                "Content-Disposition": f'inline; filename="{cid}.wav"',
                            },
                        )
                        return
                    except Exception:
                        pass
                self._send_bytes(
                    200,
                    data,
                    "audio/wav",
                    {
                        "Accept-Ranges": "bytes",
                        "X-Total-Bytes": str(total_len),
                        "Content-Disposition": f'inline; filename="{cid}.wav"',
                    },
                )
                return

            if path == "/api/export/capsules.csv":
                csv_text = ctx.store.export_capsules_csv().encode("utf-8")
                self._send_bytes(
                    200,
                    csv_text,
                    "text/csv; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="sound_bottle_capsules.csv"'},
                )
                return

            self._send_json(404, {"error": "not_found", "path": path})

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/capsules/upload":
                try:
                    ctype_base = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                    is_binary_audio = ctype_base.startswith("audio/") or ctype_base == "application/octet-stream"
                    if not is_binary_audio and ctype_base != "application/json":
                        self._send_json(415, {"ok": False, "error": "Content-Type must be application/json, audio/*, or application/octet-stream"})
                        return
                    body = self._read_body(max_bytes=4 * 1024 * 1024)
                    if is_binary_audio:
                        meta_hdr = (self.headers.get("X-Capsule-Meta") or "").strip()
                        meta = {}
                        if meta_hdr:
                            meta = json.loads(base64.b64decode(meta_hdr).decode("utf-8"))
                            if not isinstance(meta, dict):
                                raise ValueError("X-Capsule-Meta must decode to a JSON object")
                        wav_bytes = body
                    else:
                        payload = json.loads(body.decode("utf-8"))
                        if not isinstance(payload, dict):
                            raise ValueError("JSON object required")
                        meta = dict(payload)
                        audio_b64 = meta.pop("audio_b64", None)
                        if audio_b64:
                            if "," in audio_b64 and audio_b64.startswith("data:"):
                                audio_b64 = audio_b64.split(",", 1)[1]
                            wav_bytes = base64.b64decode(audio_b64)
                        else:
                            motif = str(meta.get("motif") or "morning")
                            wav_bytes, _, _, _ = synthesize_soundscape_wav(motif, duration_s=4.0)

                    cap = ctx.store.create_capsule(meta, wav_bytes, is_demo=False)
                    dev_id = cap.get("source_device") or "web_studio"
                    ctx.store.record_event(
                        dev_id,
                        "capsule_sealed",
                        f"封存声景漂流瓶《{cap['title']}》（{cap['duration_s']}s / {cap['audio_bytes']} B）",
                        {"capsule_id": cap["capsule_id"], "lat": cap["lat"], "lon": cap["lon"]},
                    )
                    self._send_json(201, {"ok": True, "capsule_id": cap["capsule_id"], "capsule": cap})
                except OverflowError:
                    self._send_json(413, {"ok": False, "error": "request body too large"})
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": str(e)})
                return

            if path.startswith("/api/capsules/") and path.endswith("/unlock"):
                cid = path[len("/api/capsules/") : -len("/unlock")].strip("/")
                data = self._read_json_post(max_bytes=65536)
                if data is None:
                    return
                cap = ctx.store.record_unlock(
                    cid,
                    device_id=data.get("device_id", "web_visitor"),
                    dist_m=data.get("dist_m", 0.0),
                    method=data.get("method", "web_listen"),
                )
                if not cap:
                    self._send_json(404, {"ok": False, "error": "capsule_not_found"})
                    return
                self._send_json(200, {"ok": True, "capsule": cap})
                return

            if path.startswith("/api/devices/") and path.endswith("/cmd"):
                did = path[len("/api/devices/") : -len("/cmd")].strip("/")
                cmd = self._read_json_post(max_bytes=65536)
                if cmd is None:
                    return

                if did == ctx.director.DEMO_ID:
                    act = str(cmd.get("action", "")).lower()
                    if act == "walk_to" and cmd.get("lat") is not None and cmd.get("lon") is not None:
                        res = ctx.director.handle_demo_walk(float(cmd["lat"]), float(cmd["lon"]), cmd.get("label", "地图点击点"))
                        self._send_json(200, {"ok": True, "demo": True, **res})
                        return
                    if act == "play_capsule" and cmd.get("capsule_id"):
                        cap = ctx.store.record_unlock(cmd["capsule_id"], device_id=did, dist_m=12.0, method="demo_play")
                        self._send_json(200, {"ok": True, "demo": True, "capsule": cap})
                        return
                    if act == "record_seal":
                        res = ctx.director.trigger("bury_bottle")
                        self._send_json(200, {"ok": True, "demo": True, **res})
                        return
                    if act == "ping":
                        self._send_json(200, {"ok": True, "demo": True, "device": ctx.store.get_device(did)})
                        return

                delivered = ctx.bridge.publish_command(did, cmd)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "device_id": did,
                        "action": cmd.get("action"),
                        "delivered_brokers": delivered,
                    },
                )
                return

            if path == "/api/demo/scenario":
                data = self._read_json_post(max_bytes=65536)
                if data is None:
                    return
                try:
                    res = ctx.director.trigger(data.get("scenario", "reset"))
                    self._send_json(200, res)
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": str(e)})
                return

            self._send_json(404, {"error": "not_found"})

        def do_DELETE(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/capsules/"):
                cid = path[len("/api/capsules/") :].strip("/")
                ok, reason = ctx.store.delete_capsule(cid, allow_demo=False)
                self._send_json(200 if ok else 400, {"ok": ok, "reason": reason, "capsule_id": cid})
                return
            self._send_json(404, {"error": "not_found"})

    return Handler


def create_server(
    host="127.0.0.1",
    port=8095,
    db_path=None,
    broker="127.0.0.1",
    mqtt_port=1883,
    extra_brokers=None,
    enable_mqtt=True,
    public_url="",
    seed_demo=True,
):
    db_file = db_path or os.path.join(SERVER_DIR, "sound_bottle.db")
    store = SoundBottleStore(db_file)
    if seed_demo:
        store.seed_demo_capsules()
    bridge = SoundBottleMQTTBridge(
        store=store,
        broker=broker,
        port=mqtt_port,
        enable_mqtt=enable_mqtt,
        extra_brokers=extra_brokers,
    )
    director = SoundBottleDemoDirector(store)
    if seed_demo:
        director.seed_demo_explorer()
    ctx = SoundBottleAppContext(store=store, bridge=bridge, director=director, public_url=public_url)
    httpd = ThreadingHTTPServer((host, int(port)), make_handler(ctx))
    httpd.allow_reuse_address = True
    httpd.ctx = ctx
    return httpd


def main():
    parser = argparse.ArgumentParser(description="UniKnect 时空声景漂流瓶云端音频与看板服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8095)
    parser.add_argument("--db", default=os.path.join(SERVER_DIR, "sound_bottle.db"))
    parser.add_argument("--broker", default="127.0.0.1")
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--extra-broker", action="append", default=[])
    parser.add_argument("--no-mqtt", action="store_true")
    parser.add_argument("--public-url", default="")
    parser.add_argument("--seed-demo", action="store_true", default=True)
    args = parser.parse_args()

    httpd = create_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        broker=args.broker,
        mqtt_port=args.mqtt_port,
        extra_brokers=args.extra_broker,
        enable_mqtt=not args.no_mqtt,
        public_url=args.public_url,
        seed_demo=args.seed_demo,
    )
    httpd.ctx.bridge.start()
    print(f"[SOUND-BOTTLE] Server listening on http://{args.host}:{args.port} (public={args.public_url or 'local'})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.ctx.director.stop_scenario()
        httpd.ctx.bridge.stop()
        httpd.server_close()
        httpd.ctx.store.close()


if __name__ == "__main__":
    main()
