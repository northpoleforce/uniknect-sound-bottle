# sb_config.py - 时空声景漂流瓶默认配置、状态常量、场景标签与参数校验

FW_VERSION = "1.0.0"

STATE_EXPLORING = "EXPLORING"
STATE_FENCE_LOCKED = "FENCE_LOCKED"
STATE_FETCHING_AUDIO = "FETCHING_AUDIO"
STATE_PLAYING_CAPSULE = "PLAYING_CAPSULE"
STATE_RECORDING = "RECORDING"
STATE_SEALING_UPLOAD = "SEALING_UPLOAD"

VALID_STATES = (
    STATE_EXPLORING,
    STATE_FENCE_LOCKED,
    STATE_FETCHING_AUDIO,
    STATE_PLAYING_CAPSULE,
    STATE_RECORDING,
    STATE_SEALING_UPLOAD,
)

SCENE_TAGS = ("文旅打卡", "校园时光", "骑行路书", "城市夜话", "真机封存")

# STM32 NUCLEO-F413ZH + QADP-EC200U + 1.8" ST7735 TFT Shield 原生引脚映射
# 注意：绝不使用 Pin('D8')，因其在 F413ZH 上对应 REPL 串口 USART3_TX (PD8)
PIN_SW = "SW"            # 板载蓝色按键 PC13（高有效）
PIN_JOY_ADC = "PC1"      # TFT Shield 五向模拟摇杆 A3 (PC1)
PIN_LIGHT_ADC = "PC5"    # 板载 GL5528 光敏电阻 ADC1_IN15 (PC5)
PIN_LCD_DC = "F12"       # ST7735 DC
PIN_LCD_CS = "D14"       # ST7735 CS (V1.1 无 D10 冲突)
PIN_LED_GREEN = "LED_GREEN"  # PB0：探索扫描 / 正常在线
PIN_LED_BLUE = "LED_BLUE"    # PB7：进入 50m 围栏 / 拆封播放
PIN_LED_RED = "LED_RED"      # PB14：MIC1 录音封存中

DEFAULT_CONFIG = {
    "device_id": "sound_bottle_01",
    "device_name": "拾声寻宝盒·1号机",
    "author_name": "旅人一号",
    "default_scene_tag": "文旅打卡",
    "fence_radius_m": 50.0,
    "radar_range_m": 500.0,
    "auto_play_in_fence": True,
    "replay_cooldown_s": 180,
    "record_min_s": 1.5,
    "record_max_s": 8.0,
    "speaker_volume": 4,
    "tts_speed": 52,
    "tts_volume": 65,
    "enable_lcd": True,
    "enable_gnss": True,
    "enable_lbs": True,
    "enable_ble_beacon": False,
    # 部署至自有 HTTPS 服务器后，将下方 cloud_host 与 mqtt_broker 替换为你的公网域名或 IP
    "cloud_host": "203-0-113-10.sslip.io",
    "cloud_port": 443,
    "cloud_tls": True,
    "cloud_base_path": "/bottle",
    "mqtt_broker": "broker.emqx.io",
    "mqtt_port": 1883,
    "mqtt_backup_broker": "broker.emqx.io",
    "mqtt_backup_port": 1883,
    "mqtt_topic_prefix": "uniknect/sound_bottle",
    "sync_nearby_interval_s": 25,
    "heartbeat_interval_s": 20,
    "home_lat": 31.204100,
    "home_lon": 121.586850,
    "home_label": "张江科学城·漫步起点",
}


def clone_default_config():
    return dict(DEFAULT_CONFIG)


def _clamp_float(val, lo, hi, default, digits=2):
    try:
        v = float(val)
        if v < lo:
            return lo
        if v > hi:
            return hi
        return round(v, digits)
    except Exception:
        return default


def _clamp_int(val, lo, hi, default):
    try:
        v = int(float(val))
        if v < lo:
            return lo
        if v > hi:
            return hi
        return v
    except Exception:
        return default


def sanitize_config(raw, base=None):
    cfg = dict(base if base is not None else DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return cfg

    for str_key in (
        "device_id",
        "device_name",
        "author_name",
        "default_scene_tag",
        "cloud_host",
        "mqtt_broker",
        "mqtt_topic_prefix",
        "home_label",
    ):
        if str_key in raw and raw[str_key] is not None:
            s = str(raw[str_key]).strip()
            if s:
                cfg[str_key] = s[:48]

    for allow_empty_key in ("cloud_base_path", "mqtt_backup_broker"):
        if allow_empty_key in raw and raw[allow_empty_key] is not None:
            cfg[allow_empty_key] = str(raw[allow_empty_key]).strip()[:48]

    for bool_key in (
        "auto_play_in_fence",
        "enable_lcd",
        "enable_gnss",
        "enable_lbs",
        "enable_ble_beacon",
        "cloud_tls",
    ):
        if bool_key in raw:
            cfg[bool_key] = bool(raw[bool_key])

    if "fence_radius_m" in raw:
        cfg["fence_radius_m"] = _clamp_float(raw["fence_radius_m"], 10.0, 500.0, 50.0)
    if "radar_range_m" in raw:
        cfg["radar_range_m"] = _clamp_float(raw["radar_range_m"], 100.0, 5000.0, 500.0)
    if "replay_cooldown_s" in raw:
        cfg["replay_cooldown_s"] = _clamp_int(raw["replay_cooldown_s"], 10, 3600, 180)
    if "record_min_s" in raw:
        cfg["record_min_s"] = _clamp_float(raw["record_min_s"], 1.0, 5.0, 1.5)
    if "record_max_s" in raw:
        cfg["record_max_s"] = _clamp_float(raw["record_max_s"], 3.0, 15.0, 8.0)
    if "speaker_volume" in raw:
        cfg["speaker_volume"] = _clamp_int(raw["speaker_volume"], 1, 5, 4)
    if "tts_speed" in raw:
        cfg["tts_speed"] = _clamp_int(raw["tts_speed"], 20, 90, 52)
    if "tts_volume" in raw:
        cfg["tts_volume"] = _clamp_int(raw["tts_volume"], 10, 100, 65)
    if "cloud_port" in raw:
        cfg["cloud_port"] = _clamp_int(raw["cloud_port"], 1, 65535, 443)
    if "mqtt_port" in raw:
        cfg["mqtt_port"] = _clamp_int(raw["mqtt_port"], 1, 65535, 1883)
    if "mqtt_backup_port" in raw:
        cfg["mqtt_backup_port"] = _clamp_int(raw["mqtt_backup_port"], 1, 65535, 1883)
    if "sync_nearby_interval_s" in raw:
        cfg["sync_nearby_interval_s"] = _clamp_int(raw["sync_nearby_interval_s"], 5, 300, 25)
    if "heartbeat_interval_s" in raw:
        cfg["heartbeat_interval_s"] = _clamp_int(raw["heartbeat_interval_s"], 5, 300, 20)
    if "home_lat" in raw:
        cfg["home_lat"] = _clamp_float(raw["home_lat"], -90.0, 90.0, 31.204100, digits=6)
    if "home_lon" in raw:
        cfg["home_lon"] = _clamp_float(raw["home_lon"], -180.0, 180.0, 121.586850, digits=6)
    return cfg
