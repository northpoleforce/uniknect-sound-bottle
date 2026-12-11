# sb_audio.py - EC200U MIC1 录音、本地 WAV 原声回放与中文分句 TTS 严格互斥引擎

import sb_clock


def split_tts_chunks(text, max_chars=34):
    """按中文标点把长文本切分为 <=34 字短句，短于上限则整句一次播报避免频繁启停音频通道。"""
    s = str(text or "").replace("·", " ").strip()
    if not s:
        return []
    if len(s) <= max_chars:
        return [s]
    seps = ("。", "！", "？", "；", "，", ",", ".", "!", "?", "\n")
    chunks = []
    cur = ""
    for ch in s:
        cur += ch
        if len(cur) >= max_chars or (ch in seps and len(cur) >= 18):
            chunks.append(cur.strip())
            cur = ""
    if cur.strip():
        chunks.append(cur.strip())
    return chunks


class SoundBottleAudio:
    """
    管理 quectel.Audio：
    - 严格保证 MIC1 录音、本地 WAV 回放与中文 TTS 三者互斥；
    - 支持异步事件回调跟踪 PLAY_END / TTS_END，并带防卡死超时保护；
    - 在无硬件 CPython 测试环境支持注入 mock Audio 类。
    """

    def __init__(self, audio_cls=None, speaker_volume=4, tts_speed=52, tts_volume=65):
        self._audio_cls = audio_cls
        self._audio = None
        self.available = False
        self.recording = False
        self.playing_wav = False
        self.playing_tts = False
        self.record_start_ms = 0
        self.play_start_ms = 0
        self.play_est_ms = 0
        self._tts_done = True
        self._play_done = True
        self._speaker_volume = int(speaker_volume)
        self._tts_speed = int(tts_speed)
        self._tts_volume = int(tts_volume)
        self._init_audio()

    def _on_event(self, evt):
        try:
            a = self._audio_cls
            if evt in (getattr(a, "PLAY_END", 0), getattr(a, "PLAY_STOP", 1)):
                self.playing_wav = False
                self._play_done = True
            elif evt in (getattr(a, "TTS_END", 2), getattr(a, "TTS_STOP", 3)):
                self.playing_tts = False
                self._tts_done = True
        except Exception:
            self.playing_wav = False
            self.playing_tts = False
            self._play_done = True
            self._tts_done = True

    def _init_audio(self):
        if self._audio_cls is None:
            try:
                from quectel import Audio
                self._audio_cls = Audio
            except Exception:
                self.available = False
                return
        try:
            self._audio = self._audio_cls()
            ok = self._audio.init(self._on_event)
            self.available = bool(ok)
            if self.available:
                self.apply_volume(self._speaker_volume, self._tts_speed, self._tts_volume)
        except Exception as e:
            print("[AUDIO] init skip:", e)
            self.available = False

    def apply_volume(self, speaker_volume=None, tts_speed=None, tts_volume=None):
        if speaker_volume is not None:
            self._speaker_volume = max(1, min(5, int(speaker_volume)))
        if tts_speed is not None:
            self._tts_speed = max(20, min(90, int(tts_speed)))
        if tts_volume is not None:
            self._tts_volume = max(10, min(100, int(tts_volume)))
        if not self.available or self._audio is None:
            return
        try:
            self._audio.set_speaker_volume(self._speaker_volume)
            self._audio.tts_set_speed(self._tts_speed)
            self._audio.tts_set_volume(self._tts_volume)
        except Exception:
            pass

    def stop_all_playback(self):
        if self.available and self._audio is not None:
            try:
                if self.playing_wav:
                    self._audio.play_stop()
            except Exception:
                pass
            try:
                if self.playing_tts:
                    self._audio.tts_stop()
            except Exception:
                pass
        self.playing_wav = False
        self.playing_tts = False
        self._play_done = True
        self._tts_done = True

    def start_record(self, wav_path):
        """停止任何播音后启动 MIC1 录音到 UFS:/SD: 指定 WAV 路径。"""
        self.stop_all_playback()
        if self.recording:
            self.stop_record()
        if not self.available or self._audio is None:
            return False, "audio_unavailable"
        try:
            self._audio.record_start(wav_path)
            self.recording = True
            self.record_start_ms = sb_clock.ticks_ms()
            return True, "recording"
        except Exception as e:
            self.recording = False
            return False, str(e)

    def stop_record(self):
        """结束 MIC1 录音并返回录制时长（秒）。"""
        elapsed_s = 0.0
        if self.recording:
            elapsed_s = round(max(0.0, sb_clock.ticks_diff(sb_clock.ticks_ms(), self.record_start_ms) / 1000.0), 2)
        if self.available and self._audio is not None and self.recording:
            try:
                self._audio.record_stop()
            except Exception as e:
                print("[AUDIO] record_stop warn:", e)
        self.recording = False
        sb_clock.sleep_ms(220)
        return elapsed_s

    def record_elapsed_s(self):
        if not self.recording:
            return 0.0
        return round(max(0.0, sb_clock.ticks_diff(sb_clock.ticks_ms(), self.record_start_ms) / 1000.0), 1)

    def speak_tts_blocking(self, text, per_chunk_timeout_ms=10000):
        """分句播报中文时空提示语，等待硬件 TTS_END 回调释放音频通道后再返回，杜绝 play_local 报 -3 (BUSY)。"""
        if not self.available or self._audio is None or self.recording:
            return False
        self.stop_all_playback()
        chunks = split_tts_chunks(text, max_chars=34)
        for seg in chunks:
            self._tts_done = False
            self.playing_tts = True
            try:
                self._audio.tts_play(seg)
            except Exception as e:
                print("[AUDIO] tts_play warn:", e)
                self.playing_tts = False
                self._tts_done = True
                return False
            t0 = sb_clock.ticks_ms()
            est_ms = min(per_chunk_timeout_ms, max(3500, len(seg) * 360 + 1800))
            while not self._tts_done:
                if sb_clock.ticks_diff(sb_clock.ticks_ms(), t0) >= est_ms:
                    try:
                        self._audio.tts_stop()
                    except Exception:
                        pass
                    break
                sb_clock.sleep_ms(60)
            self.playing_tts = False
            self._tts_done = True
            sb_clock.sleep_ms(260)
        return True

    def start_play_wav(self, wav_path, est_duration_s=8.0):
        """播放本地已下载的胶囊原声 WAV 文件（带音频通道忙短重试，非阻塞供主循环刷新雷达屏）。"""
        if not self.available or self._audio is None or self.recording:
            return False, "audio_busy_or_unavailable"
        self.stop_all_playback()
        last_err = ""
        for _ in range(8):
            try:
                self._play_done = False
                self.playing_wav = True
                self.play_start_ms = sb_clock.ticks_ms()
                self.play_est_ms = int(max(2500, (float(est_duration_s or 6.0) + 2.0) * 1000))
                self._audio.play_local(wav_path, False)
                return True, "playing"
            except Exception as e:
                last_err = str(e)
                self.playing_wav = False
                self._play_done = True
                sb_clock.sleep_ms(400)
        return False, last_err

    def poll_playback_finished(self):
        if not self.playing_wav:
            return True
        if self._play_done:
            self.playing_wav = False
            return True
        if sb_clock.ticks_diff(sb_clock.ticks_ms(), self.play_start_ms) >= self.play_est_ms:
            self.stop_all_playback()
            return True
        return False
