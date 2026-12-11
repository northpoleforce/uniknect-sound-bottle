# sb_comms.py - GNSS/LBS/室内漫步虚拟坐标定位 + 4G HTTPS 分块音频收发 + 双 Broker 非阻塞 MQTT

import gc
import json
import sys
import sb_clock
import sb_geo

try:
    import ubinascii as binascii
except ImportError:
    import binascii

try:
    import usocket as socket
except ImportError:
    import socket

try:
    import ssl
except ImportError:
    try:
        import ussl as ssl
    except ImportError:
        ssl = None


def _b64_utf8_json(obj):
    raw = json.dumps(obj).encode("utf-8")
    enc = binascii.b2a_base64(raw)
    if isinstance(enc, bytes):
        enc = enc.decode("ascii")
    return enc.replace("\r", "").replace("\n", "").strip()


def _write_all(sock, data):
    mv = memoryview(data)
    total = len(mv)
    sent = 0
    while sent < total:
        n = sock.write(mv[sent:]) if hasattr(sock, "write") else sock.send(mv[sent:])
        if n is None or n <= 0:
            raise OSError("socket write interrupted")
        sent += n


def _recv_some(sock, max_len):
    if hasattr(sock, "read"):
        return sock.read(max_len)
    return sock.recv(max_len)


def _read_http_headers(sock):
    """逐块读入直到 \\r\\n\\r\\n，返回 (status_code, headers_dict, leftover_body_bytes)。"""
    buf = bytearray()
    while len(buf) < 8192:
        chunk = _recv_some(sock, 512)
        if not chunk:
            break
        buf.extend(chunk)
        idx = buf.find(b"\r\n\r\n")
        if idx >= 0:
            raw_hdr = bytes(buf[:idx]).decode("latin-1")
            leftover = bytes(buf[idx + 4 :])
            lines = raw_hdr.split("\r\n")
            status = 0
            if lines:
                parts = lines[0].split(" ")
                if len(parts) >= 2:
                    try:
                        status = int(parts[1])
                    except Exception:
                        status = 0
            hdrs = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    hdrs[k.strip().lower()] = v.strip()
            return status, hdrs, leftover
    return 0, {}, b""


def _read_body_bytes(sock, hdrs, leftover, max_bytes=65536):
    cl = hdrs.get("content-length")
    if cl is not None:
        want = min(max_bytes, max(0, int(cl)))
        buf = bytearray(leftover[:want])
        while len(buf) < want:
            chunk = _recv_some(sock, min(2048, want - len(buf)))
            if not chunk:
                break
            buf.extend(chunk)
        return bytes(buf)

    te = hdrs.get("transfer-encoding", "").lower()
    if "chunked" in te:
        raw = bytearray(leftover)
        out = bytearray()
        while len(out) < max_bytes:
            while b"\r\n" not in raw:
                c = _recv_some(sock, 1024)
                if not c:
                    return bytes(out)
                raw.extend(c)
            pos = raw.find(b"\r\n")
            sz_line = bytes(raw[:pos]).decode("ascii", "ignore").split(";", 1)[0].strip()
            del raw[: pos + 2]
            try:
                csz = int(sz_line, 16)
            except Exception:
                break
            if csz <= 0:
                break
            while len(raw) < csz + 2:
                c = _recv_some(sock, min(2048, csz + 2 - len(raw)))
                if not c:
                    break
                raw.extend(c)
            out.extend(raw[:csz])
            del raw[: csz + 2]
        return bytes(out)

    buf = bytearray(leftover[:max_bytes])
    while len(buf) < max_bytes:
        chunk = _recv_some(sock, min(2048, max_bytes - len(buf)))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


