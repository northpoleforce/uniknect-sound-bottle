# 时空声景漂流瓶（UniKnect Sound Bottle）

> **安全风险：**HTTP API 没有内建身份认证，录音和位置数据可能被读取、修改或删除。由于设备固件的 TLS 主机名校验尚未证实，设备 HTTP(S) 数据连接当前已禁用；默认 MQTT 使用明文公共 Broker，且不受此限制。不要公开真实录音和坐标；部署前须自行实现访问控制、证书验证及 MQTT 认证和加密传输。详见[设备配置](docs/quickstart.md#3-配置目标服务端地址)。

用一块 4G Cat.1 开发板做一台脱离手机的地理语音胶囊寻宝盒。走到公园、校园或骑行绿道上的任意位置，长按机身蓝键对着板载麦克风说话，设备就会把这段 8 kHz 原声 WAV 连同此刻的 GNSS 坐标、AHT20 温湿度和 GL5528 环境光强打包上传，封存到地图对应坐标点上。之后另一位旅人，或者未来的你带着寻宝盒走进这枚胶囊 50 米围栏内，1.8 寸彩屏雷达内环亮起，设备自动通过 4G 拉取云端原声，先用中文 TTS 念出当时封存的气温和距离，再从 8Ω 喇叭放出当年留下的真实声音。

硬件基于移远 UniKnect Gen1 Pro（STM32 NUCLEO-F413ZH 主控 + QADP-EC200UCNAA-Arduino 扩展载板 + 可选 1.8 寸 ST7735S 彩屏摇杆扩展板），零额外采购传感器即可跑完完整流程。设备端跑 MicroPython，云端后端只用 Python 3 标准库加 SQLite WAL（无需安装 `ffmpeg`），前端看板采用微软 Fluent 2 温暖浅色视觉体系，Leaflet 等静态库全部本地托管。

## 它能做什么

设备在户外按 6 态状态机持续运行，涵盖录音封存、雷达搜寻、50 米围栏触发、4G 音频拉取、原声播放和断网补传：

- 现场录音封存：长按板载蓝键 `SW (PC13)` 超过 0.6 秒（或按下五向摇杆中键）启动 `MIC1` 录 8 kHz 16-bit 单声道 WAV，松手自动采集此刻坐标、温湿度与五档光影标签，通过 4G HTTPS 2 KB 分块流式上传。遇到隧道或林区断网时，先落盘到模组 UFS/SD 离线槽位，恢复联网后自动补传。
- 50 米围栏彩屏雷达：ST7735S 160×128 彩屏实时绘制 50m/250m/500m 同心圆雷达和八方位指针（对距离做平方根缩放，让 50 米内环更易辨认）。步入 50 米围栏后内环高亮并点亮板载蓝灯，自动以单次 TLS Keep-Alive 加 8 KB HTTP Range 分段拉取原声 WAV，播完单句中文时空铭牌后播放真实人声，并自动记录 180 秒冷却防原地反复触发。
- 网页端双向互通：看板内置 Web Audio API 麦克风录音，可直接把浏览器采到的 44.1 kHz / 48 kHz 音频在服务端纯标准库重采样成 8 kHz 单声道 WAV。真机录的声音网页能看 32 段波形并直接试听，网页录的留言真机走进 50 米同样能 4G 拉回播放；地图同时支持点击漫步寻宝、点选埋瓶坐标与 5 套实景互动演练场景。

## 三种运行方式

按手头条件选一种上手即可：

| 运行方式 | 适合场景 | 需要准备 |
| :--- | :--- | :--- |
| 本地电脑体验（无需开发板） | 先看看板地图、浏览器麦录、50 米围栏演练与 CLI 仿真 | 装有 Python 3.8+ 的电脑 |
| 接开发板桌面联调 | 实测 `MIC1` 录音、8Ω 喇叭播放、传感器与 4G 上下行 | UniKnect Gen1 Pro + Micro-USB 线 + 4G/GNSS 天线 |
| 自建公网 HTTPS 云端部署 | 户外脱离电脑实景寻宝、手机/电脑浏览器 HTTPS 麦克风录音 | 一台公网 Linux VPS（开放 80、443、1883 端口） |

## 快速开始

### 1. 没有开发板，2 分钟跑起本地看板与仿真器

后端全部使用 Python 标准库，克隆仓库后无需安装第三方包就能直接启动：

```bash
git clone https://github.com/northpoleforce/uniknect-sound-bottle.git
cd uniknect-sound-bottle
./scripts/sound_bottle.sh start --no-mqtt
```

浏览器打开 `http://127.0.0.1:8095`，可以看到 5 枚预置的文旅、校园与骑行声景胶囊和互动演练寻宝盒 `demo_explorer_02`。在地图上直接点进任意 50 米虚线圈，右侧 1.8 寸彩屏雷达镜像会立刻亮起并触发原声拆封；也可以切到「录音封存新漂流瓶」标签页试录一段声音。

如需运行设备端状态机命令行仿真（直接复用 `micropython/sound_bottle/sb_app.py`），请先启动本地 MQTT Broker，并让后端连接同一 Broker（启动服务时省略 `--no-mqtt`）；然后另开终端执行：

```bash
./scripts/sound_bottle.sh sim --cloud-host 127.0.0.1 --cloud-port 8095
```

### 2. 接上开发板，刷入固件并运行自检

安装宿主机刷机与测试依赖：

```bash
pip install -r requirements.txt
```

刷机前请备份开发板 `/flash`：工具会删除其中的 `.py` 和 `.json` 文件，并可能在空间不足时格式化整个 `/flash`。

再按你的服务端地址修改 `micropython/sound_bottle/sb_config.py` 中的 `cloud_host` 和 `mqtt_broker`（详见 [docs/quickstart.md](docs/quickstart.md)）。确认载板拨码 `S201` 在 `DC/USB`、`S502` 在 `MCU`、`J101`/`J102` 已拧紧天线、`J402` 已接扬声器后，用 Micro-USB 连接 NUCLEO 顶部的 ST-LINK 接口执行刷机：

```bash
./scripts/sound_bottle.sh flash
```

脚本会通过 Raw-Paste 流控协议清理旧文件、用标准库 `tokenize` 去注释压缩 11 个模块、逐个做 SHA-256 校验，最后运行真机硬件自检并重启进入 `main.py`。如果要顺带实测一次 `MIC1` 录音上传和 50 米围栏拉取播放，执行：

```bash
python3 tools/deploy_sound_bottle.py --self-test --live-audio-test
```

### 3. 运行自动化验收

提交代码或部署前，运行全量静态语法与单元测试（需要 Python 3.8+ 和 Node.js）：

```bash
./scripts/sound_bottle.sh verify
```

## 目录结构

```text
uniknect-sound-bottle/
├── micropython/sound_bottle/           # STM32 + EC200U 设备端固件（11 个模块）
│   ├── boot.py                         # 启动引导（长按 SW 进安全模式）与 AT 日志静默
│   ├── main.py                         # 上电自启入口（预留 1.5s Ctrl+C 窗口）
│   ├── sb_config.py                    # 六态常量、引脚映射、围栏参数与 6 位精度经纬度校验
│   ├── sb_clock.py                     # STM32 2000 纪元兼容与纯 ASCII HTTP Date 校时
│   ├── sb_geo.py                       # WGS-84/GCJ-02 纠偏、50m 围栏测距与非线性雷达投影
│   ├── sb_storage.py                   # SD:/UFS: 自适应存储、4 槽轮换与离线待补传队列
│   ├── sb_sensors.py                   # AHT20、GL5528、LIS2DH12、SW 蓝键、PC1 摇杆与三色灯
│   ├── sb_audio.py                     # MIC1 录音、单句 TTS 回调等待与本地 WAV 互斥播放
│   ├── sb_radar_lcd.py                 # 1.8" ST7735S (160x128 RGB565) 彩屏雷达渲染
│   ├── sb_comms.py                     # GNSS/漫步定位、2KB 上传、单次 TLS Range 下载与双 MQTT
│   └── sb_app.py                       # 六态主控状态机与离线自动补传调度
├── server/                             # 零第三方依赖 Python 空间音频后端
│   ├── sound_bottle_engine.py          # SQLite WAL、纯标准库 8kHz WAV 转码与 32 段波形提取
│   ├── sound_bottle_server.py          # HTTP/206 Range 音频服务、双 Broker 桥接与 5 场景演练台
│   ├── mqtt_lite.py                    # 轻量级 MQTT 3.1.1 客户端
│   └── simulate_sound_bottle.py        # 直接复用 SoundBottleApp 的命令行仿真器
├── web/
│   ├── sound_bottle.html               # 微软 Fluent 2 温暖浅色寻宝看板与 Web Audio 麦录
│   └── vendor/                         # 本地托管的 Leaflet 静态库
├── tools/
│   ├── deploy_sound_bottle.py          # Raw-Paste 压缩刷机、SHA-256 校验与真机音频闭环自测
│   └── verify_sound_bottle.py          # Python/JS 语法、pytest 与公网 HTTPS 验活
├── scripts/
│   ├── sound_bottle.sh                 # 本地统一命令（verify/flash/start/sim/cloud）
│   └── deploy_sound_bottle_cloud.sh    # 参数化 VPS 云端 HTTPS 部署脚本
├── tests/
│   └── test_sound_bottle.py            # 单元测试与本地 HTTP 206 + TCP MQTT 3.1.1 环回集成测试
└── docs/                               # 分主题工程文档
```

## 使用边界

当前代码适合可信环境中的原型演示：HTTP 接口没有鉴权，设备 HTTP(S) 因 TLS 主机名校验尚未证实而禁用；MQTT 默认使用公共 Broker 且没有传输加密或访问控制。服务端 `start` 命令监听所有网络接口。录音、坐标和控制指令可能被网络中的其他人读取或修改；接入公网或使用真实用户数据前，请先实现身份认证、证书验证和访问控制。

以下硬件数据来自桌面调试；围栏触发使用虚拟坐标，户外 GNSS 和实际移动场景尚未验证。

## 实机验收基准

在一套 STM32 NUCLEO-F413ZH + QADP-EC200UCNAA-Arduino 实机（无 TF 卡，纯内置 `UFS:` 运行）配合公网 HTTPS 后端上的实测结果：

- 固件体积：11 个模块压缩写入共 `100,016` 字节，STM32 `/flash` 总计 `227,840` 字节，净余 `124,928` 字节。
- 录音上传：板载 `MIC1` 实录 `3.36 s`（`53,760` 字节 8 kHz 16-bit 单声道 WAV），连同实测温湿度 `24.7 °C / 53.3 %RH` 与光敏 `3.10 V` 经 4G HTTPS 2 KB 分块上传落库，上传后剩余内存 `97,328` 字节。
- 围栏拉取播放：步入目标 5.4 米范围触发 `PLAYING_CAPSULE`，单次 TLS Keep-Alive 分 9 段拉回完整 `67,244` 字节至 `UFS:sb_p1.wav`，单句 TTS 播完触发 `TTS_END` 后原声播放触发 `PLAY_END`，结束后可用内存 `105,968` 字节；重启进入 `main.py` 后自主发现本机刚封存的录音胶囊并自动回放，稳态内存 `106,480` 字节。

## 文档导航

| 文档 | 内容说明 |
| :--- | :--- |
| [docs/quickstart.md](docs/quickstart.md) | 硬件物料清单、拨码与引脚核对、刷机步骤、实体盲操手势与本地运行 |
| [docs/architecture.md](docs/architecture.md) | 系统与状态机框图、MQTT 控制协议、HTTP 206 Range 音频接口、WAV 转码与数据表结构 |
| [docs/cloud-deployment.md](docs/cloud-deployment.md) | 在自有 Linux VPS 上部署 Nginx HTTPS、Mosquitto 与共存子路径路由 |
| [docs/field-operations-guide.md](docs/field-operations-guide.md) | 户外无手机实景寻宝指南：5V/2A 供电、TF 卡与 UFS 容量测算、断网补传与展会模式 |
| [docs/troubleshooting.md](docs/troubleshooting.md) | 实机踩过的 6 个硬核工程坑（USART6 URC 冲突、mbedTLS 18.5KB 碎片、UFS 追加偏移等）与排障速查 |
| [docs/project-story.md](docs/project-story.md) | 项目缘起、硬件与设计取舍、实测验收数据与后续打磨计划 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 本地开发约定、脱敏清单、提交流程与 Issue 附带信息建议 |
| [CHANGELOG.md](CHANGELOG.md) | 版本发布与工程变更记录 |

## 开源许可

本项目代码基于 [MIT License](LICENSE) 开源。随仓库提供的 Leaflet 1.9.4 使用其独立的 [BSD 2-Clause 许可](web/vendor/LEAFLET-LICENSE)。
