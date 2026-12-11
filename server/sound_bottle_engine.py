# sound_bottle_engine.py - 时空声景漂流瓶 SQLite WAL 空间存储、纯标准库 8kHz WAV 音频处理与波形提取引擎

import csv
import io
import json
import math
import os
import sqlite3
import struct
import sys
import threading
import time
import wave

SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.abspath(os.path.join(SERVER_DIR, ".."))
MP_SB_DIR = os.path.join(ROOT_DIR, "micropython", "sound_bottle")
if MP_SB_DIR not in sys.path:
    sys.path.insert(0, MP_SB_DIR)

import sb_geo


def _now_ts():
    return int(time.time())


def _fmt_local_dt(ts=None):
    t = time.localtime(_now_ts() if ts is None else int(ts))
    return time.strftime("%Y-%m-%d %H:%M:%S", t)


def extract_waveform_bars(samples, num_bars=32):
    """从 16-bit PCM 整数样本提取 32 段归一化 RMS 波形高度 (6~100)。"""
    n = len(samples)
    if n <= 0:
        return [8] * num_bars
    step = max(1, n // num_bars)
    rms_list = []
    for i in range(num_bars):
        start = i * step
        end = n if i == num_bars - 1 else min(n, start + step)
        if start >= n:
            rms_list.append(0.0)
            continue
        acc = 0.0
        cnt = 0
        # 子采样步进避免大音频耗时
        stride = max(1, (end - start) // 160)
        for j in range(start, end, stride):
            v = samples[j]
            acc += v * v
            cnt += 1
        rms_list.append(math.sqrt(acc / max(1, cnt)))
    peak = max(rms_list) if rms_list else 1.0
    if peak < 180.0:
        peak = 180.0
    bars = []
    for r in rms_list:
        h = int(round((r / peak) * 92.0)) + 8
        bars.append(max(6, min(100, h)))
    return bars


def encode_pcm16_wav(samples, sample_rate=8000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        if samples:
            clamped = [max(-32768, min(32767, int(s))) for s in samples]
            wf.writeframes(struct.pack("<%dh" % len(clamped), *clamped))
    return buf.getvalue()


def normalize_wav_to_8k_mono(raw_wav_bytes, target_rate=8000, max_duration_s=25.0):
    """
    纯 Python 标准库将任意 PCM WAV（EC200U 8kHz MIC1 录音或浏览器 44.1/48kHz 录音）
    规范化为 EC200U 与浏览器双端零障碍直放的 8000Hz / 16-bit / Mono PCM WAV。
    返回: (wav_bytes, duration_s, sample_rate, waveform_bars)
    """
    if not raw_wav_bytes or len(raw_wav_bytes) <= 44:
        raise ValueError("WAV audio payload is empty or too short")
    with wave.open(io.BytesIO(raw_wav_bytes), "rb") as wf:
        n_ch = wf.getnchannels()
        samp_w = wf.getsampwidth()
        src_rate = wf.getframerate()
        n_frames = wf.getnframes()
        if src_rate <= 0 or n_frames <= 0:
            raise ValueError("Invalid WAV framerate or zero frames")
        max_frames = int(src_rate * max_duration_s)
        raw_frames = wf.readframes(min(n_frames, max_frames))

    if samp_w == 2:
        total_vals = len(raw_frames) // 2
        vals = struct.unpack("<%dh" % total_vals, raw_frames[: total_vals * 2])
    elif samp_w == 1:
        vals = [(b - 128) * 256 for b in raw_frames]
    elif samp_w == 3:
        vals = []
        for i in range(0, len(raw_frames) - 2, 3):
            v = raw_frames[i] | (raw_frames[i + 1] << 8) | (raw_frames[i + 2] << 16)
            if v & 0x800000:
                v -= 0x1000000
            vals.append(v >> 8)
    else:
        raise ValueError(f"Unsupported WAV sample width: {samp_w} bytes")

    # 混成单声道
    if n_ch == 1:
        mono = list(vals)
    else:
        mono = []
        frames_avail = len(vals) // n_ch
        for i in range(frames_avail):
            base = i * n_ch
            s = 0
            for c in range(n_ch):
                s += vals[base + c]
            mono.append(s // n_ch)

    # 线性插值重采样至 8000Hz
    if src_rate == target_rate:
        out_samples = mono
    else:
        ratio = float(src_rate) / float(target_rate)
        out_len = max(1, int(round(len(mono) / ratio)))
        out_samples = []
        max_idx = len(mono) - 1
        for i in range(out_len):
            pos = i * ratio
            idx = int(pos)
            frac = pos - idx
            if idx >= max_idx:
                out_samples.append(mono[max_idx])
            else:
                v = mono[idx] * (1.0 - frac) + mono[idx + 1] * frac
                out_samples.append(int(round(v)))

    # 若 EC200U 本身已是 8kHz 单声道 16-bit，保留原始波形数据并补齐规范头
    out_wav = encode_pcm16_wav(out_samples, sample_rate=target_rate)
    duration_s = round(len(out_samples) / float(target_rate), 2)
    waveform = extract_waveform_bars(out_samples, num_bars=32)
    return out_wav, duration_s, target_rate, waveform


def synthesize_soundscape_wav(motif="chime", duration_s=4.5, sample_rate=8000):
    """
    为内置文旅/校园/骑行示例胶囊合成悦耳的 8kHz 16-bit 单声道声景乐段（五声风铃/钢琴琶音/暖光和弦），
    保证无论在公网网页端点击试听，还是由真实 EC200U 开发板 4G 下载通过 8Ω 喇叭播放都清晰自然。
    """
    motifs = {
        "morning": [523.25, 659.25, 783.99, 1046.50, 783.99, 880.00],  # 晨光大调风铃
        "campus": [440.00, 523.25, 659.25, 587.33, 659.25, 880.00],    # 校园钟声五声
        "cycling": [392.00, 493.88, 587.33, 783.99, 659.25, 587.33],   # 骑行绿道轻快琶音
        "sunset": [349.23, 440.00, 523.25, 659.25, 523.25, 440.00],    # 落日暖调钢琴
        "rain": [329.63, 392.00, 493.88, 587.33, 493.88, 392.00],      # 雨夜柔和回响
    }
    notes = motifs.get(motif, motifs["morning"])
    total = int(round(float(duration_s) * sample_rate))
    note_len = max(1, total // len(notes))
    samples = []
    two_pi = 2.0 * math.pi

    for i in range(total):
        t = i / float(sample_rate)
        n_idx = min(len(notes) - 1, i // note_len)
        local_t = (i - n_idx * note_len) / float(sample_rate)
        freq = notes[n_idx]
        # 自然拨弦/风铃包络：快速起音 + 柔和指数衰减
        attack = min(1.0, local_t / 0.025)
        decay = math.exp(-local_t * 3.1)
        env = attack * decay
        # 基频 + 二次泛音 + 极轻环境和声
        sig = (
            0.62 * math.sin(two_pi * freq * t)
            + 0.24 * math.sin(two_pi * freq * 2.0 * t) * math.exp(-local_t * 4.5)
            + 0.14 * math.sin(two_pi * (freq * 0.5) * t)
        )
        # 首尾淡入淡出防爆音
        fade_in = min(1.0, i / 400.0)
        fade_out = min(1.0, (total - 1 - i) / 800.0)
        val = int(round(sig * env * fade_in * fade_out * 18500.0))
        samples.append(max(-32768, min(32767, val)))

    wav_bytes = encode_pcm16_wav(samples, sample_rate=sample_rate)
    wf_bars = extract_waveform_bars(samples, num_bars=32)
    return wav_bytes, round(total / float(sample_rate), 2), sample_rate, wf_bars


class SoundBottleStore:
    """SQLite WAL 持久化引擎：管理地理语音胶囊库、真实 WAV 文件仓、设备状态、拆封流水与演练数据。"""

    def __init__(self, db_path, audio_dir=None):
        self.db_path = os.path.abspath(db_path)
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self.audio_dir = os.path.abspath(audio_dir or os.path.join(os.path.dirname(self.db_path), "audio"))
        os.makedirs(self.audio_dir, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self):
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    device_id TEXT PRIMARY KEY,
                    device_name TEXT,
                    author_name TEXT,
                    is_demo INTEGER DEFAULT 0,
                    fsm_state TEXT,
                    note TEXT,
                    lat REAL,
                    lon REAL,
                    gcj_lat REAL,
                    gcj_lon REAL,
                    loc_source TEXT,
                    satellites INTEGER DEFAULT 0,
                    temp_c REAL,
                    humi_pct REAL,
                    light_v REAL,
                    light_lux INTEGER,
                    light_label TEXT,
                    fence_radius_m REAL DEFAULT 50.0,
                    radar_range_m REAL DEFAULT 500.0,
                    auto_play_in_fence INTEGER DEFAULT 1,
                    in_fence INTEGER DEFAULT 0,
                    nearest_capsule_id TEXT,
                    nearest_title TEXT,
                    nearest_dist_m REAL,
                    nearest_bearing_deg REAL,
                    nearest_dir_cn TEXT,
                    nearby_count INTEGER DEFAULT 0,
                    radar_targets_json TEXT,
                    active_capsule_id TEXT,
                    pending_offline_count INTEGER DEFAULT 0,
                    media TEXT,
                    media_free_bytes INTEGER DEFAULT 0,
                    mem_free_bytes INTEGER DEFAULT 0,
                    net_online INTEGER DEFAULT 0,
                    mqtt_online INTEGER DEFAULT 0,
                    active_broker TEXT,
                    ip_addr TEXT,
                    rsrp REAL,
                    csq INTEGER,
                    sinr REAL,
                    audio_available INTEGER DEFAULT 1,
                    lcd_available INTEGER DEFAULT 1,
                    speaker_volume INTEGER DEFAULT 4,
                    record_max_s REAL DEFAULT 8.0,
                    fw_version TEXT,
                    last_seen_ts INTEGER,
                    raw_json TEXT
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS capsules (
                    capsule_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    author TEXT NOT NULL,
                    scene_tag TEXT NOT NULL,
                    note_text TEXT,
                    place_name TEXT,
                    lat REAL NOT NULL,
                    lon REAL NOT NULL,
                    gcj_lat REAL NOT NULL,
                    gcj_lon REAL NOT NULL,
                    loc_source TEXT,
                    temp_c REAL,
                    humi_pct REAL,
                    light_v REAL,
                    light_lux INTEGER,
                    light_label TEXT,
                    audio_filename TEXT NOT NULL,
                    audio_bytes INTEGER DEFAULT 0,
                    duration_s REAL DEFAULT 0.0,
                    sample_rate INTEGER DEFAULT 8000,
                    waveform_json TEXT,
                    source_device TEXT,
                    play_count INTEGER DEFAULT 0,
                    is_demo INTEGER DEFAULT 0,
                    backfilled INTEGER DEFAULT 0,
                    created_at TEXT,
                    ts INTEGER
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS unlock_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    capsule_id TEXT NOT NULL,
                    capsule_title TEXT,
                    device_id TEXT,
                    dist_m REAL,
                    method TEXT,
                    audio_bytes INTEGER DEFAULT 0,
                    created_at TEXT,
                    ts INTEGER
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT,
                    kind TEXT,
                    summary TEXT,
                    payload_json TEXT,
                    created_at TEXT,
                    ts INTEGER
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT,
                    action TEXT,
                    payload_json TEXT,
                    delivered_brokers TEXT,
                    created_at TEXT,
                    ts INTEGER
                )
                """
            )
            self._conn.commit()

    def close(self):
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def _safe_capsule_id(self, prefix="cap"):
        return f"{prefix}_{int(time.time() * 1000) % 100000000:08d}"

    def create_capsule(self, meta, raw_wav_bytes, is_demo=False, fixed_id=None, skip_normalize=False):
        with self._lock:
            cid = str(fixed_id or meta.get("capsule_id") or self._safe_capsule_id("cap"))
            cid = "".join(ch for ch in cid if ch.isalnum() or ch in ("_", "-"))[:40]
            if not cid:
                cid = self._safe_capsule_id("cap")

            if skip_normalize:
                wav_bytes = raw_wav_bytes
                with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                    sr = wf.getframerate()
                    nf = wf.getnframes()
                    raw_f = wf.readframes(nf)
                    vals = struct.unpack("<%dh" % (len(raw_f) // 2), raw_f) if raw_f else ()
                duration_s = round(nf / float(max(1, sr)), 2)
                waveform = extract_waveform_bars(vals, 32)
            else:
                wav_bytes, duration_s, sr, waveform = normalize_wav_to_8k_mono(raw_wav_bytes)

            fname = f"{cid}.wav"
            fpath = os.path.join(self.audio_dir, fname)
            with open(fpath, "wb") as f:
                f.write(wav_bytes)

            lat = round(float(meta.get("lat", 31.204620)), 6)
            lon = round(float(meta.get("lon", 121.587610)), 6)
            glat, glon = sb_geo.wgs84_to_gcj02(lat, lon)
            ts = int(meta.get("ts") or _now_ts())
            created_at = str(meta.get("captured_at") or meta.get("created_at") or _fmt_local_dt(ts))

            row = {
                "capsule_id": cid,
                "title": str(meta.get("title") or f"声景胶囊 {created_at[5:16]}").strip()[:64],
                "author": str(meta.get("author") or "未知旅人").strip()[:32],
                "scene_tag": str(meta.get("scene_tag") or "文旅打卡").strip()[:24],
                "note_text": str(meta.get("note_text") or "").strip()[:280],
                "place_name": str(meta.get("place_name") or "地图坐标点").strip()[:64],
                "lat": lat,
                "lon": lon,
                "gcj_lat": glat,
                "gcj_lon": glon,
                "loc_source": str(meta.get("loc_source") or "gnss_live"),
                "temp_c": round(float(meta["temp_c"]), 1) if meta.get("temp_c") is not None else 24.5,
                "humi_pct": round(float(meta["humi_pct"]), 1) if meta.get("humi_pct") is not None else 50.0,
                "light_v": round(float(meta["light_v"]), 2) if meta.get("light_v") is not None else 1.12,
                "light_lux": int(meta.get("light_lux") or 380),
                "light_label": str(meta.get("light_label") or "明亮自然光"),
                "audio_filename": fname,
                "audio_bytes": len(wav_bytes),
                "duration_s": duration_s,
                "sample_rate": sr,
                "waveform_json": json.dumps(waveform),
                "source_device": str(meta.get("device_id") or meta.get("source_device") or "web_studio"),
                "play_count": int(meta.get("play_count") or 0),
                "is_demo": 1 if is_demo else 0,
                "backfilled": 1 if meta.get("backfilled") else 0,
                "created_at": created_at,
                "ts": ts,
            }

            self._conn.execute(
                """
                INSERT OR REPLACE INTO capsules (
                    capsule_id, title, author, scene_tag, note_text, place_name,
                    lat, lon, gcj_lat, gcj_lon, loc_source,
                    temp_c, humi_pct, light_v, light_lux, light_label,
                    audio_filename, audio_bytes, duration_s, sample_rate, waveform_json,
                    source_device, play_count, is_demo, backfilled, created_at, ts
                ) VALUES (
                    :capsule_id, :title, :author, :scene_tag, :note_text, :place_name,
                    :lat, :lon, :gcj_lat, :gcj_lon, :loc_source,
                    :temp_c, :humi_pct, :light_v, :light_lux, :light_label,
                    :audio_filename, :audio_bytes, :duration_s, :sample_rate, :waveform_json,
                    :source_device, :play_count, :is_demo, :backfilled, :created_at, :ts
                )
                """,
                row,
            )
            self._conn.commit()
            return self.get_capsule(cid)

    def _row_to_capsule(self, r):
        if r is None:
            return None
        d = dict(r)
        try:
            d["waveform"] = json.loads(d.pop("waveform_json") or "[]")
        except Exception:
            d["waveform"] = []
        d["is_demo"] = bool(d.get("is_demo"))
        d["backfilled"] = bool(d.get("backfilled"))
        d["audio_url"] = f"api/capsules/{d['capsule_id']}/audio.wav"
        d["amap_url"] = sb_geo.build_amap_url(d["lat"], d["lon"], label=d["capsule_id"])
        return d

    def get_capsule(self, capsule_id):
        with self._lock:
            row = self._conn.execute("SELECT * FROM capsules WHERE capsule_id = ?", (str(capsule_id),)).fetchone()
            return self._row_to_capsule(row)

    def get_capsule_audio_path(self, capsule_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT audio_filename FROM capsules WHERE capsule_id = ?", (str(capsule_id),)
            ).fetchone()
            if not row:
                return None
            p = os.path.join(self.audio_dir, row["audio_filename"])
            return p if os.path.isfile(p) else None

    def list_capsules(self, limit=120):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM capsules ORDER BY is_demo ASC, ts DESC LIMIT ?", (int(limit),)
            ).fetchall()
            return [self._row_to_capsule(r) for r in rows]

    def delete_capsule(self, capsule_id, allow_demo=False):
        with self._lock:
            row = self._conn.execute("SELECT * FROM capsules WHERE capsule_id = ?", (str(capsule_id),)).fetchone()
            if not row:
                return False, "not_found"
            if row["is_demo"] and not allow_demo:
                return False, "demo_protected"
            fpath = os.path.join(self.audio_dir, row["audio_filename"])
            self._conn.execute("DELETE FROM capsules WHERE capsule_id = ?", (str(capsule_id),))
            self._conn.commit()
            try:
                if os.path.isfile(fpath):
                    os.remove(fpath)
            except Exception:
                pass
            return True, "deleted"

    def query_nearby(self, lat, lon, radius_m=500.0, limit=12):
        caps = self.list_capsules(limit=200)
        out = []
        r_lim = float(radius_m)
        for c in caps:
            dist = sb_geo.haversine_m(lat, lon, c["lat"], c["lon"])
            if dist <= r_lim:
                brng = sb_geo.compute_bearing_deg(lat, lon, c["lat"], c["lon"])
                dir_cn, dir_en = sb_geo.bearing_to_compass(brng)
                out.append(
                    {
                        "capsule_id": c["capsule_id"],
                        "title": c["title"],
                        "author": c["author"],
                        "scene_tag": c["scene_tag"],
                        "lat": c["lat"],
                        "lon": c["lon"],
                        "temp_c": c["temp_c"],
                        "humi_pct": c["humi_pct"],
                        "light_label": c["light_label"],
                        "duration_s": c["duration_s"],
                        "audio_bytes": c["audio_bytes"],
                        "created_at": c["created_at"],
                        "dist_m": dist,
                        "bearing_deg": brng,
                        "dir_cn": dir_cn,
                        "dir_en": dir_en,
                    }
                )
        out.sort(key=lambda x: x["dist_m"])
        return out[: int(limit)]

    def record_unlock(self, capsule_id, device_id="web_visitor", dist_m=0.0, method="web_listen", audio_bytes=0):
        with self._lock:
            cap = self.get_capsule(capsule_id)
            title = cap["title"] if cap else str(capsule_id)
            ab = int(audio_bytes or (cap["audio_bytes"] if cap else 0))
            ts = _now_ts()
            self._conn.execute(
                "UPDATE capsules SET play_count = play_count + 1 WHERE capsule_id = ?", (str(capsule_id),)
            )
            self._conn.execute(
                """
                INSERT INTO unlock_logs (capsule_id, capsule_title, device_id, dist_m, method, audio_bytes, created_at, ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (str(capsule_id), title, str(device_id), round(float(dist_m or 0.0), 1), str(method), ab, _fmt_local_dt(ts), ts),
            )
            self._conn.commit()
            return self.get_capsule(capsule_id)

    def upsert_device_state(self, device_id, data, is_demo=False):
        with self._lock:
            cur = self._conn.execute("SELECT * FROM devices WHERE device_id = ?", (str(device_id),)).fetchone()
            prev = dict(cur) if cur else {}
            ts = int(data.get("ts") or _now_ts())
            lat = data.get("lat") if data.get("lat") is not None else prev.get("lat")
            lon = data.get("lon") if data.get("lon") is not None else prev.get("lon")
            if lat is not None and lon is not None:
                glat, glon = sb_geo.wgs84_to_gcj02(float(lat), float(lon))
            else:
                glat, glon = prev.get("gcj_lat"), prev.get("gcj_lon")

            radar_targets = data.get("radar_targets")
            if radar_targets is None and prev.get("radar_targets_json"):
                rt_json = prev["radar_targets_json"]
            else:
                rt_json = json.dumps(radar_targets or [], ensure_ascii=False)

            rec = {
                "device_id": str(device_id),
                "device_name": str(data.get("device_name") or prev.get("device_name") or device_id),
                "author_name": str(data.get("author_name") or prev.get("author_name") or "旅人"),
                "is_demo": 1 if (is_demo or prev.get("is_demo")) else 0,
                "fsm_state": str(data.get("fsm_state") or prev.get("fsm_state") or "EXPLORING"),
                "note": str(data.get("note") if data.get("note") is not None else (prev.get("note") or "")),
                "lat": float(lat) if lat is not None else None,
                "lon": float(lon) if lon is not None else None,
                "gcj_lat": glat,
                "gcj_lon": glon,
                "loc_source": str(data.get("loc_source") or prev.get("loc_source") or "gnss_live"),
                "satellites": int(data.get("satellites") if data.get("satellites") is not None else (prev.get("satellites") or 0)),
                "temp_c": data.get("temp_c") if data.get("temp_c") is not None else prev.get("temp_c"),
                "humi_pct": data.get("humi_pct") if data.get("humi_pct") is not None else prev.get("humi_pct"),
                "light_v": data.get("light_v") if data.get("light_v") is not None else prev.get("light_v"),
                "light_lux": data.get("light_lux") if data.get("light_lux") is not None else prev.get("light_lux"),
                "light_label": str(data.get("light_label") or prev.get("light_label") or "明亮自然光"),
                "fence_radius_m": float(data.get("fence_radius_m") or prev.get("fence_radius_m") or 50.0),
                "radar_range_m": float(data.get("radar_range_m") or prev.get("radar_range_m") or 500.0),
                "auto_play_in_fence": 1 if data.get("auto_play_in_fence", prev.get("auto_play_in_fence", 1)) else 0,
                "in_fence": 1 if data.get("in_fence", prev.get("in_fence", 0)) else 0,
                "nearest_capsule_id": data.get("nearest_capsule_id") if "nearest_capsule_id" in data else prev.get("nearest_capsule_id"),
                "nearest_title": data.get("nearest_title") if "nearest_title" in data else prev.get("nearest_title"),
                "nearest_dist_m": data.get("nearest_dist_m") if "nearest_dist_m" in data else prev.get("nearest_dist_m"),
                "nearest_bearing_deg": data.get("nearest_bearing_deg") if "nearest_bearing_deg" in data else prev.get("nearest_bearing_deg"),
                "nearest_dir_cn": data.get("nearest_dir_cn") if "nearest_dir_cn" in data else prev.get("nearest_dir_cn"),
                "nearby_count": int(data.get("nearby_count") if data.get("nearby_count") is not None else (prev.get("nearby_count") or 0)),
                "radar_targets_json": rt_json,
                "active_capsule_id": data.get("active_capsule_id") if "active_capsule_id" in data else prev.get("active_capsule_id"),
                "pending_offline_count": int(data.get("pending_offline_count") if data.get("pending_offline_count") is not None else (prev.get("pending_offline_count") or 0)),
                "media": str(data.get("media") or prev.get("media") or "UFS"),
                "media_free_bytes": int(data.get("media_free_bytes") if data.get("media_free_bytes") is not None else (prev.get("media_free_bytes") or 0)),
                "mem_free_bytes": int(data.get("mem_free_bytes") if data.get("mem_free_bytes") is not None else (prev.get("mem_free_bytes") or 0)),
                "net_online": 1 if data.get("net_online", prev.get("net_online", 1)) else 0,
                "mqtt_online": 1 if data.get("mqtt_online", prev.get("mqtt_online", 1)) else 0,
                "active_broker": str(data.get("active_broker") or prev.get("active_broker") or ""),
                "ip_addr": str(data.get("ip_addr") or prev.get("ip_addr") or ""),
                "rsrp": data.get("rsrp") if data.get("rsrp") is not None else prev.get("rsrp"),
                "csq": data.get("csq") if data.get("csq") is not None else prev.get("csq"),
                "sinr": data.get("sinr") if data.get("sinr") is not None else prev.get("sinr"),
                "audio_available": 1 if data.get("audio_available", prev.get("audio_available", 1)) else 0,
                "lcd_available": 1 if data.get("lcd_available", prev.get("lcd_available", 1)) else 0,
                "speaker_volume": int(data.get("speaker_volume") or prev.get("speaker_volume") or 4),
                "record_max_s": float(data.get("record_max_s") or prev.get("record_max_s") or 8.0),
                "fw_version": str(data.get("fw_version") or prev.get("fw_version") or "1.0.0"),
                "last_seen_ts": _now_ts(),
                "raw_json": json.dumps(data, ensure_ascii=False),
            }
            self._conn.execute(
                """
                INSERT OR REPLACE INTO devices (
                    device_id, device_name, author_name, is_demo, fsm_state, note,
                    lat, lon, gcj_lat, gcj_lon, loc_source, satellites,
                    temp_c, humi_pct, light_v, light_lux, light_label,
                    fence_radius_m, radar_range_m, auto_play_in_fence, in_fence,
                    nearest_capsule_id, nearest_title, nearest_dist_m, nearest_bearing_deg, nearest_dir_cn,
                    nearby_count, radar_targets_json, active_capsule_id, pending_offline_count,
                    media, media_free_bytes, mem_free_bytes, net_online, mqtt_online,
                    active_broker, ip_addr, rsrp, csq, sinr,
                    audio_available, lcd_available, speaker_volume, record_max_s,
                    fw_version, last_seen_ts, raw_json
                ) VALUES (
                    :device_id, :device_name, :author_name, :is_demo, :fsm_state, :note,
                    :lat, :lon, :gcj_lat, :gcj_lon, :loc_source, :satellites,
                    :temp_c, :humi_pct, :light_v, :light_lux, :light_label,
                    :fence_radius_m, :radar_range_m, :auto_play_in_fence, :in_fence,
                    :nearest_capsule_id, :nearest_title, :nearest_dist_m, :nearest_bearing_deg, :nearest_dir_cn,
                    :nearby_count, :radar_targets_json, :active_capsule_id, :pending_offline_count,
                    :media, :media_free_bytes, :mem_free_bytes, :net_online, :mqtt_online,
                    :active_broker, :ip_addr, :rsrp, :csq, :sinr,
                    :audio_available, :lcd_available, :speaker_volume, :record_max_s,
                    :fw_version, :last_seen_ts, :raw_json
                )
                """,
                rec,
            )
            self._conn.commit()
            return self.get_device(device_id)

    def _row_to_device(self, r):
        if r is None:
            return None
        d = dict(r)
        try:
            d["radar_targets"] = json.loads(d.pop("radar_targets_json") or "[]")
        except Exception:
            d["radar_targets"] = []
        d.pop("raw_json", None)
        d["is_demo"] = bool(d.get("is_demo"))
        d["auto_play_in_fence"] = bool(d.get("auto_play_in_fence"))
        d["in_fence"] = bool(d.get("in_fence"))
        d["net_online"] = bool(d.get("net_online"))
        d["mqtt_online"] = bool(d.get("mqtt_online"))
        d["audio_available"] = bool(d.get("audio_available"))
        d["lcd_available"] = bool(d.get("lcd_available"))
        age = max(0, _now_ts() - int(d.get("last_seen_ts") or 0))
        d["last_seen_age_s"] = age
        d["online"] = True if d["is_demo"] else (age <= 90)
        return d

    def get_device(self, device_id):
        with self._lock:
            row = self._conn.execute("SELECT * FROM devices WHERE device_id = ?", (str(device_id),)).fetchone()
            return self._row_to_device(row)

    def list_devices(self):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM devices ORDER BY is_demo ASC, last_seen_ts DESC").fetchall()
            return [self._row_to_device(r) for r in rows]

    def record_event(self, device_id, kind, summary, payload=None):
        with self._lock:
            ts = _now_ts()
            self._conn.execute(
                "INSERT INTO events (device_id, kind, summary, payload_json, created_at, ts) VALUES (?, ?, ?, ?, ?, ?)",
                (str(device_id), str(kind), str(summary), json.dumps(payload or {}, ensure_ascii=False), _fmt_local_dt(ts), ts),
            )
            self._conn.commit()

    def record_command(self, device_id, action, payload, delivered_brokers=""):
        with self._lock:
            ts = _now_ts()
            self._conn.execute(
                "INSERT INTO commands (device_id, action, payload_json, delivered_brokers, created_at, ts) VALUES (?, ?, ?, ?, ?, ?)",
                (str(device_id), str(action), json.dumps(payload or {}, ensure_ascii=False), str(delivered_brokers), _fmt_local_dt(ts), ts),
            )
            self._conn.commit()

    def list_unlock_logs(self, limit=40):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM unlock_logs ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
            return [dict(r) for r in rows]

    def list_events(self, limit=50):
        with self._lock:
            rows = self._conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    d["payload"] = json.loads(d.pop("payload_json") or "{}")
                except Exception:
                    d["payload"] = {}
                out.append(d)
            return out

    def seed_demo_capsules(self):
        """幂等初始化 5 枚文旅/校园/骑行/夜话实景漂流瓶（全部含真实可播 8kHz WAV 音频）。"""
        seeds = [
            {
                "capsule_id": "cap_demo_morning",
                "title": "祖冲之路·晨光第一班车",
                "author": "早起骑行侠",
                "scene_tag": "文旅打卡",
                "place_name": "张江科学城·祖冲之路绿道口",
                "note_text": "早上七点半经过这排梧桐树，风里带点微凉的草木香。把这段晨光风铃留给下一位路过的人。",
                "lat": 31.204680,
                "lon": 121.587740,
                "temp_c": 16.4,
                "humi_pct": 58.0,
                "light_v": 0.72,
                "light_lux": 680,
                "light_label": "晴朗强日光",
                "created_at": "2026-12-08 07:36:12",
                "ts": 1796686572,
                "motif": "morning",
            },
            {
                "capsule_id": "cap_demo_campus",
                "title": "银杏大道·毕业季慢走留言",
                "author": "电子系林同学",
                "scene_tag": "校园时光",
                "place_name": "科苑路林荫步道",
                "note_text": "刚在实验室焊完最后一块板子，走到银杏叶落满地的路灯下录下这一段。希望未来的学弟学妹调试一遍过。",
                "lat": 31.205420,
                "lon": 121.588950,
                "temp_c": 19.2,
                "humi_pct": 46.5,
                "light_v": 1.38,
                "light_lux": 240,
                "light_label": "林荫柔和光",
                "created_at": "2026-12-09 15:18:40",
                "ts": 1796800720,
                "motif": "campus",
            },
            {
                "capsule_id": "cap_demo_cycling",
                "title": "川杨河夜骑·第 18 公里补给点",
                "author": "破风小队阿哲",
                "scene_tag": "骑行路书",
                "place_name": "川杨河北岸骑行栈道",
                "note_text": "前边上桥有一段小逆风，把变速降两挡稳住踏频，过了弯道就能看见河面整排倒影，祝夜骑平安。",
                "lat": 31.203680,
                "lon": 121.589820,
                "temp_c": 13.8,
                "humi_pct": 67.2,
                "light_v": 2.68,
                "light_lux": 12,
                "light_label": "夜色星光",
                "created_at": "2026-12-09 20:44:05",
                "ts": 1796820245,
                "motif": "cycling",
            },
            {
                "capsule_id": "cap_demo_sunset",
                "title": "艺术馆东广场·落日钢琴声",
                "author": "漫步收集者苏苏",
                "scene_tag": "文旅打卡",
                "place_name": "张江艺术广场东侧台阶",
                "note_text": "下午五点一刻，夕阳刚好把玻璃幕墙染成琥珀色。站在这里听十秒钟风声，今天所有焦躁都能慢下来。",
                "lat": 31.205950,
                "lon": 121.586320,
                "temp_c": 21.6,
                "humi_pct": 42.0,
                "light_v": 2.12,
                "light_lux": 62,
                "light_label": "暮色黄昏光",
                "created_at": "2026-12-10 17:15:28",
                "ts": 1796894128,
                "motif": "sunset",
            },
            {
                "capsule_id": "cap_demo_rain",
                "title": "地铁南口长椅·小雨夜话",
                "author": "归途旅人阿明",
                "scene_tag": "城市夜话",
                "place_name": "张江高科站南侧雨廊",
                "note_text": "下着细雨的晚上忘带伞，躲在廊檐下听雨滴打在铝棚上。如果你也在避雨，不妨在这里留下你的声音。",
                "lat": 31.203120,
                "lon": 121.586480,
                "temp_c": 11.4,
                "humi_pct": 84.5,
                "light_v": 2.86,
                "light_lux": 6,
                "light_label": "夜色星光",
                "created_at": "2026-12-10 21:08:51",
                "ts": 1796908131,
                "motif": "rain",
            },
        ]

        created = 0
        for s in seeds:
            if self.get_capsule(s["capsule_id"]) is not None and self.get_capsule_audio_path(s["capsule_id"]):
                continue
            wav_b, _, _, _ = synthesize_soundscape_wav(s["motif"], duration_s=4.2)
            self.create_capsule(
                {**s, "source_device": "seed_curator", "loc_source": "gnss_live"},
                wav_b,
                is_demo=True,
                fixed_id=s["capsule_id"],
                skip_normalize=True,
            )
            created += 1
        return created

    def export_capsules_csv(self):
        caps = self.list_capsules(limit=500)
        buf = io.StringIO()
        buf.write("\ufeff")
        writer = csv.writer(buf)
        writer.writerow(
            [
                "capsule_id",
                "title",
                "author",
                "scene_tag",
                "place_name",
                "lat",
                "lon",
                "gcj_lat",
                "gcj_lon",
                "temp_c",
                "humi_pct",
                "light_label",
                "light_lux",
                "duration_s",
                "audio_bytes",
                "play_count",
                "source_device",
                "created_at",
                "note_text",
            ]
        )
        for c in caps:
            writer.writerow(
                [
                    c["capsule_id"],
                    c["title"],
                    c["author"],
                    c["scene_tag"],
                    c["place_name"],
                    c["lat"],
                    c["lon"],
                    c["gcj_lat"],
                    c["gcj_lon"],
                    c["temp_c"],
                    c["humi_pct"],
                    c["light_label"],
                    c["light_lux"],
                    c["duration_s"],
                    c["audio_bytes"],
                    c["play_count"],
                    c["source_device"],
                    c["created_at"],
                    c["note_text"],
                ]
            )
        return buf.getvalue()

    def stats_summary(self):
        with self._lock:
            c_row = self._conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(audio_bytes), 0) AS bytes, COALESCE(SUM(play_count), 0) AS plays FROM capsules"
            ).fetchone()
            u_cnt = self._conn.execute("SELECT COUNT(*) FROM unlock_logs").fetchone()[0]
            d_cnt = self._conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
            return {
                "capsules": int(c_row["cnt"]),
                "total_audio_bytes": int(c_row["bytes"]),
                "total_plays": int(c_row["plays"]),
                "unlock_events": int(u_cnt),
                "devices": int(d_cnt),
            }