class SoundHttpClient:
    """
    面向 STM32 有限内存的 4G HTTPS/HTTP 分块流式音频客户端：
    - 上传录音 WAV：先 seek(0, SEEK_END)+tell() 获精确字节数，再以 2KB 分块写入 TLS Socket，杜绝 OOM；
    - 下载胶囊 WAV：以 2KB 分块直接流式落盘至 UFS:/SD:，支持 Content-Length 与 chunked 两种响应；
    - 拉取附近 500m 胶囊索引 JSON。
    """

    def __init__(self, cfg, socket_factory=None):
        self.cfg = cfg
        self._socket_factory = socket_factory
        self._ssl_ctx = None

    def _open_conn(self, timeout=15):
        host = str(self.cfg.get("cloud_host", "203-0-113-10.sslip.io"))
        port = int(self.cfg.get("cloud_port", 443))
        use_tls = bool(self.cfg.get("cloud_tls", True))
        # 固件的 server_hostname 是否执行证书主机名校验尚无证据。
        # 在确认之前，不允许设备发送云端数据，包括明文 HTTP。
        if getattr(sys.implementation, "name", "") != "cpython":
            raise RuntimeError("device HTTP(S) disabled: TLS hostname verification unverified")
        if not use_tls and host != "127.0.0.1":
            raise RuntimeError("plaintext HTTP is restricted to local simulation")
        if use_tls and self._socket_factory is not None:
            raise RuntimeError("custom socket factory cannot establish verified TLS")
        if self._socket_factory is not None:
            return self._socket_factory(host, port, use_tls, timeout), host
        if use_tls:
            if ssl is None or not hasattr(ssl, "create_default_context"):
                raise RuntimeError("verified TLS unavailable")
            if self._ssl_ctx is None:
                ctx = ssl.create_default_context()
                if ctx.verify_mode != ssl.CERT_REQUIRED or not ctx.check_hostname:
                    raise RuntimeError("verified TLS unavailable")
                self._ssl_ctx = ctx
        gc.collect()
        addr = socket.getaddrinfo(host, port)[0][-1]
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(s, "settimeout"):
                s.settimeout(timeout)
            s.connect(addr)
            if use_tls:
                return self._ssl_ctx.wrap_socket(s, server_hostname=host), host
            return s, host
        except Exception:
            try:
                s.close()
            except Exception:
                pass
            raise

    def _base_path(self):
        bp = str(self.cfg.get("cloud_base_path", "/bottle") or "").rstrip("/")
        return bp

    def fetch_nearby_capsules(self, lat, lon, radius_m=500.0):
        gc.collect()
        sock = None
        try:
            sock, host = self._open_conn(timeout=12)
            path = "%s/api/capsules/nearby?lat=%.6f&lon=%.6f&radius_m=%.0f" % (
                self._base_path(), float(lat), float(lon), float(radius_m)
            )
            req = (
                "GET %s HTTP/1.1\r\n"
                "Host: %s\r\n"
                "Accept: application/json\r\n"
                "Connection: close\r\n\r\n" % (path, host)
            ).encode("ascii")
            _write_all(sock, req)
            status, hdrs, leftover = _read_http_headers(sock)
            if status != 200:
                return False, "http_%d" % status
            body = _read_body_bytes(sock, hdrs, leftover, max_bytes=32768)
            data = json.loads(body.decode("utf-8"))
            return True, data.get("capsules", [])
        except Exception as e:
            return False, str(e)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            gc.collect()

    def upload_capsule_wav(self, storage, meta, wav_path):
        """流式 2KB 分块上传真实 MIC1 WAV 录音与时空环境元数据。"""
        gc.collect()
        sz = storage.wav_size(wav_path)
        if sz <= 44:
            return False, {"error": "empty_wav", "size": sz}

        sock = None
        f = None
        try:
            sock, host = self._open_conn(timeout=25)
            path = "%s/api/capsules/upload" % self._base_path()
            meta_b64 = _b64_utf8_json(meta)
            hdr = (
                "POST %s HTTP/1.1\r\n"
                "Host: %s\r\n"
                "Content-Type: audio/wav\r\n"
                "Content-Length: %d\r\n"
                "X-Capsule-Meta: %s\r\n"
                "Connection: close\r\n\r\n" % (path, host, sz, meta_b64)
            ).encode("ascii")
            _write_all(sock, hdr)

            f = storage.open_media_read(wav_path)
            rem = sz
            sent_bytes = 0
            while rem > 0:
                chunk = f.read(min(2048, rem))
                if not chunk:
                    break
                _write_all(sock, chunk)
                rem -= len(chunk)
                sent_bytes += len(chunk)
            f.close()
            f = None

            status, hdrs, leftover = _read_http_headers(sock)
            body = _read_body_bytes(sock, hdrs, leftover, max_bytes=8192)
            try:
                parsed = json.loads(body.decode("utf-8"))
            except Exception:
                parsed = {"raw": body[:160].decode("utf-8", "ignore")}
            if status in (200, 201):
                parsed["uploaded_bytes"] = sent_bytes
                return True, parsed
            parsed["http_status"] = status
            return False, parsed
        except Exception as e:
            return False, {"error": str(e)}
        finally:
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            gc.collect()

    def download_capsule_wav(self, storage, capsule_id, dst_path, range_chunk_bytes=8192):
        """
        单次 TLS 握手 + HTTP/1.1 Keep-Alive + 8KB Range 半双工分段下载（兼顾零碎片与零串口 URC 冲突）：
        1. 整段 67KB~240KB 音频只做一次 mbedTLS 握手，彻底消除重复申请 18,594B 连续缓冲造成的 STM32 堆碎片；
        2. 每次精确请求 8KB Range，读满 Content-Length 后服务端完全静默，再以 <=2KB 小片追加落盘（append+SEEK_END），
           规避 EC200U 单路 USART6 AT 通道在 Socket 下行 URC 洪泛期间写 UFS 报 EIO；
        3. 若对端断开 Keep-Alive（如本地单次短连接），自动重连续传剩余字节。
        """
        gc.collect()
        path = "%s/api/capsules/%s/audio.wav" % (self._base_path(), str(capsule_id))
        chunk_cap = int(range_chunk_bytes)
        offset = 0
        total_bytes = None
        written = 0
        first_chunk = True
        sock = None
        host = ""

        try:
            for _ in range(40):
                if sock is None:
                    gc.collect()
                    sock, host = self._open_conn(timeout=20)

                end = offset + chunk_cap - 1
                req = (
                    "GET %s HTTP/1.1\r\n"
                    "Host: %s\r\n"
                    "Range: bytes=%d-%d\r\n"
                    "Connection: keep-alive\r\n\r\n" % (path, host, offset, end)
                ).encode("ascii")
                try:
                    _write_all(sock, req)
                    status, hdrs, leftover = _read_http_headers(sock)
                except Exception:
                    try:
                        sock.close()
                    except Exception:
                        pass
                    sock = None
                    gc.collect()
                    sock, host = self._open_conn(timeout=20)
                    _write_all(sock, req)
                    status, hdrs, leftover = _read_http_headers(sock)

                if status not in (200, 206):
                    return False, {"error": "http_%d" % status}

                cl_hdr = hdrs.get("content-length")
                want = int(cl_hdr) if cl_hdr is not None else chunk_cap
                pieces = []
                got = 0
                if leftover:
                    part = leftover[:want]
                    pieces.append(part)
                    got += len(part)
                while got < want:
                    c = _recv_some(sock, min(2048, want - got))
                    if not c:
                        break
                    pieces.append(c)
                    got += len(c)

                cr = hdrs.get("content-range", "")
                if "/" in cr:
                    try:
                        total_bytes = int(cr.rsplit("/", 1)[1].strip())
                    except Exception:
                        pass
                if total_bytes is None and hdrs.get("x-total-bytes"):
                    try:
                        total_bytes = int(hdrs["x-total-bytes"])
                    except Exception:
                        pass
                if status == 200:
                    total_bytes = got

                if hdrs.get("connection", "").lower() == "close" or got < want:
                    try:
                        sock.close()
                    except Exception:
                        pass
                    sock = None

                if got <= 0:
                    break

                # 当前 Range 已读满 Content-Length，对端静默无 URC，安全落盘
                f = storage._media.open_append(dst_path) if (not first_chunk) else storage._media.open_write(dst_path)
                try:
                    for p in pieces:
                        f.write(p)
                finally:
                    f.close()

                pieces = None
                written += got
                offset += got
                first_chunk = False
                gc.collect()

                if status == 200 or (total_bytes is not None and offset >= total_bytes):
                    break

            info = storage.inspect_wav(dst_path)
            if not info.get("valid") or written <= 44:
                return False, {"error": "invalid_wav", "bytes": written, "size": info.get("size", 0)}
            return True, {"bytes": written, "duration_s": info.get("duration_s", 0.0)}
        except Exception as e:
            return False, {"error": str(e)}
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            gc.collect()


