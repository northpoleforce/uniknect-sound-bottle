# test_sound_bottle.py - 时空声景漂流瓶全链路单元测试与本地真实 HTTP/MQTT 环回集成测试

import base64
import json
import math
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.request

import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MP_DIR = os.path.join(ROOT_DIR, "micropython", "sound_bottle")
SRV_DIR = os.path.join(ROOT_DIR, "server")
for p in (MP_DIR, SRV_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import sb_config
import sb_geo
import sb_sensors
from sb_app import SoundBottleApp
from sb_audio import SoundBottleAudio, split_tts_chunks
from sb_comms import SoundHttpClient, SoundNetworkLink
from sb_storage import SoundBottleStorage
from sound_bottle_engine import (
    SoundBottleStore,
    encode_pcm16_wav,
    normalize_wav_to_8k_mono,
    synthesize_soundscape_wav,
)
from sound_bottle_server import create_server


class _FakeAudioDriver:
    PLAY_END = 0
    PLAY_STOP = 1
    TTS_END = 2
    TTS_STOP = 3

    def __init__(self, storage):
        self.storage = storage
        self.cb = None
        self.tts_log = []
        self.played_paths = []
        self.recorded_paths = []

    def init(self, cb):
        self.cb = cb
        return True

    def set_speaker_volume(self, v):
        pass

    def tts_set_speed(self, v):
        pass

    def tts_set_volume(self, v):
        pass

    def record_start(self, path):
        self.recorded_paths.append(path)
        wav_b, _, _, _ = synthesize_soundscape_wav("campus", duration_s=2.0)
        self.storage._media.write_bytes(path, wav_b)

    def record_stop(self):
        pass

    def tts_play(self, text):
        self.tts_log.append(text)
        if self.cb:
            self.cb(self.TTS_END)

    def tts_stop(self):
        pass

    def play_local(self, path, repeat=False):
        self.played_paths.append(path)
        if self.cb:
            self.cb(self.PLAY_END)

    def play_stop(self):
        pass


class _FakeLcd:
    WIDTH = 160
    HEIGHT = 128
    WHITE = 0xFFFF
    YELLOW = 0xFFE0

    def __init__(self):
        self.flushes = 0
        self.texts = []

    def COLOR565(self, r, g, b):
        return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)

    def fill_screen(self, c):
        pass

    def draw_circle(self, x, y, r, c):
        pass

    def draw_line(self, x1, y1, x2, y2, c):
        pass

    def draw_rectangle(self, x, y, w, h, c):
        pass

    def fill_rectangle(self, x, y, w, h, c):
        pass

    def show_string(self, x, y, txt, fc, bc, size=12):
        self.texts.append(txt)

    def flush(self):
        self.flushes += 1


