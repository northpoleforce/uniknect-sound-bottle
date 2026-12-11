# sb_app.py - 时空声景漂流瓶主控状态机（MIC1 录音封存 + 50m 围栏彩屏雷达亮起 + 自动 4G 原声拉取回放）

import gc
import sb_clock
import sb_config
import sb_geo
from sb_audio import SoundBottleAudio
from sb_comms import LocationEngine, SoundHttpClient, SoundNetworkLink
from sb_radar_lcd import SoundRadarLCD
from sb_sensors import SoundBottleSensors
from sb_storage import SoundBottleStorage


class SoundBottleApp:
    """
    时空声景漂流瓶核心状态机：
    - EXPLORING       : 周期采 GNSS + AHT20 + GL5528，同步 500m 内语音胶囊并刷新 ST7735 雷达；
    - FENCE_LOCKED    : 步入任意胶囊 50m 地理围栏内，雷达内环高亮、蓝灯脉冲提示；
    - FETCHING_AUDIO  : 4G HTTPS 分块拉取胶囊原声 WAV 至 UFS:/SD:；
    - PLAYING_CAPSULE : 中文 TTS 念出时空环境铭牌，紧接着 Audio.play_local() 播放原声留言；
    - RECORDING       : 按住 SW/摇杆对 MIC1 录音；
    - SEALING_UPLOAD  : 打包此刻坐标+温湿度+光照+时间，通过 4G HTTPS 分块上传封存到地图。
    """

    def __init__(
        self,
        cfg_override=None,
        storage=None,
        sensors=None,
        audio=None,
        lcd=None,
        location=None,
        http_client=None,
        link=None,
        mock_hw=False,
    ):
        self.storage = storage or SoundBottleStorage()
        saved_cfg = self.storage.load_config()
        merged = sb_config.sanitize_config(saved_cfg, sb_config.clone_default_config())
        if cfg_override:
            merged = sb_config.sanitize_config(cfg_override, merged)
        self.cfg = merged

        self.sensors = sensors or SoundBottleSensors(mock_mode=mock_hw)
        self.audio = audio or SoundBottleAudio(
            speaker_volume=self.cfg["speaker_volume"],
            tts_speed=self.cfg["tts_speed"],
            tts_volume=self.cfg["tts_volume"],
        )
        self.lcd = lcd or SoundRadarLCD(enabled=self.cfg.get("enable_lcd", True) and (not mock_hw))
        self.location = location or LocationEngine(self.storage, self.cfg)
        self.http = http_client or SoundHttpClient(self.cfg)
        self.link = link or SoundNetworkLink(self.cfg, on_cmd_cb=self.handle_command)

        self.state = sb_config.STATE_EXPLORING
        self.nearby_raw = []
        self.ranked_capsules = []
        self.selected_idx = 0
        self.active_capsule = None
        self.last_env = self.sensors.get_env_snapshot()
        self.last_pos = self.location.get_position()
        self.last_note = "系统已就绪，正在扫描附近 500 米声景胶囊"
        self.played_cooldown = {}  # capsule_id -> unix_ts
        self._pending_remote_rec = None
        self._rec_meta_override = {}
        self._rec_target_s = None
        self._running = True

        self._last_sync_ms = -999999
        self._last_hb_ms = -999999
        self._last_env_ms = -999999
        self._last_gnss_ms = -999999
        self._last_retry_ms = -999999
        self._led_phase = 0

    def boot(self):
        self.link.query_cellular()
        if not sb_clock.is_clock_valid():
            sb_clock.sync_rtc_via_http()
        self.location.start_gnss()
        self.last_env = self.sensors.sample_environment()
        self.last_pos = self.location.get_position()
        self.link.connect(force=True)
        self.sync_nearby_capsules()
        self.publish_state(reason="boot")
        self.lcd.render(self.state, self.ranked_capsules, self.last_env, net_ok=self.link.net_online, force=True)
        return self.self_test_report()

    def self_test_report(self):
        gc.collect()
        return {
            "device_id": self.cfg["device_id"],
            "fw_version": sb_config.FW_VERSION,
            "media": self.storage.media_name,
            "media_free_bytes": self.storage.media_free_bytes(),
            "mem_free_bytes": gc.mem_free() if hasattr(gc, "mem_free") else -1,
            "audio_available": self.audio.available,
            "lcd_available": self.lcd.available,
            "gnss_started": self.location.gnss_started,
            "net_online": self.link.net_online,
            "mqtt_online": self.link.mqtt_online,
            "active_broker": self.link.active_broker,
            "ip_addr": self.link.ip_addr,
            "rsrp": self.link.rsrp,
            "csq": self.link.csq,
            "sinr": self.link.sinr,
            "env": self.last_env,
            "pos": self.last_pos,
            "nearby_count": len(self.ranked_capsules),
            "clock_valid": sb_clock.is_clock_valid(),
            "local_time": sb_clock.format_local_datetime(),
        }

    def sync_nearby_capsules(self):
        pos = self.location.get_position()
        self.last_pos = pos
        ok, res = self.http.fetch_nearby_capsules(pos["lat"], pos["lon"], self.cfg["radar_range_m"])
        self._last_sync_ms = sb_clock.ticks_ms()
        if ok and isinstance(res, list):
            self.nearby_raw = res
            self._recompute_radar()
            return True
        return False

    def _recompute_radar(self):
        pos = self.last_pos
        self.ranked_capsules = sb_geo.rank_capsules(
            pos["lat"],
            pos["lon"],
            self.nearby_raw,
            fence_radius_m=self.cfg["fence_radius_m"],
            radar_range_m=self.cfg["radar_range_m"],
        )
        if self.selected_idx >= len(self.ranked_capsules):
            self.selected_idx = 0

    def _can_auto_play(self, cap_id):
        now = sb_clock.unix_now()
        last = self.played_cooldown.get(cap_id, 0)
        return (now - last) >= int(self.cfg.get("replay_cooldown_s", 180))

    def _build_unseal_intro(self, cap):
        title = str(cap.get("title", "时空漂流瓶") or "时空漂流瓶")[:12]
        dist = int(round(float(cap.get("dist_m", 0.0))))
        t_c = cap.get("temp_c")
        if t_c is not None:
            return "拆封%s，距%d米，气温%.1f度，播放原声。" % (title, dist, float(t_c))
        return "拆封%s，距%d米，正在播放原声。" % (title, dist)

    def fetch_and_play_capsule(self, cap, method="auto_fence_4g"):
        """4G HTTPS 拉取指定胶囊原声 WAV -> TTS 播报时空信息 -> 本地喇叭播放原声。"""
        if not cap or not cap.get("capsule_id"):
            return False, "no_capsule"
        cid = str(cap["capsule_id"])
        self.active_capsule = dict(cap)
        self.state = sb_config.STATE_FETCHING_AUDIO
        self.last_note = "进入 50m 围栏，正在通过 4G 拉取《%s》原声" % cap.get("title", cid)
        self.sensors.set_leds(green=0, blue=1, red=0)
        self.lcd.render(self.state, self.ranked_capsules, self.last_env, net_ok=self.link.net_online, active_cap=cap, force=True)
        gc.collect()
        self.publish_state(reason="fetching_audio")

        dst_wav = self.storage.next_play_wav_path()
        ok, info = self.http.download_capsule_wav(self.storage, cid, dst_wav)
        if not ok:
            self.state = sb_config.STATE_EXPLORING
            self.last_note = "4G 拉取胶囊失败: %s" % info.get("error", "err")
            self.publish_event("fetch_failed", {"capsule_id": cid, "detail": info})
            self.publish_state(reason="fetch_failed")
            return False, info.get("error", "download_failed")

        self.played_cooldown[cid] = sb_clock.unix_now()
        self.state = sb_config.STATE_PLAYING_CAPSULE
        self.last_note = "正在拆封播放《%s》（%d 字节）" % (cap.get("title", cid), int(info.get("bytes", 0)))
        self.lcd.render(self.state, self.ranked_capsules, self.last_env, net_ok=self.link.net_online, active_cap=cap, force=True)
        self.publish_event(
            "capsule_unlocked",
            {
                "capsule_id": cid,
                "title": cap.get("title", ""),
                "dist_m": cap.get("dist_m", 0.0),
                "method": method,
                "audio_bytes": info.get("bytes", 0),
                "duration_s": info.get("duration_s", cap.get("duration_s", 0.0)),
            },
        )
        self.publish_state(reason="playing_capsule")

        # 先用 TTS 播报封存时的时空环境铭牌，随后原声播放 WAV
        self.audio.speak_tts_blocking(self._build_unseal_intro(cap))
        dur_s = float(info.get("duration_s") or cap.get("duration_s") or 6.0)
        p_ok, p_msg = self.audio.start_play_wav(self.storage.play_wav_path, est_duration_s=dur_s)
        if not p_ok:
            self.state = sb_config.STATE_EXPLORING
            self.last_note = "本地音频播放失败: %s" % p_msg
            return False, p_msg
        return True, "playing"

    def begin_recording(self, meta_override=None, target_duration_s=None):
        """按下 SW/摇杆或收到远程指令，启动 MIC1 录音。"""
        if self.state == sb_config.STATE_RECORDING:
            return True, "already_recording"
        self.audio.stop_all_playback()
        self.storage.remove_media(self.storage.rec_wav_path)
        self.last_env = self.sensors.sample_environment()
        self.last_pos = self.location.get_position()

        ok, msg = self.audio.start_record(self.storage.rec_wav_path)
        if not ok:
            self.last_note = "MIC1 录音启动失败: %s" % msg
            return False, msg

        self._rec_meta_override = dict(meta_override or {})
        self._rec_target_s = float(target_duration_s) if target_duration_s is not None else None
        self.state = sb_config.STATE_RECORDING
        self.last_note = "MIC1 正在录制时空语音胶囊..."
        self.sensors.set_leds(green=0, blue=0, red=1)
        self.lcd.render(self.state, self.ranked_capsules, self.last_env, net_ok=self.link.net_online, rec_elapsed_s=0.0, force=True)
        self.publish_state(reason="recording_started")
        return True, "recording"

    def finish_recording_and_seal(self):
        """结束 MIC1 录音，打包环境快照并经 4G HTTPS 分块上传封存到地图。"""
        if self.state != sb_config.STATE_RECORDING:
            return False, {"error": "not_recording"}
        elapsed_s = self.audio.stop_record()
        self.state = sb_config.STATE_SEALING_UPLOAD
        self.sensors.set_leds(green=0, blue=1, red=1)

        wav_info = self.storage.inspect_wav(self.storage.rec_wav_path)
        if (not wav_info.get("valid")) or elapsed_s < 0.4:
            self.state = sb_config.STATE_EXPLORING
            self.last_note = "录音过短或音频无效，已取消封存"
            self.publish_state(reason="record_too_short")
            return False, {"error": "record_too_short", "wav_info": wav_info}

        ov = self._rec_meta_override or {}
        lat = float(ov.get("lat", self.last_pos["lat"]))
        lon = float(ov.get("lon", self.last_pos["lon"]))
        meta = {
            "device_id": self.cfg["device_id"],
            "author": str(ov.get("author") or self.cfg.get("author_name", "旅人一号")),
            "title": str(ov.get("title") or ("声景漂流瓶 " + sb_clock.format_local_datetime()[5:16])),
            "scene_tag": str(ov.get("scene_tag") or self.cfg.get("default_scene_tag", "真机封存")),
            "note_text": str(ov.get("note_text") or "由 UniKnect MIC1 现场录制的真实地理语音胶囊"),
            "place_name": str(ov.get("place_name") or self.cfg.get("home_label", "户外探索坐标")),
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "loc_source": str(self.last_pos.get("loc_source", "gnss_live")),
            "temp_c": self.last_env["temp_c"],
            "humi_pct": self.last_env["humi_pct"],
            "light_v": self.last_env["light_v"],
            "light_lux": self.last_env["light_lux"],
            "light_label": self.last_env["light_label"],
            "duration_s": wav_info.get("duration_s") or elapsed_s,
            "captured_at": sb_clock.format_local_datetime(),
            "ts": sb_clock.unix_now(),
        }
        self._rec_meta_override = {}
        self._rec_target_s = None

        self.last_note = "正在通过 4G HTTPS 封存录音（%d 字节）..." % int(wav_info.get("size", 0))
        self.publish_state(reason="sealing_upload")
        ok, res = self.http.upload_capsule_wav(self.storage, meta, self.storage.rec_wav_path)
        if ok:
            cid = res.get("capsule_id", "")
            if cid:
                # 刚自己埋下的胶囊加入冷却，避免原地立刻自动播给自己（仍可手动短按重听）
                self.played_cooldown[cid] = sb_clock.unix_now()
            self.last_note = "语音胶囊已封存到地图 (%s)" % cid
            self.publish_event("capsule_sealed", {"capsule_id": cid, "meta": meta, "result": res})
            self.sync_nearby_capsules()
            self.audio.speak_tts_blocking("时空漂流瓶封存成功，已留在当前坐标。")
            self.state = sb_config.STATE_EXPLORING
            self.publish_state(reason="capsule_sealed")
            return True, res

        # 4G 暂不可达时，存入 UFS:/SD: 离线补传槽位
        self.storage.save_pending_capsule(meta, self.storage.rec_wav_path)
        self.last_note = "4G 暂时断网，语音胶囊已暂存本地，联网后自动补传"
        self.publish_event("capsule_queued_offline", {"meta": meta, "error": res.get("error", "upload_fail")})
        self.audio.speak_tts_blocking("网络暂时不可用，录音已存到本地，联网后自动封存。")
        self.state = sb_config.STATE_EXPLORING
        self.publish_state(reason="queued_offline")
        return False, res

    def _retry_pending_uploads(self):
        if self.storage.pending_count() <= 0 or not self.link.net_online:
            return False
        items = self.storage.load_pending_capsules()
        if not items:
            self.storage.clear_pending_capsules()
            return False
        item = items[0]
        wav_path = item.get("wav_path", self.storage.offline_wav_path)
        ok, res = self.http.upload_capsule_wav(self.storage, item, wav_path)
        if ok:
            cid = res.get("capsule_id", "")
            if cid:
                self.played_cooldown[cid] = sb_clock.unix_now()
            self.storage.clear_pending_capsules()
            self.last_note = "离线暂存的漂流瓶已自动补传封存 (%s)" % cid
            self.publish_event("capsule_backfilled", {"capsule_id": cid, "result": res})
            self.sync_nearby_capsules()
            self.publish_state(reason="capsule_backfilled")
            return True
        return False

    def handle_command(self, cmd):
        """处理云端看板经 4G MQTT 下发的交互指令。"""
        if not isinstance(cmd, dict):
            return {"ok": False, "error": "invalid_cmd"}
        action = str(cmd.get("action", "")).strip().lower()
        print("[BOTTLE] CMD:", action)

        if action == "ping":
            self.last_env = self.sensors.sample_environment()
            self.link.query_cellular()
            self.publish_state(reason="ping_ack")
            return {"ok": True, "action": "ping"}

        if action == "sync_nearby":
            ok = self.sync_nearby_capsules()
            self.publish_state(reason="sync_nearby")
            return {"ok": ok, "nearby": len(self.ranked_capsules)}

        if action == "walk_to":
            lat = cmd.get("lat")
            lon = cmd.get("lon")
            if lat is not None and lon is not None:
                self.location.set_virtual_position(float(lat), float(lon), cmd.get("label", "实景寻宝坐标"))
                self.last_pos = self.location.get_position()
                if not self.nearby_raw:
                    self.sync_nearby_capsules()
                else:
                    self._recompute_radar()
                self.last_note = "已移动至 %.5f, %.5f" % (float(lat), float(lon))
                self.publish_state(reason="walk_to")
                self._check_geofence_trigger()
                return {"ok": True, "pos": self.last_pos}
            return {"ok": False, "error": "missing_lat_lon"}

        if action == "clear_virtual_pos":
            self.location.clear_virtual_position()
            self.last_pos = self.location.get_position()
            self.sync_nearby_capsules()
            self.last_note = "已切回真实 GNSS 卫星定位"
            self.publish_state(reason="clear_virtual_pos")
            return {"ok": True}

        if action == "play_capsule":
            cid = str(cmd.get("capsule_id", "")).strip()
            target = None
            for cap in self.ranked_capsules:
                if str(cap.get("capsule_id")) == cid:
                    target = cap
                    break
            if target is None and cid:
                target = {
                    "capsule_id": cid,
                    "title": cmd.get("title", "云端语音胶囊"),
                    "author": cmd.get("author", "远方旅人"),
                    "dist_m": float(cmd.get("dist_m", 0.0)),
                    "temp_c": cmd.get("temp_c"),
                    "light_label": cmd.get("light_label", ""),
                    "created_at": cmd.get("created_at", ""),
                    "duration_s": float(cmd.get("duration_s", 6.0)),
                }
            if target is not None:
                ok, msg = self.fetch_and_play_capsule(target, method="remote_cmd_4g")
                return {"ok": ok, "detail": msg}
            return {"ok": False, "error": "capsule_not_found"}

        if action == "record_seal":
            dur = float(cmd.get("duration_s", 4.0))
            dur = max(1.5, min(float(self.cfg.get("record_max_s", 8.0)), dur))
            meta_ov = {
                "title": cmd.get("title") or "",
                "author": cmd.get("author") or self.cfg.get("author_name", "旅人一号"),
                "scene_tag": cmd.get("scene_tag") or "真机封存",
                "place_name": cmd.get("place_name") or self.cfg.get("home_label", "真机实采点"),
                "note_text": cmd.get("note_text") or "远程触发 UniKnect MIC1 真实录音封存",
            }
            if cmd.get("lat") is not None and cmd.get("lon") is not None:
                meta_ov["lat"] = float(cmd["lat"])
                meta_ov["lon"] = float(cmd["lon"])
            ok, msg = self.begin_recording(meta_override=meta_ov, target_duration_s=dur)
            return {"ok": ok, "detail": msg, "duration_s": dur}

        if action == "config":
            patch = cmd.get("config") if isinstance(cmd.get("config"), dict) else cmd
            self.cfg = sb_config.sanitize_config(patch, self.cfg)
            self.storage.save_config(self.cfg)
            self.audio.apply_volume(self.cfg["speaker_volume"], self.cfg["tts_speed"], self.cfg["tts_volume"])
            self._recompute_radar()
            self.last_note = "已更新围栏参数（%.0fm）" % self.cfg["fence_radius_m"]
            self.publish_state(reason="config_updated")
            return {"ok": True, "config": self.cfg}

        return {"ok": False, "error": "unknown_action"}

    def _check_geofence_trigger(self):
        if self.state not in (sb_config.STATE_EXPLORING, sb_config.STATE_FENCE_LOCKED):
            return False
        if not self.ranked_capsules:
            self.state = sb_config.STATE_EXPLORING
            return False
        nearest = self.ranked_capsules[0]
        if nearest.get("in_fence"):
            self.state = sb_config.STATE_FENCE_LOCKED
            cid = str(nearest.get("capsule_id", ""))
            self.lcd.render(self.state, self.ranked_capsules, self.last_env, net_ok=self.link.net_online, force=True)
            if self.cfg.get("auto_play_in_fence", True) and cid and self._can_auto_play(cid):
                ok, _ = self.fetch_and_play_capsule(nearest, method="auto_fence_4g")
                return ok
            return True
        if self.state == sb_config.STATE_FENCE_LOCKED:
            self.state = sb_config.STATE_EXPLORING
        return False

    def _update_leds(self):
        self._led_phase = (self._led_phase + 1) % 8
        if self.state == sb_config.STATE_RECORDING:
            self.sensors.set_leds(green=0, blue=0, red=1)
        elif self.state == sb_config.STATE_SEALING_UPLOAD:
            self.sensors.set_leds(green=0, blue=self._led_phase % 2, red=1)
        elif self.state in (sb_config.STATE_FENCE_LOCKED, sb_config.STATE_FETCHING_AUDIO, sb_config.STATE_PLAYING_CAPSULE):
            self.sensors.set_leds(green=0, blue=1 if (self._led_phase % 2 == 0) else 0, red=0)
        else:
            self.sensors.set_leds(green=1 if self.link.net_online else (self._led_phase % 2), blue=0, red=0)

    def build_state_payload(self, reason="tick"):
        nearest = self.ranked_capsules[0] if self.ranked_capsules else None
        radar_targets = []
        for cap in self.ranked_capsules[:8]:
            radar_targets.append({
                "capsule_id": cap.get("capsule_id"),
                "title": cap.get("title", ""),
                "dist_m": cap.get("dist_m", 0.0),
                "bearing_deg": cap.get("bearing_deg", 0.0),
                "dir_cn": cap.get("dir_cn", ""),
                "dir_en": cap.get("dir_en", ""),
                "in_fence": bool(cap.get("in_fence")),
            })
        return {
            "device_id": self.cfg["device_id"],
            "device_name": self.cfg["device_name"],
            "author_name": self.cfg["author_name"],
            "fw_version": sb_config.FW_VERSION,
            "fsm_state": self.state,
            "reason": reason,
            "note": self.last_note,
            "lat": self.last_pos.get("lat"),
            "lon": self.last_pos.get("lon"),
            "gcj_lat": self.last_pos.get("gcj_lat"),
            "gcj_lon": self.last_pos.get("gcj_lon"),
            "loc_source": self.last_pos.get("loc_source", "home_fallback"),
            "satellites": self.last_pos.get("satellites", 0),
            "temp_c": self.last_env.get("temp_c"),
            "humi_pct": self.last_env.get("humi_pct"),
            "light_v": self.last_env.get("light_v"),
            "light_lux": self.last_env.get("light_lux"),
            "light_label": self.last_env.get("light_label"),
            "fence_radius_m": self.cfg["fence_radius_m"],
            "radar_range_m": self.cfg["radar_range_m"],
            "auto_play_in_fence": self.cfg["auto_play_in_fence"],
            "in_fence": bool(nearest and nearest.get("in_fence")),
            "nearest_capsule_id": nearest.get("capsule_id") if nearest else None,
            "nearest_title": nearest.get("title") if nearest else None,
            "nearest_dist_m": nearest.get("dist_m") if nearest else None,
            "nearest_bearing_deg": nearest.get("bearing_deg") if nearest else None,
            "nearest_dir_cn": nearest.get("dir_cn") if nearest else None,
            "nearby_count": len(self.ranked_capsules),
            "radar_targets": radar_targets,
            "active_capsule_id": self.active_capsule.get("capsule_id") if self.active_capsule else None,
            "pending_offline_count": self.storage.pending_count(),
            "media": self.storage.media_name,
            "media_free_bytes": self.storage.media_free_bytes(),
            "mem_free_bytes": gc.mem_free() if hasattr(gc, "mem_free") else 120000,
            "net_online": self.link.net_online,
            "mqtt_online": self.link.mqtt_online,
            "active_broker": self.link.active_broker,
            "ip_addr": self.link.ip_addr,
            "rsrp": self.link.rsrp,
            "csq": self.link.csq,
            "sinr": self.link.sinr,
            "audio_available": self.audio.available,
            "lcd_available": self.lcd.available,
            "speaker_volume": self.cfg["speaker_volume"],
            "record_max_s": self.cfg["record_max_s"],
            "ts": sb_clock.unix_now(),
        }

    def publish_state(self, reason="tick"):
        gc.collect()
        return self.link.publish_json("state", self.build_state_payload(reason=reason))

    def publish_event(self, kind, detail=None):
        payload = {
            "device_id": self.cfg["device_id"],
            "type": kind,
            "detail": detail or {},
            "lat": self.last_pos.get("lat"),
            "lon": self.last_pos.get("lon"),
            "temp_c": self.last_env.get("temp_c"),
            "humi_pct": self.last_env.get("humi_pct"),
            "light_label": self.last_env.get("light_label"),
            "ts": sb_clock.unix_now(),
        }
        return self.link.publish_json("event", payload)

    def step_once(self):
        now_ms = sb_clock.ticks_ms()

        # 1. MQTT 下行指令与保活
        self.link.poll()
        if not self.link.mqtt_online:
            self.link.connect(force=False)

        # 2. 录音时长控制（自动封顶或远程定长录音自动结束上传）
        if self.state == sb_config.STATE_RECORDING:
            el = self.audio.record_elapsed_s()
            max_s = self._rec_target_s if self._rec_target_s is not None else float(self.cfg.get("record_max_s", 8.0))
            self.lcd.render(self.state, self.ranked_capsules, self.last_env, net_ok=self.link.net_online, rec_elapsed_s=el)
            if el >= max_s:
                self.finish_recording_and_seal()
                return

        # 3. 播音完成态检测
        if self.state == sb_config.STATE_PLAYING_CAPSULE:
            self.lcd.render(self.state, self.ranked_capsules, self.last_env, net_ok=self.link.net_online, active_cap=self.active_capsule)
            if self.audio.poll_playback_finished():
                self.state = sb_config.STATE_FENCE_LOCKED if (self.ranked_capsules and self.ranked_capsules[0].get("in_fence")) else sb_config.STATE_EXPLORING
                self.last_note = "胶囊原声播放完毕，继续雷达探索"
                self.active_capsule = None
                self.publish_state(reason="play_finished")
                self.lcd.render(self.state, self.ranked_capsules, self.last_env, net_ok=self.link.net_online, force=True)
            return

        # 4. 按键与五向摇杆交互
        ctrl = self.sensors.poll_controls()
        if ctrl == "rec_start":
            self.begin_recording()
            return
        if ctrl == "rec_stop" and self.state == sb_config.STATE_RECORDING:
            self.finish_recording_and_seal()
            return
        if ctrl == "toggle_rec":
            if self.state == sb_config.STATE_RECORDING:
                self.finish_recording_and_seal()
            else:
                self.begin_recording()
            return
        if ctrl == "play_near" and self.ranked_capsules:
            cap = self.ranked_capsules[self.selected_idx]
            self.fetch_and_play_capsule(cap, method="manual_button_4g")
            return
        if ctrl == "next_cap" and self.ranked_capsules:
            self.selected_idx = (self.selected_idx + 1) % len(self.ranked_capsules)
        elif ctrl == "prev_cap" and self.ranked_capsules:
            self.selected_idx = (self.selected_idx - 1) % len(self.ranked_capsules)
        elif ctrl == "sync_now":
            self.sync_nearby_capsules()

        # 5. 周期采样环境传感器 (3s)
        if sb_clock.ticks_diff(now_ms, self._last_env_ms) >= 3000:
            self._last_env_ms = now_ms
            self.last_env = self.sensors.sample_environment()

        # 6. 周期轮询 GNSS (3s)
        if sb_clock.ticks_diff(now_ms, self._last_gnss_ms) >= 3000:
            self._last_gnss_ms = now_ms
            self.location.poll_gnss_once()
            self.last_pos = self.location.get_position()
            self._recompute_radar()
            self._check_geofence_trigger()

        # 7. 周期同步 500m 内胶囊列表
        if sb_clock.ticks_diff(now_ms, self._last_sync_ms) >= int(self.cfg["sync_nearby_interval_s"]) * 1000:
            self.sync_nearby_capsules()
            self._check_geofence_trigger()

        # 8. 断网暂存胶囊自动补传重试 (15s)
        if self.storage.pending_count() > 0 and sb_clock.ticks_diff(now_ms, self._last_retry_ms) >= 15000:
            self._last_retry_ms = now_ms
            self.link.query_cellular()
            self._retry_pending_uploads()

        # 9. 周期状态与心跳上报
        if sb_clock.ticks_diff(now_ms, self._last_hb_ms) >= int(self.cfg["heartbeat_interval_s"]) * 1000:
            self._last_hb_ms = now_ms
            self.link.query_cellular()
            self.publish_state(reason="heartbeat")
            gc.collect()

        # 10. 刷新雷达彩屏与三色灯
        self._update_leds()
        self.lcd.render(self.state, self.ranked_capsules, self.last_env, net_ok=self.link.net_online)

    def run_forever(self):
        self.boot()
        while self._running:
            try:
                self.step_once()
            except KeyboardInterrupt:
                self._running = False
                break
            except Exception as e:
                print("[BOTTLE] loop err:", e)
                gc.collect()
            sb_clock.sleep_ms(120)