class LocationEngine:
    """
    四级定位与室内寻宝演示坐标引擎：
    1. 室内演练/虚拟漫步坐标（当云端下发 walk_to 以便展会/室内测试 50m 围栏时优先）；
    2. GNSS 实时卫星定位；
    3. 最近一次有效 GNSS 缓存；
    4. LBS 辅助定位或默认初始坐标。
    """

    def __init__(self, storage, cfg, gnss_cls=None, lbs_cls=None):
        self.storage = storage
        self.cfg = cfg
        self._gnss_cls = gnss_cls
        self._lbs_cls = lbs_cls
        self._gnss = None
        self.gnss_started = False
        self.has_lbs = False
        self.virtual_pos = None
        self.cached = storage.load_last_location() or None

        if self._lbs_cls is not None:
            self.has_lbs = True
        else:
            try:
                from quectel import LBS
                self._lbs_cls = LBS
                self.has_lbs = True
            except Exception:
                self.has_lbs = False

    def start_gnss(self):
        if not self.cfg.get("enable_gnss", True):
            return False
        if self.gnss_started and self._gnss is not None:
            return True
        try:
            if self._gnss_cls is None:
                from quectel import GNSS
                self._gnss_cls = GNSS
            self._gnss = self._gnss_cls()
            self.gnss_started = bool(self._gnss.start())
            return self.gnss_started
        except Exception as e:
            print("[LOC] GNSS start skip:", e)
            self.gnss_started = False
            return False

    def set_virtual_position(self, lat, lon, label="漫步定位点"):
        glat, glon = sb_geo.wgs84_to_gcj02(lat, lon)
        self.virtual_pos = {
            "lat": round(float(lat), 6),
            "lon": round(float(lon), 6),
            "gcj_lat": glat,
            "gcj_lon": glon,
            "loc_source": "virtual_walk",
            "fix_mode": "DEMO_WALK",
            "satellites": 10,
            "speed_kmh": 4.2,
            "label": str(label),
            "ts": sb_clock.unix_now(),
        }
        return self.virtual_pos

    def clear_virtual_position(self):
        self.virtual_pos = None

    def poll_gnss_once(self):
        if not self.gnss_started or self._gnss is None:
            return None
        try:
            loc = self._gnss.get_location()
        except Exception:
            return None
        if not loc or loc.get("latitude") is None or loc.get("longitude") is None:
            return None
        lat = float(loc["latitude"])
        lon = float(loc["longitude"])
        if abs(lat) < 0.001 and abs(lon) < 0.001:
            return None
        dt = sb_geo.parse_gnss_datetime(loc.get("date", ""), loc.get("utc_time", ""))
        if dt is not None and not sb_clock.is_clock_valid():
            sb_clock.set_rtc_tuple(dt)
        glat, glon = sb_geo.wgs84_to_gcj02(lat, lon)
        rec = {
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "gcj_lat": glat,
            "gcj_lon": glon,
            "loc_source": "gnss_live",
            "fix_mode": str(loc.get("fix_mode", "3D")),
            "satellites": int(loc.get("satellites", 0) or 0),
            "speed_kmh": round(float(loc.get("speed_kmh", 0.0) or 0.0), 1),
            "ts": sb_clock.unix_now(),
        }
        self.cached = rec
        self.storage.save_last_location(rec)
        return rec

    def get_position(self):
        if self.virtual_pos is not None:
            return dict(self.virtual_pos)
        if self.cached and self.cached.get("lat") is not None:
            rec = dict(self.cached)
            age = max(0, sb_clock.unix_now() - int(rec.get("ts", sb_clock.unix_now())))
            rec["loc_source"] = "gnss_live" if age <= 45 else "gnss_cached"
            rec["location_age_s"] = age
            return rec
        hlat = float(self.cfg.get("home_lat", 31.204620))
        hlon = float(self.cfg.get("home_lon", 121.587610))
        glat, glon = sb_geo.wgs84_to_gcj02(hlat, hlon)
        return {
            "lat": round(hlat, 6),
            "lon": round(hlon, 6),
            "gcj_lat": glat,
            "gcj_lon": glon,
            "loc_source": "home_fallback",
            "fix_mode": "FALLBACK",
            "satellites": 0,
            "speed_kmh": 0.0,
            "ts": sb_clock.unix_now(),
        }


