# sb_sensors.py - AHT20 温湿度 + GL5528 光敏场景 + LIS2DH12 晃动检测 + SW/五向摇杆 + 三色灯

import math
import sb_clock
import sb_config

_AHT20_ADDR = 0x38
_LIS2DH12_ADDR = 0x19


def classify_light_scene(voltage_v):
    """
    GL5528 在 QADP 载板采用上拉分压：光照越强电阻越小、PC5 电压越低；越暗电压越高。
    实测室内桌面明亮约 1.0~1.2 V，遮光暗态约 2.4~3.2 V。
    """
    if voltage_v is None:
        return "自然微光", 180, "DAY"
    v = float(voltage_v)
    if v <= 0.55:
        return "晴朗强日光", 850, "SUNNY"
    if v <= 1.20:
        return "明亮自然光", 420, "BRIGHT"
    if v <= 1.85:
        return "林荫柔和光", 180, "SOFT"
    if v <= 2.45:
        return "暮色黄昏光", 45, "DUSK"
    return "夜色星光", 8, "NIGHT"


def decode_joystick_u16(raw_u16):
    """
    1.8" TFT Shield 五向模拟摇杆 (A3 / PC1) 电阻分压区间解码。
    未按键或未插扩展屏时读数接近 65535 (IDLE)。
    """
    v = int(raw_u16)
    if v > 56000:
        return "NONE"
    if v < 4500:
        return "LEFT"
    if v < 14500:
        return "UP"
    if v < 26000:
        return "CENTER"
    if v < 39000:
        return "DOWN"
    return "RIGHT"