class _LoopbackMqttBroker:
    """最小化本地 TCP MQTT 3.1.1 环回代理，用于真实 socket 双向指令与事件验收。"""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.running = True
        self.clients = []
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._accept_loop, daemon=True)
        self.thread.start()

    def _accept_loop(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(0.5)
            with self.lock:
                self.clients.append(conn)
            threading.Thread(target=self._client_loop, args=(conn,), daemon=True).start()

    @staticmethod
    def _read_rem_len(conn):
        mult = 1
        val = 0
        while True:
            b = conn.recv(1)
            if not b:
                return None
            byte = b[0]
            val += (byte & 127) * mult
            if (byte & 128) == 0:
                return val
            mult *= 128

    @staticmethod
    def _encode_rem_len(n):
        out = bytearray()
        while True:
            d = n % 128
            n //= 128
            if n > 0:
                d |= 128
            out.append(d)
            if n == 0:
                break
        return bytes(out)

    def _broadcast_publish(self, topic_bytes, payload_bytes):
        var_hdr = struct.pack("!H", len(topic_bytes)) + topic_bytes + payload_bytes
        pkt = b"\x30" + self._encode_rem_len(len(var_hdr)) + var_hdr
        with self.lock:
            for c in list(self.clients):
                try:
                    c.sendall(pkt)
                except Exception:
                    pass

    def _client_loop(self, conn):
        try:
            while self.running:
                try:
                    hdr = conn.recv(1)
                except socket.timeout:
                    continue
                if not hdr:
                    break
                ptype = hdr[0] >> 4
                rem = self._read_rem_len(conn)
                if rem is None:
                    break
                body = b""
                while len(body) < rem:
                    chunk = conn.recv(rem - len(body))
                    if not chunk:
                        break
                    body += chunk
                if ptype == 1:  # CONNECT
                    conn.sendall(b"\x20\x02\x00\x00")
                elif ptype == 8:  # SUBSCRIBE
                    pid = body[:2]
                    conn.sendall(b"\x90\x03" + pid + b"\x00")
                elif ptype == 12:  # PINGREQ
                    conn.sendall(b"\xd0\x00")
                elif ptype == 3:  # PUBLISH
                    tlen = struct.unpack("!H", body[:2])[0]
                    topic = body[2 : 2 + tlen]
                    payload = body[2 + tlen :]
                    self._broadcast_publish(topic, payload)
        except Exception:
            pass
        finally:
            with self.lock:
                if conn in self.clients:
                    self.clients.remove(conn)
            try:
                conn.close()
            except Exception:
                pass

    def stop(self):
        self.running = False
        try:
            self.sock.close()
        except Exception:
            pass


def test_geo_fence_compass_and_radar_projection():
    # 两点约 18m，应在 50m 围栏内
    d_in = sb_geo.haversine_m(31.204680, 121.587740, 31.204580, 121.587880)
    assert 10.0 <= d_in <= 25.0

    # 方位角：正北与正东
    br_n = sb_geo.compute_bearing_deg(31.2000, 121.5800, 31.2050, 121.5800)
    assert sb_geo.bearing_to_compass(br_n) == ("正北", "N")
    br_e = sb_geo.compute_bearing_deg(31.2000, 121.5800, 31.2000, 121.5850)
    assert sb_geo.bearing_to_compass(br_e) == ("正东", "E")

    # 雷达投影：正北偏移应落在 dy < 0, dx == 0
    dx, dy = sb_geo.project_to_radar(50.0, 0.0, 500.0, 45)
    assert dx == 0 and dy < -10

    # 光敏与摇杆解码
    lbl, lux, code = sb_sensors.classify_light_scene(0.42)
    assert code == "SUNNY" and lux > 500
    assert sb_sensors.decode_joystick_u16(65535) == "NONE"
    assert sb_sensors.decode_joystick_u16(20000) == "CENTER"

    # TTS 分句不超过 34 字
    segs = split_tts_chunks("发现声景漂流瓶，银杏大道毕业季慢走留言，距您12米。由电子系林同学封存于2026年12月，当时气温19.2度，林荫柔和光，正在播放原声留言。", max_chars=34)
    assert len(segs) >= 2 and all(len(s) <= 34 for s in segs)


def test_wav_resampling_44k_stereo_to_8k_mono():
    # 构造 1 秒 44.1kHz 双声道正弦波，验证纯标准库重采样至 8kHz 单声道 16-bit WAV
    sr = 44100
    import io, wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for i in range(sr):
            v = int(14000 * math.sin(2.0 * math.pi * 440.0 * i / sr))
            frames.extend(struct.pack("<hh", v, v))
        wf.writeframes(bytes(frames))

    wav_8k, dur_s, out_sr, wf_bars = normalize_wav_to_8k_mono(buf.getvalue())
    assert out_sr == 8000
    assert 0.95 <= dur_s <= 1.05
    assert len(wf_bars) == 32 and max(wf_bars) >= 50
    assert wav_8k[:4] == b"RIFF" and len(wav_8k) == 44 + 8000 * 2


def test_store_seed_nearby_upload_and_csv():
    with tempfile.TemporaryDirectory() as tmp:
        store = SoundBottleStore(os.path.join(tmp, "sb.db"))
        seeded = store.seed_demo_capsules()
        assert seeded == 5
        assert store.seed_demo_capsules() == 0  # 幂等

        near = store.query_nearby(31.204680, 121.587740, radius_m=500.0)
        assert len(near) == 5
        assert near[0]["capsule_id"] == "cap_demo_morning"
        assert near[0]["dist_m"] == 0.0

        # 上传一枚自定义录音胶囊
        wav_b, _, _, _ = synthesize_soundscape_wav("cycling", duration_s=2.2)
        cap = store.create_capsule(
            {
                "title": "单元测试新胶囊",
                "author": "测试员",
                "scene_tag": "真机封存",
                "lat": 31.204200,
                "lon": 121.587000,
                "temp_c": 26.3,
                "humi_pct": 44.0,
                "light_label": "明亮自然光",
            },
            wav_b,
            is_demo=False,
        )
        assert cap["audio_bytes"] > 10000
        assert os.path.isfile(store.get_capsule_audio_path(cap["capsule_id"]))

        store.record_unlock(cap["capsule_id"], device_id="sound_bottle_01", dist_m=15.4, method="auto_fence_4g")
        assert store.get_capsule(cap["capsule_id"])["play_count"] == 1

        csv_out = store.export_capsules_csv()
        assert "单元测试新胶囊" in csv_out and "cap_demo_morning" in csv_out

        # 示例胶囊默认受保护，用户胶囊可删除
        ok_demo, reason_demo = store.delete_capsule("cap_demo_morning", allow_demo=False)
        assert not ok_demo and reason_demo == "demo_protected"
        ok_user, _ = store.delete_capsule(cap["capsule_id"])
        assert ok_user
        store.close()


def test_firmware_e2e_record_upload_fence_auto_fetch_and_offline_backfill():
    """真实端到端测试：设备端 SoundBottleApp + 本地 HTTP 服务器 + 本地真实 TCP MQTT 环回！"""
    broker = _LoopbackMqttBroker()
    with tempfile.TemporaryDirectory() as tmp:
        httpd = create_server(
            host="127.0.0.1",
            port=0,
            db_path=os.path.join(tmp, "server.db"),
            broker="127.0.0.1",
            mqtt_port=broker.port,
            enable_mqtt=True,
            seed_demo=True,
        )
        srv_port = httpd.server_address[1]
        httpd.ctx.bridge.start()
        srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        srv_thread.start()

        try:
            # 等后端 MQTT 桥连上本地 broker
            deadline = time.time() + 5.0
            while not httpd.ctx.bridge.mqtt_status.get("connected") and time.time() < deadline:
                time.sleep(0.05)

            dev_dir = os.path.join(tmp, "dev_flash")
            storage = SoundBottleStorage(flash_dir=dev_dir, media_dir=dev_dir)
            fake_drv = _FakeAudioDriver(storage)
            audio = SoundBottleAudio(audio_cls=lambda: fake_drv)
            fake_lcd = _FakeLcd()

            from simulate_sound_bottle import _SimMqttAdapter

            cfg = {
                "device_id": "sound_bottle_hw_test",
                "device_name": "测试真机寻宝盒",
                "cloud_host": "127.0.0.1",
                "cloud_port": srv_port,
                "cloud_tls": False,
                "cloud_base_path": "",
                "mqtt_broker": "127.0.0.1",
                "mqtt_port": broker.port,
                "mqtt_backup_broker": "",
                "home_lat": 31.204100,
                "home_lon": 121.586850,
            }
            link = SoundNetworkLink(cfg, mqtt_factory=lambda cid, h, p: _SimMqttAdapter(cid, h, p))
            from sb_radar_lcd import SoundRadarLCD
            lcd = SoundRadarLCD(enabled=True, lcd_obj=fake_lcd)
            app = SoundBottleApp(cfg_override=cfg, storage=storage, audio=audio, lcd=lcd, link=link, mock_hw=True)
            link.on_cmd_cb = app.handle_command

            # 1. 启动同步：应拉回 5 枚附近胶囊，处于 50m 围栏外 EXPLORING
            rep = app.boot()
            assert rep["nearby_count"] == 5
            assert app.state == sb_config.STATE_EXPLORING
            assert fake_lcd.flushes >= 1

            # 2. 步入 cap_demo_morning 的 50m 围栏（距 12m）-> 自动 4G 下载 WAV -> TTS 播报 -> Audio.play_local()
            res_walk = app.handle_command({"action": "walk_to", "lat": 31.204650, "lon": 121.587700, "label": "晨光驿站旁"})
            assert res_walk["ok"] is True
            assert len(fake_drv.tts_log) >= 1
            assert any("祖冲之路" in t for t in fake_drv.tts_log)
            assert len(fake_drv.played_paths) == 1
            assert storage.wav_size(storage.play_wav_path) > 30000

            # 播完回到探索态，再次检查冷却防重复触发
            app.step_once()
            assert app.state in (sb_config.STATE_FENCE_LOCKED, sb_config.STATE_EXPLORING)
            prev_plays = len(fake_drv.played_paths)
            app._check_geofence_trigger()
            assert len(fake_drv.played_paths) == prev_plays  # 冷却期内不重复自动触发

            # 3. 触发真机 MIC1 录音并 2KB 分块上传到服务器
            ok_rec, _ = app.begin_recording(
                meta_override={"title": "实测 MIC1 封存音", "author": "测试旅人", "scene_tag": "真机封存"},
                target_duration_s=1.5,
            )
            assert ok_rec and app.state == sb_config.STATE_RECORDING
            # 模拟录音已持续 1.6 秒，结束并上传
            app.audio.record_start_ms -= 1600
            ok_seal, seal_res = app.finish_recording_and_seal()
            assert ok_seal is True
            cid = seal_res["capsule_id"]
            assert httpd.ctx.store.get_capsule(cid) is not None
            assert httpd.ctx.store.get_capsule(cid)["title"] == "实测 MIC1 封存音"

            # 验证下载接口返回真实 WAV 及 RFC7233 206 Range 分段拉取
            with urllib.request.urlopen(f"http://127.0.0.1:{srv_port}/api/capsules/{cid}/audio.wav", timeout=5) as r:
                wav_dl = r.read()
                assert r.status == 200 and wav_dl[:4] == b"RIFF" and len(wav_dl) > 16000
            req_rng = urllib.request.Request(
                f"http://127.0.0.1:{srv_port}/api/capsules/{cid}/audio.wav",
                headers={"Range": "bytes=0-1023"},
            )
            with urllib.request.urlopen(req_rng, timeout=5) as rr:
                part = rr.read()
                assert rr.status == 206 and len(part) == 1024 and part == wav_dl[:1024]

            # 4. 断网暂存 + 恢复自动补传测试
            orig_port = app.cfg["cloud_port"]
            app.cfg["cloud_port"] = 1  # 模拟 4G 无法连接上传服务器
            app.begin_recording(meta_override={"title": "断网离线录音", "scene_tag": "骑行路书"})
            app.audio.record_start_ms -= 1800
            ok_off, _ = app.finish_recording_and_seal()
            assert ok_off is False
            assert app.storage.pending_count() == 1

            # 恢复网络后自动补传成功
            app.cfg["cloud_port"] = orig_port
            assert app._retry_pending_uploads() is True
            assert app.storage.pending_count() == 0
            all_titles = [c["title"] for c in httpd.ctx.store.list_capsules()]
            assert "断网离线录音" in all_titles

            # 5. 验证后端收到 MQTT 状态同步
            time.sleep(0.35)
            dev_row = httpd.ctx.store.get_device("sound_bottle_hw_test")
            assert dev_row is not None and dev_row["device_name"] == "测试真机寻宝盒"
        finally:
            httpd.shutdown()
            httpd.ctx.bridge.stop()
            httpd.server_close()
            httpd.ctx.store.close()
            broker.stop()
