# 系统架构与通信协议说明

本文说明时空声景漂流瓶的模块拆分、设备六态状态机、控制面 MQTT 协议、数据面 HTTPS 音频传输协议、纯标准库音频转码逻辑以及数据库表结构，方便二次开发与长期维护。

## 1. 整体架构：控制面与数据面分离

EC200U-CNAA 是 LTE Cat.1 模组，而底板 STM32F413 只有约 186 KB 的 MicroPython 可用堆内存。如果把几十到上百 KB 的音频塞进 MQTT JSON 消息里做 Base64 传输，既会让体积膨胀三分之一，也容易撑爆 STM32 堆内存并卡死心跳保活。因此整套系统按职责拆成两条通道：

- 控制面走 4G MQTT（`umqtt.simple` 非阻塞轮询 + 22 秒 `ping` 保活），只承载几百字节的设备状态、传感器快照、硬件体检、远程指令和拆封事件。
- 数据面设计为 4G HTTPS：上传使用 2 KB 分块流式 `POST`，下载使用单次 TLS `Keep-Alive` 配合 RFC 7233 `HTTP 206 Range` 每次拉取 8 KB。设备固件的 TLS 主机名校验尚未证实，当前设备 HTTP(S) 已禁用，详见 [快速上手](quickstart.md)。

```mermaid
flowchart LR
    subgraph Device["STM32 + EC200U 设备端"]
        SENS["传感器与输入\nsb_sensors.py"]
        AUDIO["音频互斥引擎\nsb_audio.py"]
        FSM["六态状态机\nsb_app.py"]
        LCD["1.8寸彩屏雷达\nsb_radar_lcd.py"]
        STOR["SD/UFS 存储\nsb_storage.py"]
        COMM["定位与通信\nsb_comms.py"]
        SENS --> FSM
        AUDIO <--> FSM
        FSM --> LCD
        FSM <--> STOR
        FSM <--> COMM
    end

    subgraph Cloud["Python 标准库后端"]
        MQ["Mosquitto / EMQX\nMQTT 1883"]
        SRV["sound_bottle_server.py\nHTTP API + 206 Range"]
        ENG["sound_bottle_engine.py\nSQLite WAL + 8kHz 转码"]
        WAV["WAV 文件仓\ndata/audio/*.wav"]
        MQ <--> SRV
        SRV <--> ENG
        ENG <--> WAV
    end

    subgraph Client["浏览器看板"]
        WEB["web/sound_bottle.html\nLeaflet + ST7735 镜像 + Web Audio"]
    end

    COMM <-->|"4G MQTT"| MQ
    COMM <-->|"4G HTTPS 2KB/8KB"| SRV
    SRV <-->|"HTTPS / JSON / WAV"| WEB
```

## 2. 设备端六态状态机

主控逻辑位于 `micropython/sound_bottle/sb_app.py`，每 120 ms 执行一次 `step_once()`，按状态分流交互、采样、定位、雷达重绘与断网补传：

```mermaid
stateDiagram-v2
    [*] --> EXPLORING: boot() 校时 + 开 GNSS + 同步 500m 胶囊
    EXPLORING --> FENCE_LOCKED: 最近胶囊距离 <= fence_radius_m (默认 50m)
    FENCE_LOCKED --> EXPLORING: 移出 50m 围栏
    FENCE_LOCKED --> FETCHING_AUDIO: 自动触发 (超出冷却期) 或短按 SW 手动重听
    FETCHING_AUDIO --> PLAYING_CAPSULE: 8KB Range 下载完成并校验 RIFF 头有效
    FETCHING_AUDIO --> EXPLORING: 拉取失败并上报 fetch_failed 事件
    PLAYING_CAPSULE --> FENCE_LOCKED: TTS_END + PLAY_END 播放完毕 (仍在围栏内)
    PLAYING_CAPSULE --> EXPLORING: 播放完毕 (已走出围栏)
    EXPLORING --> RECORDING: 长按 SW >= 0.6s / 摇杆中键 / MQTT record_seal
    FENCE_LOCKED --> RECORDING: 长按 SW >= 0.6s
    RECORDING --> SEALING_UPLOAD: 松开 SW 或达到 record_max_s
    SEALING_UPLOAD --> EXPLORING: 上传成功或断网落盘至离线槽待补传
```