class SoundBottleSensors:
    """板载环境传感器、三轴计步/摇一摇、实体按键/摇杆与三色状态灯统一封装。"""

    def __init__(self, mock_mode=False):
        self.mock_mode = bool(mock_mode)
        self.i2c = None
        self.has_aht20 = False
        self.has_imu = False
        self._aht_obj = None
        self._imu_obj = None
        self._adc_light = None
        self._adc_joy = None
        self._sw_pin = None
        self._leds = {}

        # 最新环境快照
        self.temp_c = 25.0
        self.humi_pct = 48.0
        self.light_v = 1.08
        self.light_lux = 420
        self.light_label = "明亮自然光"
        self.light_code = "BRIGHT"
        self.acc_g = (0.0, 0.0, 1.0)
        self.shake_detected = False
        self.vbat_v = 3.28

        # 按键状态跟踪
        self._sw_down = False
        self._sw_down_ms = 0
        self._sw_long_fired = False
        self._last_joy = "NONE"
        self._last_joy_ms = 0
        self._last_shake_ms = 0

        if not self.mock_mode:
            self._init_hardware()

    def _init_hardware(self):
        try:
            import machine
        except ImportError:
            return

        # 1. I2C1: AHT20 (0x38) + LIS2DH12 (0x19)
        try:
            self.i2c = machine.I2C(1, freq=400000)
            addrs = self.i2c.scan()
            self.has_aht20 = _AHT20_ADDR in addrs
            self.has_imu = _LIS2DH12_ADDR in addrs
        except Exception as e:
            print("[SENS] I2C1 init skip:", e)

        if self.has_aht20:
            try:
                from ahtx0 import AHT20
                self._aht_obj = AHT20(self.i2c)
            except Exception:
                try:
                    self.i2c.writeto(_AHT20_ADDR, b"\xBE\x08\x00")
                    sb_clock.sleep_ms(20)
                except Exception:
                    pass

        if self.has_imu:
            try:
                from lis2dh12 import LIS2DH12
                self._imu_obj = LIS2DH12(self.i2c)
            except Exception:
                try:
                    self.i2c.writeto_mem(_LIS2DH12_ADDR, 0x20, b"\x37")
                    self.i2c.writeto_mem(_LIS2DH12_ADDR, 0x23, b"\x88")
                except Exception:
                    pass

        # 2. GL5528 光敏 (PC5) + 摇杆 (PC1)
        try:
            self._adc_light = machine.ADC(machine.Pin(sb_config.PIN_LIGHT_ADC))
        except Exception:
            pass
        try:
            self._adc_joy = machine.ADC(machine.Pin(sb_config.PIN_JOY_ADC))
        except Exception:
            pass

        # 3. 板载蓝键 SW (PC13) 与三色 LED
        try:
            self._sw_pin = machine.Pin(sb_config.PIN_SW, machine.Pin.IN)
        except Exception:
            pass
        for name, pin_name in (
            ("green", sb_config.PIN_LED_GREEN),
            ("blue", sb_config.PIN_LED_BLUE),
            ("red", sb_config.PIN_LED_RED),
        ):
            try:
                self._leds[name] = machine.Pin(pin_name, machine.Pin.OUT, value=0)
            except Exception:
                pass

    def set_leds(self, green=0, blue=0, red=0):
        vals = {"green": 1 if green else 0, "blue": 1 if blue else 0, "red": 1 if red else 0}
        for k, v in vals.items():
            pin = self._leds.get(k)
            if pin is not None:
                try:
                    pin.value(v)
                except Exception:
                    pass

    def _read_aht20_raw(self):
        if self.i2c is None or not self.has_aht20:
            return None, None
        try:
            self.i2c.writeto(_AHT20_ADDR, b"\xAC\x33\x00")
            sb_clock.sleep_ms(80)
            data = self.i2c.readfrom(_AHT20_ADDR, 6)
            if len(data) == 6 and (data[0] & 0x80) == 0:
                raw_h = ((data[1] << 16) | (data[2] << 8) | data[3]) >> 4
                raw_t = ((data[3] & 0x0F) << 16) | (data[4] << 8) | data[5]
                humi = round((raw_h * 100.0) / 1048576.0, 1)
                temp = round((raw_t * 200.0) / 1048576.0 - 50.0, 1)
                return temp, humi
        except Exception:
            pass
        return None, None

    def _read_imu_g(self):
        if self._imu_obj is not None:
            try:
                ax, ay, az = self._imu_obj.acceleration
                return (round(ax / 9.80665, 3), round(ay / 9.80665, 3), round(az / 9.80665, 3))
            except Exception:
                pass
        if self.i2c is not None and self.has_imu:
            try:
                raw = self.i2c.readfrom_mem(_LIS2DH12_ADDR, 0x28 | 0x80, 6)
                vals = []
                for i in (0, 2, 4):
                    v = raw[i] | (raw[i + 1] << 8)
                    if v >= 32768:
                        v -= 65536
                    vals.append(round((v >> 4) * 0.001, 3))
                return tuple(vals)
            except Exception:
                pass
        return self.acc_g

    def sample_environment(self):
        """采集一次完整的物理环境快照：温湿度、光敏、三轴加速度与供电状态。"""
        if not self.mock_mode:
            # 温湿度
            t_val, h_val = None, None
            if self._aht_obj is not None:
                try:
                    t_val = round(float(self._aht_obj.temperature), 1)
                    h_val = round(float(self._aht_obj.relative_humidity), 1)
                except Exception:
                    t_val, h_val = self._read_aht20_raw()
            elif self.has_aht20:
                t_val, h_val = self._read_aht20_raw()
            if t_val is not None:
                self.temp_c = t_val
            if h_val is not None:
                self.humi_pct = h_val

            # 光敏电阻
            if self._adc_light is not None:
                try:
                    val12 = (self._adc_light.read_u16() >> 4) & 0xFFF
                    self.light_v = round((val12 * 3.3) / 4095.0, 2)
                except Exception:
                    pass

            # 三轴与晃动切歌/扫描检测
            self.acc_g = self._read_imu_g()
            mag = math.sqrt(self.acc_g[0] ** 2 + self.acc_g[1] ** 2 + self.acc_g[2] ** 2)
            now_ms = sb_clock.ticks_ms()
            if abs(mag - 1.0) > 0.65 and sb_clock.ticks_diff(now_ms, self._last_shake_ms) > 1800:
                self.shake_detected = True
                self._last_shake_ms = now_ms
            else:
                self.shake_detected = False

        self.light_label, self.light_lux, self.light_code = classify_light_scene(self.light_v)
        return self.get_env_snapshot()

    def poll_controls(self):
        """
        轮询实体交互输入，返回动作事件：
        - 'rec_start'  : 长按 SW >= 600ms 开始 MIC1 录音
        - 'rec_stop'   : 松开 SW 结束录音并封存胶囊
        - 'play_near'  : 短按 SW 或摇杆中键/右键，拆封播放最近胶囊
        - 'next_cap'   : 摇杆下拨或摇晃，切换雷达选中胶囊
        - 'prev_cap'   : 摇杆上拨，切换上一胶囊
        - None         : 无操作
        """
        if self.mock_mode:
            return None
        now_ms = sb_clock.ticks_ms()

        # 1. 板载蓝键 SW (PC13)
        if self._sw_pin is not None:
            pressed = bool(self._sw_pin.value())
            if pressed and not self._sw_down:
                self._sw_down = True
                self._sw_down_ms = now_ms
                self._sw_long_fired = False
            elif pressed and self._sw_down:
                held = sb_clock.ticks_diff(now_ms, self._sw_down_ms)
                if held >= 600 and not self._sw_long_fired:
                    self._sw_long_fired = True
                    return "rec_start"
            elif (not pressed) and self._sw_down:
                held = sb_clock.ticks_diff(now_ms, self._sw_down_ms)
                was_long = self._sw_long_fired
                self._sw_down = False
                self._sw_long_fired = False
                if was_long:
                    return "rec_stop"
                if held >= 50:
                    return "play_near"

        # 2. 五向摇杆 (PC1)
        if self._adc_joy is not None:
            try:
                j = decode_joystick_u16(self._adc_joy.read_u16())
            except Exception:
                j = "NONE"
            if j != "NONE" and j != self._last_joy and sb_clock.ticks_diff(now_ms, self._last_joy_ms) > 280:
                self._last_joy = j
                self._last_joy_ms = now_ms
                if j == "CENTER":
                    return "toggle_rec"
                if j == "RIGHT":
                    return "play_near"
                if j == "DOWN":
                    return "next_cap"
                if j == "UP":
                    return "prev_cap"
                if j == "LEFT":
                    return "sync_now"
            elif j == "NONE":
                self._last_joy = "NONE"

        if self.shake_detected:
            self.shake_detected = False
            return "next_cap"

        return None

    def get_env_snapshot(self):
        return {
            "temp_c": self.temp_c,
            "humi_pct": self.humi_pct,
            "light_v": self.light_v,
            "light_lux": self.light_lux,
            "light_label": self.light_label,
            "light_code": self.light_code,
            "acc_g": list(self.acc_g),
            "vbat_v": self.vbat_v,
            "has_aht20": self.has_aht20,
            "has_imu": self.has_imu,
        }