class SoundNetworkLink:
    """4G 网络状态查询与双 Broker 非阻塞 MQTT 通道（支持主备 Broker 自动故障切换）。"""

    def __init__(self, cfg, on_cmd_cb=None, net_cls=None, mqtt_factory=None):
        self.cfg = cfg
        self.on_cmd_cb = on_cmd_cb
        self._net_cls = net_cls
        self._mqtt_factory = mqtt_factory
        self._net = None
        self._mqtt = None
        self.net_online = False
        self.mqtt_online = False
        self.active_broker = ""
        self.ip_addr = ""
        self.rsrp = None
        self.sinr = None
        self.csq = None
        self._last_ping_ms = 0
        self._last_reconnect_ms = 0
        self._broker_idx = 0

    def query_cellular(self):
        if self._net_cls is None:
            try:
                from quectel import Network
                self._net_cls = Network
            except Exception:
                self.net_online = True
                self.ip_addr = "127.0.0.1"
                return True
        try:
            if self._net is None:
                self._net = self._net_cls()
                if hasattr(self._net, "init"):
                    try:
                        self._net.init()
                    except Exception:
                        pass
            conn = False
            if hasattr(self._net, "is_connected"):
                conn = bool(self._net.is_connected())
                if not conn and hasattr(self._net, "query_usim") and self._net.query_usim():
                    if hasattr(self._net, "attach"):
                        self._net.attach()
                        conn = bool(self._net.is_connected())
            if hasattr(self._net, "get_ip"):
                ip = str(self._net.get_ip() or "")
                if ip and ip not in ("0.0.0.0", "127.0.0.1"):
                    self.ip_addr = ip
                elif not self.ip_addr:
                    self.ip_addr = ip
            self.net_online = bool(conn or self.mqtt_online or (self.ip_addr and self.ip_addr not in ("0.0.0.0", "127.0.0.1")))
            if hasattr(self._net, "get_signal"):
                sig = self._net.get_signal()
                if isinstance(sig, (tuple, list)) and len(sig) >= 2:
                    if sig[0] is not None:
                        self.rsrp = int(sig[0])
                        self.csq = sb_geo.rsrp_to_csq(self.rsrp)
                    if sig[1] is not None:
                        self.sinr = sb_geo.sinr_raw_to_db(sig[1])
                elif isinstance(sig, dict):
                    self.rsrp = sig.get("rsrp")
                    self.sinr = sb_geo.sinr_raw_to_db(sig.get("sinr"))
                    self.csq = sb_geo.rsrp_to_csq(self.rsrp)
            return self.net_online
        except Exception:
            return self.net_online

    def _brokers(self):
        out = []
        p_host = str(self.cfg.get("mqtt_broker", "broker.emqx.io")).strip()
        p_port = int(self.cfg.get("mqtt_port", 1883))
        if p_host:
            out.append((p_host, p_port))
        b_host = str(self.cfg.get("mqtt_backup_broker", "broker.emqx.io")).strip()
        b_port = int(self.cfg.get("mqtt_backup_port", 1883))
        if b_host and (b_host, b_port) not in out:
            out.append((b_host, b_port))
        return out

    def _topic(self, suffix):
        pref = str(self.cfg.get("mqtt_topic_prefix", "uniknect/sound_bottle")).rstrip("/")
        did = str(self.cfg.get("device_id", "sound_bottle_01"))
        return "%s/%s/%s" % (pref, did, suffix)

    def _on_msg(self, topic, msg):
        if self.on_cmd_cb is None:
            return
        try:
            raw = msg.decode("utf-8") if isinstance(msg, (bytes, bytearray)) else str(msg)
            data = json.loads(raw)
            if isinstance(data, dict):
                self.on_cmd_cb(data)
        except Exception as e:
            print("[MQTT] bad cmd:", e)

    def connect(self, force=False):
        now_ms = sb_clock.ticks_ms()
        if (not force) and self.mqtt_online:
            return True
        if (not force) and sb_clock.ticks_diff(now_ms, self._last_reconnect_ms) < 5000:
            return False
        self._last_reconnect_ms = now_ms
        brokers = self._brokers()
        if not brokers:
            return False

        did = str(self.cfg.get("device_id", "sound_bottle_01"))
        cid = "sb_%s_%d" % (did[-8:], sb_clock.unix_now() % 10000)

        for i in range(len(brokers)):
            idx = (self._broker_idx + i) % len(brokers)
            host, port = brokers[idx]
            try:
                if self._mqtt is not None:
                    try:
                        self._mqtt.disconnect()
                    except Exception:
                        pass
                if self._mqtt_factory is not None:
                    cli = self._mqtt_factory(cid, host, port)
                else:
                    from umqtt.simple import MQTTClient
                    cli = MQTTClient(cid, host, port=port, keepalive=45)
                cli.set_callback(self._on_msg)
                cli.connect()
                cli.subscribe(self._topic("cmd").encode("utf-8"))
                self._mqtt = cli
                self.mqtt_online = True
                self.active_broker = "%s:%d" % (host, port)
                self._broker_idx = idx
                self._last_ping_ms = sb_clock.ticks_ms()
                print("[MQTT] Connected:", self.active_broker)
                return True
            except Exception as e:
                print("[MQTT] Connect fail %s:%d -> %s" % (host, port, e))
                self.mqtt_online = False
                self._mqtt = None
        self._broker_idx = (self._broker_idx + 1) % len(brokers)
        return False

    def poll(self):
        if not self.mqtt_online or self._mqtt is None:
            return
        try:
            self._mqtt.check_msg()
            now_ms = sb_clock.ticks_ms()
            if sb_clock.ticks_diff(now_ms, self._last_ping_ms) >= 22000:
                self._mqtt.ping()
                self._last_ping_ms = now_ms
        except Exception as e:
            print("[MQTT] poll drop:", e)
            self.mqtt_online = False
            self._mqtt = None

    def publish_json(self, suffix, payload):
        if not self.mqtt_online or self._mqtt is None:
            return False
        try:
            t = self._topic(suffix).encode("utf-8")
            body = json.dumps(payload).encode("utf-8")
            self._mqtt.publish(t, body)
            return True
        except Exception as e:
            print("[MQTT] publish fail:", e)
            self.mqtt_online = False
            self._mqtt = None
            return False
