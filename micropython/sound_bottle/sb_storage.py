# sb_storage.py - 自适应音频与配置存储引擎（优先 SD: TF 卡，自动回退 EC200U 内部 UFS:，小配置存 /flash）

import json
import os
import struct


class _LocalMediaBackend:
    """CPython 单元测试与离线仿真器使用的本地文件系统后端。"""

    def __init__(self, base_dir):
        self.base_dir = base_dir.rstrip("/")
        self.media_name = "LOCAL"
        self.prefix = ""
        try:
            os.makedirs(self.base_dir, exist_ok=True)
        except Exception:
            pass

    def _p(self, path):
        clean = str(path).replace("SD:", "").replace("UFS:", "").replace("/", "_")
        return "%s/%s" % (self.base_dir, clean) if self.base_dir else clean

    def probe_sd(self):
        return False

    def free_bytes(self):
        return 10 * 1024 * 1024

    def file_size(self, path):
        try:
            return int(os.stat(self._p(path))[6])
        except Exception:
            return -1

    def open_read(self, path):
        return open(self._p(path), "rb")

    def open_write(self, path):
        return open(self._p(path), "wb")

    def open_append(self, path):
        return open(self._p(path), "ab")

    def read_bytes(self, path, max_bytes=None):
        try:
            with open(self._p(path), "rb") as f:
                return f.read() if max_bytes is None else f.read(max_bytes)
        except Exception:
            return None

    def write_bytes(self, path, data):
        raw = data.encode("utf-8") if isinstance(data, str) else data
        with open(self._p(path), "wb") as f:
            f.write(raw)
        if hasattr(os, "sync"):
            try:
                os.sync()
            except Exception:
                pass

    def remove(self, path):
        try:
            os.remove(self._p(path))
        except Exception:
            pass


class _QuectelMediaBackend:
    """EC200U 模组侧 quectel.File 封装：自动探测 SD: 与 UFS:，所有读操作先 seek(0, SEEK_END)+tell()。"""

    def __init__(self, file_cls):
        self._File = file_cls
        self.media_name = "UFS"
        self.prefix = "UFS:"
        if self.probe_sd():
            self.media_name = "SD"
            self.prefix = "SD:"

    def probe_sd(self):
        try:
            st = self._File.statvfs("SD")
            if isinstance(st, (tuple, list)) and len(st) >= 2 and int(st[0]) > 0:
                return True
        except Exception:
            pass
        return False

    def free_bytes(self):
        try:
            drv = "SD" if self.media_name == "SD" else "UFS"
            st = self._File.statvfs(drv)
            if isinstance(st, (tuple, list)) and len(st) >= 2:
                return int(st[1])
        except Exception:
            pass
        return -1

    def file_size(self, path):
        f = None
        try:
            f = self._File.open(path, "r")
            f.seek(0, self._File.SEEK_END)
            return int(f.tell())
        except Exception:
            return -1
        finally:
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass

    def open_read(self, path):
        return self._File.open(path, "r")

    def open_write(self, path):
        self.remove(path)
        return self._File.open(path, "w")

    def open_append(self, path):
        f = self._File.open(path, "a")
        f.seek(0, self._File.SEEK_END)
        return f

    def read_bytes(self, path, max_bytes=None):
        f = None
        try:
            f = self._File.open(path, "r")
            f.seek(0, self._File.SEEK_END)
            sz = int(f.tell())
            if sz <= 0:
                return b""
            if max_bytes is not None and sz > max_bytes:
                sz = int(max_bytes)
            f.seek(0, self._File.SEEK_SET)
            buf = bytearray()
            rem = sz
            while rem > 0:
                chunk = f.read(min(1024, rem))
                if not chunk:
                    break
                buf.extend(chunk)
                rem -= len(chunk)
            return bytes(buf)
        except Exception:
            return None
        finally:
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass

    def write_bytes(self, path, data):
        raw = data.encode("utf-8") if isinstance(data, str) else data
        self.remove(path)
        f = self._File.open(path, "w")
        try:
            off = 0
            n = len(raw)
            while off < n:
                f.write(raw[off : off + 2048])
                off += 2048
        finally:
            f.close()

    def remove(self, path):
        try:
            self._File.remove(path)
        except Exception:
            pass


