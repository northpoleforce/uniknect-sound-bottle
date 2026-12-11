# sb_radar_lcd.py - 1.8" ST7735S (160x128 RGB565) 彩屏声景雷达与拆封状态渲染器

import math
import sb_clock
import sb_config
import sb_geo


class SoundRadarLCD:
    """
    在 160x128 RGB565 ST7735 彩屏上实时绘制：
    - 左侧 100x100 圆形雷达：50m 围栏内环 + 250m/500m 外环 + 旋转扫描线 + 胶囊光点；
      一旦进入 50m 围栏，内环高亮闪烁并点亮状态横幅；
    - 右侧 58px 信息栏：最近距离、方位、胶囊数、温湿度、光照场景与当前状态；
    - 录音态与原声播放态自动切换高亮界面。
    注：板载 ST7735 字符库为 ASCII，屏显文字全用简洁清晰的 ASCII，确保无乱码。
    """

    def __init__(self, enabled=True, lcd_obj=None):
        self.enabled = bool(enabled)
        self.lcd = lcd_obj
        self.available = lcd_obj is not None
        self._sweep_deg = 0
        self._last_draw_ms = 0
        self._frame_count = 0

        if self.enabled and self.lcd is None:
            self._init_lcd()

    def _init_lcd(self):
        try:
            import machine
            from st7735 import LCD
            spi = machine.SPI(1, baudrate=10000000, polarity=0, phase=0)
            self.lcd = LCD(spi, dc_pin=sb_config.PIN_LCD_DC, cs_pin=sb_config.PIN_LCD_CS)
            self.lcd.set_rotation(1)
            self.available = True
            self.draw_boot_banner()
        except Exception as e:
            print("[LCD] ST7735 init skip:", e)
            self.available = False

    def _c(self, r, g, b):
        if self.lcd is not None and hasattr(self.lcd, "COLOR565"):
            return self.lcd.COLOR565(r, g, b)
        return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)

    def draw_boot_banner(self):
        if not self.available:
            return
        try:
            bg = self._c(14, 24, 34)
            accent = self._c(36, 198, 148)
            amber = self._c(245, 178, 62)
            self.lcd.fill_screen(bg)
            self.lcd.draw_rectangle(4, 4, 152, 120, accent)
            self.lcd.show_string(14, 24, "SOUND BOTTLE", accent, bg, 16)
            self.lcd.show_string(14, 52, "4G Geo-Voice Box", self.lcd.WHITE, bg, 12)
            self.lcd.show_string(14, 74, "50m Radar Ready", amber, bg, 12)
            self.lcd.show_string(14, 96, "Connecting 4G...", self._c(170, 195, 210), bg, 12)
            self.lcd.flush()
        except Exception:
            pass

    def render(self, state, capsules, env, net_ok=False, active_cap=None, rec_elapsed_s=0.0, force=False):
        if not self.available:
            return False
        now_ms = sb_clock.ticks_ms()
        if (not force) and sb_clock.ticks_diff(now_ms, self._last_draw_ms) < 300:
            return False
        self._last_draw_ms = now_ms
        self._frame_count += 1
        self._sweep_deg = (self._sweep_deg + 24) % 360

        try:
            if state == sb_config.STATE_RECORDING:
                self._draw_recording(rec_elapsed_s, env)
            elif state in (sb_config.STATE_FETCHING_AUDIO, sb_config.STATE_PLAYING_CAPSULE):
                self._draw_unseal(state, active_cap, env)
            else:
                self._draw_radar(state, capsules, env, net_ok)
            self.lcd.flush()
            return True
        except Exception as e:
            print("[LCD] render warn:", e)
            return False

    def _draw_radar(self, state, capsules, env, net_ok):
        in_fence = state == sb_config.STATE_FENCE_LOCKED or (bool(capsules) and bool(capsules[0].get("in_fence")))
        bg = self._c(10, 26, 22) if in_fence else self._c(12, 20, 28)
        ring_outer = self._c(36, 98, 86)
        ring_50m = self._c(64, 245, 168) if in_fence else self._c(28, 146, 118)
        beam_col = self._c(92, 255, 192)
        dot_col = self._c(250, 190, 68)
        dot_hot = self._c(255, 96, 72)
        panel_bg = self._c(18, 28, 38)
        text_dim = self._c(165, 188, 202)

        self.lcd.fill_screen(bg)
        cx, cy, r_max = 50, 64, 45

        # 同心圆与十字标线
        self.lcd.draw_circle(cx, cy, r_max, ring_outer)
        self.lcd.draw_circle(cx, cy, 30, ring_outer)
        # 50m 围栏内环 (sqrt(50/500) * 42 ~= 14px)
        self.lcd.draw_circle(cx, cy, 15, ring_50m)
        if in_fence and (self._frame_count % 2 == 0):
            self.lcd.draw_circle(cx, cy, 18, self._c(255, 224, 102))
        self.lcd.draw_line(cx - r_max, cy, cx + r_max, cy, ring_outer)
        self.lcd.draw_line(cx, cy - r_max, cx, cy + r_max, ring_outer)

        # 旋转雷达扫描线
        rad = math.radians(self._sweep_deg)
        sx = cx + int(round(math.sin(rad) * (r_max - 2)))
        sy = cy + int(round(-math.cos(rad) * (r_max - 2)))
        self.lcd.draw_line(cx, cy, sx, sy, beam_col)

        # 胶囊目标点
        for idx, cap in enumerate(capsules[:8]):
            dx, dy = sb_geo.project_to_radar(cap.get("dist_m", 500.0), cap.get("bearing_deg", 0.0), 500.0, r_max)
            px = max(6, min(94, cx + dx))
            py = max(18, min(110, cy + dy))
            c = dot_hot if cap.get("in_fence") else (self.lcd.YELLOW if idx == 0 else dot_col)
            self.lcd.fill_rectangle(px - 2, py - 2, 5, 5, c)
            if idx == 0:
                self.lcd.draw_circle(px, py, 5, self.lcd.WHITE)

        # 中心原点（当前持有者）
        self.lcd.fill_rectangle(cx - 2, cy - 2, 4, 4, self.lcd.WHITE)
        self.lcd.show_string(47, 4, "N", text_dim, bg, 12)

        # 右侧信息面板
        self.lcd.fill_rectangle(100, 0, 60, 128, panel_bg)
        self.lcd.draw_line(100, 0, 100, 127, ring_outer)

        badge_bg = self._c(18, 138, 92) if in_fence else self._c(0, 103, 192)
        badge_txt = "IN 50M!" if in_fence else ("4G OK" if net_ok else "OFFLN")
        self.lcd.fill_rectangle(103, 4, 54, 16, badge_bg)
        self.lcd.show_string(106, 6, badge_txt, self.lcd.WHITE, badge_bg, 12)

        if capsules:
            top = capsules[0]
            dist_s = "%dm" % int(round(float(top.get("dist_m", 0.0))))
            dir_s = str(top.get("dir_en", "N"))
            self.lcd.show_string(104, 26, dist_s[:7], self.lcd.YELLOW if in_fence else self.lcd.WHITE, panel_bg, 16)
            self.lcd.show_string(104, 46, "DIR:" + dir_s, beam_col, panel_bg, 12)
            self.lcd.show_string(104, 62, "CAP:%d" % len(capsules), text_dim, panel_bg, 12)
        else:
            self.lcd.show_string(104, 28, "SCAN", self.lcd.WHITE, panel_bg, 16)
            self.lcd.show_string(104, 52, "NO CAP", text_dim, panel_bg, 12)

        # 物理环境微条
        t_str = "%.1fC" % float(env.get("temp_c", 25.0))
        h_str = "%d%%RH" % int(round(float(env.get("humi_pct", 50.0))))
        l_str = str(env.get("light_code", "DAY"))[:6]
        self.lcd.show_string(104, 82, t_str, self._c(255, 212, 130), panel_bg, 12)
        self.lcd.show_string(104, 96, h_str, text_dim, panel_bg, 12)
        self.lcd.show_string(104, 110, l_str, text_dim, panel_bg, 12)

    def _draw_recording(self, elapsed_s, env):
        bg = self._c(48, 14, 14)
        red = self._c(224, 56, 48)
        self.lcd.fill_screen(bg)
        self.lcd.fill_rectangle(0, 0, 160, 26, red)
        self.lcd.show_string(14, 5, "REC VOICE CAPSULE", self.lcd.WHITE, red, 12)
        self.lcd.show_string(24, 40, "%.1f s" % float(elapsed_s), self.lcd.YELLOW, bg, 16)
        bar_w = int(min(132, max(8, (float(elapsed_s) / 8.0) * 132)))
        self.lcd.draw_rectangle(14, 68, 132, 14, self.lcd.WHITE)
        self.lcd.fill_rectangle(16, 70, max(2, bar_w - 4), 10, self._c(255, 186, 73))
        env_line = "%.1fC %d%% %s" % (
            float(env.get("temp_c", 25.0)),
            int(round(float(env.get("humi_pct", 50.0)))),
            str(env.get("light_code", "DAY"))[:5],
        )
        self.lcd.show_string(14, 94, env_line, self._c(240, 215, 200), bg, 12)
        self.lcd.show_string(14, 110, "Release SW to seal", self.lcd.WHITE, bg, 12)

    def _draw_unseal(self, state, cap, env):
        bg = self._c(14, 34, 42)
        hdr = self._c(14, 122, 95) if state == sb_config.STATE_PLAYING_CAPSULE else self._c(0, 103, 192)
        self.lcd.fill_screen(bg)
        self.lcd.fill_rectangle(0, 0, 160, 24, hdr)
        title = "PLAYING VOICE" if state == sb_config.STATE_PLAYING_CAPSULE else "4G FETCHING WAV"
        self.lcd.show_string(16, 5, title, self.lcd.WHITE, hdr, 12)

        cid = str((cap or {}).get("capsule_id", "CAPSULE"))[:16]
        dist = int(round(float((cap or {}).get("dist_m", 0.0))))
        dur = float((cap or {}).get("duration_s", 0.0))
        ctemp = (cap or {}).get("temp_c", env.get("temp_c", 25.0))
        chumi = (cap or {}).get("humi_pct", env.get("humi_pct", 50.0))

        self.lcd.show_string(10, 34, cid, self.lcd.YELLOW, bg, 12)
        self.lcd.show_string(10, 54, "Dist: %dm  Dur: %.1fs" % (dist, dur), self.lcd.WHITE, bg, 12)
        self.lcd.show_string(10, 74, "Past: %.1fC %d%%" % (float(ctemp), int(round(float(chumi)))), self._c(150, 235, 205), bg, 12)
        # 简易播放动态柱状波
        for i in range(12):
            h = 6 + ((self._frame_count * 7 + i * 11) % 22)
            x = 12 + i * 11
            self.lcd.fill_rectangle(x, 118 - h, 7, h, self._c(68, 224, 174))
