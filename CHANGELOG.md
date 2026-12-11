# 更新日志

本文件记录版本发布与关键工程改动，格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [1.1.0] - 2026-12-11

### 安全与部署加固

- `micropython/sound_bottle/sb_comms.py` 收紧设备端 TLS/HTTP 安全策略：在确认 MicroPython 证书主机名校验前禁止设备外发云端 HTTP(S)，明文 HTTP 仅限 `127.0.0.1` 本地仿真，宿主机 HTTPS 强制校验 `CERT_REQUIRED` 与 `check_hostname`。
- `server/sound_bottle_server.py` 移除通配 CORS，`OPTIONS` 改为 `405`，补齐安全响应头、JSON `Content-Type` 校验与请求体上限；`scripts/sound_bottle.sh` 默认监听改为 `127.0.0.1`。
- `web/sound_bottle.html` 补齐状态标签（`fsm_state`）与数值字段的 HTML 转义。
- `scripts/deploy_sound_bottle_cloud.sh` 改为强制显式指定 `extra-broker`（`host:port` 或 `none`）并支持 `BOTTLE_EXTRA_BROKER` 环境变量，共存代理片段拒绝非 HTTPS 请求。
- 新增 `tests/test_device_http_security.py`、`tests/test_cloud_deploy_safety.py` 与 `tests/test_http_security.py`，并全量纳入 `tools/verify_sound_bottle.py` 与 CI。

## [未发布]

首次作为独立开源仓库发布，包含设备端固件、零依赖 Python 后端、Web 看板、刷机与验收工具以及完整文档。

### 新增

- 设备端 MicroPython 固件（`micropython/sound_bottle/`，11 个模块）：六态状态机，覆盖 `MIC1` 录音封存、50 米围栏判定、4G 音频拉取、TTS 铭牌加原声播放和断网补传；读取 AHT20 温湿度、GL5528 光压并换算五档光影标签；支持板载 `SW` 键与五向摇杆盲操；1.8 寸 ST7735S 彩屏雷达采用平方根缩放。
- 存储层：优先使用 TF 卡，无卡自动回退 EC200U `UFS:`；播放文件四槽位轮换；离线待传队列。
- 云端后端（`server/`）：纯标准库 HTTP 服务、SQLite WAL、`HTTP 206 Range` 音频流、浏览器录音重采样到 8 kHz 单声道 WAV、32 段波形提取、CSV 导出、MQTT 双 Broker 桥接、5 个互动演练场景和 5 枚预置示例胶囊。
- 看板（`web/sound_bottle.html`）：微软 Fluent 2 温暖浅色风格，Leaflet 地图支持点击漫步和点选埋瓶，1.8 寸彩屏雷达镜像，Web Audio 麦克风录音封存，远程触发真机录音，硬件体检与拆封记录。
- 工具与脚本：`tools/deploy_sound_bottle.py`（Raw-Paste 刷机、SHA-256 校验、真机音频闭环自测）、`tools/verify_sound_bottle.py`、`scripts/sound_bottle.sh`、参数化云端部署脚本。
- 测试与 CI：4 项 `pytest`，含 `HTTP 206 Range` 与本地 TCP MQTT 环回集成测试；GitHub Actions 工作流。
- 文档：快速上手、架构与协议、云端部署、户外运行指南、排障手册、项目复盘和贡献指南。

### 真机调试中修复的问题

- 下载音频时 Socket 与 UFS 写入争用同一路串口导致 `EIO`：改为 8 KB `Range` 分片，读满后再落盘。
- 反复 TLS 握手造成堆碎片、申请 18,594 字节失败：改为单次握手 `Keep-Alive`，复用 `SSLContext`。
- `File.open(..., "a")` 写指针在 0：追加前显式 `seek(0, SEEK_END)`。
- 同名文件被模组残留句柄锁定：播放文件改为四槽位轮换。
- TTS 与 `play_local` 衔接报 `-3`：以 `TTS_END` 回调为准，短句整句播报，播放加忙重试。
- 配置校验将经纬度截成两位小数：经纬度固定保留 6 位。

### 开源整理与脱敏

- 默认云端地址改为 RFC 5737 示例地址 `203-0-113-10.sslip.io`，默认 MQTT Broker 改为公共测试服务器 `broker.emqx.io`。
- 云端部署脚本改为显式接收 `<ssh-host> <public-ip> [https-domain]` 参数，移除硬编码主机地址和多项目共存校验。
- 演练台里的示例设备地址改为示例值。

### 已知限制

- 离线待传队列目前只保存一条。
- 接口无鉴权；设备端 TLS 不验证服务端证书，MQTT 默认不加密。
- 户外围栏触发使用虚拟漫步坐标做过实测，真实 GNSS 户外走测尚未完成。