def inspect_wav_header(hdr_bytes, total_size=0):
    """解析标准 RIFF/PCM WAV 头部并返回采样率、声道、位深与时长估算。"""
    if not hdr_bytes or len(hdr_bytes) < 44:
        return {"valid": False, "sample_rate": 8000, "channels": 1, "bits": 16, "duration_s": 0.0}
    if hdr_bytes[:4] != b"RIFF" or hdr_bytes[8:12] != b"WAVE":
        return {"valid": False, "sample_rate": 8000, "channels": 1, "bits": 16, "duration_s": 0.0}
    try:
        audio_fmt, channels, sample_rate, byte_rate, block_align, bits = struct.unpack("<HHIIHH", hdr_bytes[20:36])
        data_bytes = max(0, int(total_size) - 44) if total_size > 44 else 0
        if byte_rate <= 0:
            byte_rate = max(1, sample_rate * channels * (bits // 8))
        dur = round(float(data_bytes) / float(byte_rate), 2) if data_bytes > 0 else 0.0
        return {
            "valid": audio_fmt == 1 and sample_rate > 0,
            "sample_rate": sample_rate,
            "channels": channels,
            "bits": bits,
            "byte_rate": byte_rate,
            "duration_s": dur,
        }
    except Exception:
        return {"valid": False, "sample_rate": 8000, "channels": 1, "bits": 16, "duration_s": 0.0}


class SoundBottleStorage:
    """
    管理音频录制/播放缓存路径（SD: 或 UFS:）以及 STM32 /flash 配置文件、离线胶囊补传队列。
    """

    def __init__(self, file_cls=None, flash_dir="/flash", media_dir=None):
        self._flash = _LocalMediaBackend(flash_dir)
        self._media = None
        if file_cls is not None:
            self._media = _QuectelMediaBackend(file_cls)
        elif media_dir is not None:
            self._media = _LocalMediaBackend(media_dir)
        else:
            try:
                from quectel import File
                self._media = _QuectelMediaBackend(File)
            except Exception:
                self._media = _LocalMediaBackend(flash_dir)

        self.media_name = self._media.media_name
        self.prefix = self._media.prefix
        self.rec_wav_path = self.prefix + "sb_rec.wav"
        self.play_wav_path = self.prefix + "sb_p0.wav"
        self.offline_wav_path = self.prefix + "sb_pend.wav"
        self._play_slot = 0
        self._pending_count = len(self.load_pending_capsules())

    def next_play_wav_path(self):
        """轮换 4 个播放槽位，规避异常断电后 EC200U 模组侧残留文件句柄锁。"""
        old = self.play_wav_path
        self._play_slot = (self._play_slot + 1) % 4
        self.play_wav_path = self.prefix + ("sb_p%d.wav" % self._play_slot)
        self.remove_media(old)
        return self.play_wav_path

    def write_media_chunk(self, path, data, append=False):
        f = self._media.open_append(path) if append else self._media.open_write(path)
        try:
            off = 0
            n = len(data)
            while off < n:
                f.write(bytes(data[off : off + 2048]))
                off += 2048
        finally:
            f.close()

    def media_free_bytes(self):
        return self._media.free_bytes()

    def wav_size(self, path):
        return self._media.file_size(path)

    def open_media_read(self, path):
        return self._media.open_read(path)

    def open_media_write(self, path):
        return self._media.open_write(path)

    def remove_media(self, path):
        self._media.remove(path)

    def inspect_wav(self, path):
        sz = self._media.file_size(path)
        if sz <= 44:
            return {"valid": False, "size": max(0, sz), "duration_s": 0.0, "sample_rate": 8000}
        hdr = self._media.read_bytes(path, 64)
        info = inspect_wav_header(hdr, sz)
        info["size"] = sz
        return info

    def copy_media(self, src_path, dst_path):
        sz = self._media.file_size(src_path)
        if sz <= 0:
            return False
        fr = None
        fw = None
        try:
            fr = self._media.open_read(src_path)
            fw = self._media.open_write(dst_path)
            rem = sz
            while rem > 0:
                chunk = fr.read(min(2048, rem))
                if not chunk:
                    break
                fw.write(chunk)
                rem -= len(chunk)
            return True
        except Exception:
            return False
        finally:
            for h in (fr, fw):
                if h is not None:
                    try:
                        h.close()
                    except Exception:
                        pass

    def _read_json(self, name, default=None):
        raw = self._flash.read_bytes(name)
        if not raw:
            return default
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return default

    def _write_json(self, name, obj):
        try:
            self._flash.write_bytes(name, json.dumps(obj))
            return True
        except Exception:
            return False

    def load_config(self):
        d = self._read_json("sb_cfg.json", {})
        return d if isinstance(d, dict) else {}

    def save_config(self, cfg):
        return self._write_json("sb_cfg.json", cfg)

    def load_last_location(self):
        d = self._read_json("sb_loc.json", None)
        return d if isinstance(d, dict) else None

    def save_last_location(self, loc):
        return self._write_json("sb_loc.json", loc)

    def load_pending_capsules(self):
        d = self._read_json("sb_pend.json", [])
        return d if isinstance(d, list) else []

    def pending_count(self):
        return self._pending_count

    def save_pending_capsule(self, meta, src_wav_path):
        """断网时把最新录音与元数据保存在离线槽位，联网后自动补传上云。"""
        ok = True
        if src_wav_path != self.offline_wav_path:
            ok = self.copy_media(src_wav_path, self.offline_wav_path)
        if not ok:
            return False
        item = dict(meta)
        item["wav_path"] = self.offline_wav_path
        item["backfilled"] = True
        items = [item]
        self._write_json("sb_pend.json", items)
        self._pending_count = len(items)
        return True

    def clear_pending_capsules(self):
        self._write_json("sb_pend.json", [])
        self._media.remove(self.offline_wav_path)
        self._pending_count = 0