防重复触发机制：设备维护 `played_cooldown` 字典记录每枚胶囊上次自动拆封的 Unix 时间戳。只要距上次自动播放不满 `replay_cooldown_s`（默认 180 秒），人站在 50 米圈内不会反复自动重播，但随时可以短按 `SW` 键或从网页点「开发板播报」强制重听。

## 3. 雷达非线性投影与围栏几何

在 `micropython/sound_bottle/sb_geo.py` 中：

- 距离计算采用球面 Haversine 公式（地球半径 `6,371,000 m`），结果精确到 `0.1 m`。
- 国内高德底图使用 `wgs84_to_gcj02()` 在设备端与服务端双向纠偏；看板切换 OSM 底图时直接用原始 WGS-84 坐标。
- ST7735 160×128 彩屏左侧雷达圆盘半径为 `45 px`，扫描量程默认 `500 m`。为了避免 50 米内环挤成看不清的小点，`project_to_radar()` 对归一化距离开平方根：

```text
r_scaled = sqrt(min(1.0, dist_m / radar_range_m)) * (radius_px - 3)
```

按此公式，50 米处对应半径约 `14 px`（占全半径近三分之一），250 米处约 `30 px`，500 米处落在外环边界 `42 px`，走近目标时的方位变化在 1.8 寸小屏上依然清楚。

## 4. MQTT 控制面主题规范

默认前缀为 `uniknect/sound_bottle`（可在 `sb_config.py` 中修改）：

| 主题 | 方向 | 负载说明 |
| :--- | :--- | :--- |
| `uniknect/sound_bottle/<device_id>/state` | 设备 -> 云端 | 完整状态快照：`fsm_state`、坐标、AHT20 温湿度、GL5528 光压与场景、`radar_targets`（最多 8 枚）、RSRP/CSQ/SINR、可用内存与 UFS/SD 剩余空间 |
| `uniknect/sound_bottle/<device_id>/event` | 设备 -> 云端 | 离散业务事件：`capsule_sealed`、`capsule_unlocked`、`capsule_queued_offline`、`capsule_backfilled`、`fetch_failed` |
| `uniknect/sound_bottle/<device_id>/heartbeat` | 设备 -> 云端 | 周期保活与运行态指标 |
| `uniknect/sound_bottle/<device_id>/cmd` | 云端 -> 设备 | 下行 JSON 控制指令 |

支持的下行 `cmd` 动作：

| `action` | 关键字段 | 行为 |
| :--- | :--- | :--- |
| `ping` | 无 | 立即采样传感器与 4G 信号并回传 `state` |
| `sync_nearby` | 无 | 立刻向云端拉取 500 米内胶囊列表 |
| `walk_to` | `lat`, `lon`, `label` | 设置虚拟漫步坐标（用于室内/展厅演示 50 米围栏触发），若落入围栏则立刻触发自动拆封 |
| `clear_virtual_pos` | 无 | 清除虚拟坐标，切回真实 GNSS 卫星定位 |
| `play_capsule` | `capsule_id`（及可选元信息） | 强制通过 4G 下载指定胶囊 WAV 并播放 |
| `record_seal` | `duration_s`, `title`, `author`, `scene_tag`, `place_name` | 远程唤醒设备 `MIC1` 录制指定秒数音频并自动 4G 封存 |
| `config` | `fence_radius_m`, `radar_range_m`, `speaker_volume`, `auto_play_in_fence` | 更新参数并持久化写入 `/flash/sb_cfg.json` |

## 5. HTTP / HTTPS 数据面 API 规范

后端默认监听 `127.0.0.1:8095`（部署在 Nginx `/bottle/` 下时所有路径自动挂载在该前缀之后）：

| 方法与路径 | 用途 | 关键细节 |
| :--- | :--- | :--- |
| `GET /api/health` | 健康检查 | 返回 `status`、MQTT 双 Broker 连接态、胶囊总数与音频总字节数 |
| `GET /api/state` | 看板全量轮询 | 返回 `devices`、`capsules`、`unlock_logs`、`events`、`stats` 与演练导演台状态 |
| `GET /api/capsules/nearby?lat=&lon=&radius_m=500&limit=12` | 设备端空间检索 | 精简字段 JSON，按 Haversine 距离升序返回，降低 STM32 JSON 解析内存占用 |
| `POST /api/capsules/upload` | 封存上传新胶囊 | 支持两种载荷：一是设备端/浏览器直传 `Content-Type: audio/wav` 原始二进制流，元信息用 UTF-8 JSON Base64 放在请求头 `X-Capsule-Meta`；二是 JSON 提交 `audio_b64` 或内置声景 `motif` |
| `GET /api/capsules/<id>/audio.wav` | 原声 WAV 获取 | 完整支持 `Accept-Ranges: bytes` 与 RFC 7233 `Range: bytes=start-end`（返回 `206 Partial Content`、`Content-Range` 与 `X-Total-Bytes`） |
| `POST /api/capsules/<id>/unlock` | 记录拆封/收听 | 递增 `play_count` 并写入 `unlock_logs` |
| `DELETE /api/capsules/<id>` | 删除用户胶囊 | 内置 `is_demo=1` 示例胶囊默认受保护 |
| `POST /api/devices/<id>/cmd` | 下发设备指令 | 面向真机转发至双 Broker MQTT；面向 `demo_explorer_02` 直接驱动演练台 |
| `POST /api/demo/scenario` | 触发互动演练 | `scenario` 可选 `campus_walk`、`cycling_trail`、`bury_bottle`、`offline_cache`、`reset` |
| `GET /api/export/capsules.csv` | 导出 CSV | 带 UTF-8 BOM，Excel 直接打开不乱码 |

## 6. 纯标准库 WAV 规范化与波形提取

为了不给云主机增加 `ffmpeg` 或 `numpy` 依赖，`server/sound_bottle_engine.py` 中的 `normalize_wav_to_8k_mono()` 用标准库 `wave` 和 `struct` 完成三件事：

1. 读取 8-bit、16-bit 或 24-bit 的单/双声道 PCM WAV，限制最长时长 `25 s`。
2. 多声道按采样点求平均混为单声道，再用线性插值将任意源采样率（常见浏览器 44.1 kHz / 48 kHz）重采样至 `8000 Hz / 16-bit / Mono PCM WAV`（16 KB/s，EC200U `Audio.play_local()` 与所有浏览器均能直接播放）。
3. 将输出样本切为 32 等段，计算每段 RMS 幅值并归一化到 `6 ~ 100`，以 `waveform` JSON 数组存入 SQLite，前端无需下载整段音频即可在卡片上绘出真实声波。

## 7. SQLite WAL 数据表设计

数据库文件默认开启 `PRAGMA journal_mode=WAL`，支持看板高频轮询与音频上传并发写入：

- `devices`：按 `device_id` 主键记录设备最新遥测、当前状态机、50 米围栏状态、雷达目标快照、射频与内存余量。
- `capsules`：按 `capsule_id` 主键记录标题、署名、场景标签、WGS-84 与 GCJ-02 坐标、温湿度、光压与光影标签、本地 WAV 文件名、字节数、时长、32 段波形 JSON、播放次数与是否断网补传。
- `unlock_logs`：记录每次 50 米围栏自动拆封或网页试听的时间、设备、距离与触发方式（`auto_fence_4g`、`manual_button_4g`、`remote_cmd_4g`、`web_listen`）。
- `events` 与 `commands`：分别审计设备上报事件与云端下发指令及送达 Broker 列表。
