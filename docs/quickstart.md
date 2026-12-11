# 快速上手与硬件装配指南

本文覆盖从拿到 UniKnect Gen1 Pro 开发板到跑通本地看板、完成固件烧录和掌握实体按键盲操的全部步骤。

## 1. 硬件物料与接线核对

整套原型直接复用开发套件标配硬件，不需要额外焊传感器：

| 部件 | 必填 | 位置与接线说明 |
| :--- | :--- | :--- |
| STM32 NUCLEO-F413ZH | 是 | 底层主控板，顶部 `CN1` Micro-USB 接口用于烧录和串口日志 |
| QADP-EC200UCNAA-Arduino 载板 | 是 | 叠插在 NUCLEO 的 Arduino 排针上，内置 EC200U、MIC1、AHT20、GL5528、LIS2DH12 |
| 4G 胶棒天线 | 是 | 拧紧在载板 `J101 (MAIN)` SMA 座上 |
| 无源 GNSS 陶瓷/胶棒天线 | 户外必填 | 拧紧在载板 `J102 (GNSS)` SMA 座上（室内无星时可用看板 `walk_to` 演示） |
| 8Ω 腔体扬声器 | 是 | 插接在载板 `J402` 接口，用于播放中文 TTS 铭牌与胶囊原声 WAV |
| 1.8 寸 ST7735S TFT 彩屏扩展板 | 可选 | 叠插在顶层排针上显示 50m 雷达与五向摇杆；未插屏时固件自动降级为三色灯加按键操作 |
| MicroSD (TF) 卡 | 可选 | 插在载板 `SD1` 卡槽；未插卡时固件自动使用 EC200U 内部 `UFS:` 闪存（约 400 KB 可用空间） |

通电前检查四个关键开关与跳线：

1. `S201` 拨至 `DC/USB` 供电侧；户外移动时请给载板供电口接入稳定的 `5V / 2A` 移动电源，普通电脑前置 USB 弱供电在 4G 发射叠加最大音量播音时可能触发模组欠压重启。
2. `S501` 保持默认 `ESIM` 即可使用板载物联网纯数据卡连接 4G；设备 HTTP(S) 当前已禁用，MQTT 安全限制见下文。如改用自有 Nano SIM 卡，将 `S501` 拨至 `USIM` 侧。
3. `S502` 拨至 `MCU` 侧，确保 `I2C1` 上的 AHT20（`0x38`）和 LIS2DH12（`0x19`）连通到 STM32。
4. 编写或修改外设代码时，切勿初始化 `Pin('D8')`。在 STM32 NUCLEO-F413ZH 上，`D8` 映射到 `PD8`，正好是 ST-LINK 串口终端 `USART3_TX`，误操作会立刻断开 REPL。本项目全部引脚均在 `micropython/sound_bottle/sb_config.py` 中使用原生端口名定义。

## 2. 宿主机环境准备

后端 `server/` 仅使用 Python 3.8+ 标准库，直接启动不需要安装第三方依赖。若要使用串口刷机工具或运行自动化测试，安装宿主机依赖即可：

```bash
pip install -r requirements.txt
```

前端内联 JS 语法校验依赖 Node.js（建议 18+）；运行 `./scripts/sound_bottle.sh verify` 前需要安装，脚本不会自动跳过此检查。

Linux 下使用串口 `/dev/ttyACM0` 前，确认当前用户已加入 `dialout` 组：

```bash
sudo usermod -aG dialout "$USER"
```

## 3. 配置目标服务端地址

**设备 HTTP(S) 数据连接当前已禁用，MQTT 不受此限制。** 目标固件的 `CERT_REQUIRED` 和加载 CA 的示例并不能证明 `server_hostname` 会校验证书中的主机名；在验证固件之前，设备会拒绝 HTTPS 和明文 HTTP，不会通过 HTTP 上传或下载录音及索引。下面是将来适配时的地址示例，修改这些值不会启用设备 HTTP(S)：

```python
    "device_id": "sound_bottle_01",
    "device_name": "拾声寻宝盒·1号机",
    "author_name": "旅人一号",
    "cloud_host": "your-domain.example.com",
    "cloud_port": 443,
    "cloud_tls": True,
    "cloud_base_path": "/bottle",
    "mqtt_broker": "your-broker-ip-or-host",
    "mqtt_port": 1883,
    "mqtt_backup_broker": "broker.emqx.io",
```

宿主机仿真器可使用本地明文 HTTP：`./scripts/sound_bottle.sh sim --cloud-host 127.0.0.1 --cloud-port 8095`；明文只允许 CPython 连接 `127.0.0.1`。也可用 `--tls --cloud-host your-domain.example.com --cloud-port 443 --base-path /bottle` 连接 HTTPS，使用宿主机系统信任库验证证书和主机名。后端 API 仍无身份认证，MQTT 默认明文，不能因此认为整个系统安全。

恢复设备 HTTPS 前，需针对实际固件版本确认受信 CA 的加载方式、可信时间和证书链及主机名验证；在真机分别测试有效证书成功、未知 CA、过期证书、错误主机名均失败，再实现相应配置。不要通过 `CERT_NONE` 或明文 HTTP 绕过限制。

## 4. 烧录固件与真机自检

先备份开发板 `/flash` 中需要保留的全部文件。刷机工具会删除 `/flash` 根目录的 `.py` 和 `.json` 文件；当检测到空间不足或疑似孤儿簇时，还会格式化整个 `/flash`，届时其他文件也会丢失。

用 Micro-USB 数据线连接 NUCLEO 顶部的 `CN1` 接口，运行：

```bash
./scripts/sound_bottle.sh flash
```

若串口不是默认的 `/dev/ttyACM0`，显式指定端口：

```bash
python3 tools/deploy_sound_bottle.py --port /dev/ttyACM1 --self-test
```

刷机工具依次执行五步操作：先发 UART Break 自动软复位并切入 Raw REPL；删除 `/flash` 根目录中的 `.py` 和 `.json` 文件，并在检测到 FAT 孤儿簇泄漏超过 24 KB 或剩余空间不足 160,000 字节时自动格式化文件系统；用 `tokenize` 剥离注释与多余空行后经 `compile()` 校验；采用单次打开加 512 B 分块流控写入全部 11 个模块并逐个核对 SHA-256；最后运行 `SoundBottleApp().boot()` 输出完整的 `SELF_TEST_JSON` 硬件体检报告，再软重启进入 `main.py`。

设备 HTTP(S) 禁用期间，下列真机端到端测试不能通过；完成上述验证并恢复设备 HTTPS 后才可运行：

```bash
python3 tools/deploy_sound_bottle.py --self-test --live-audio-test
```

如果刷入的自定义代码导致主循环异常卡住串口，按住板载蓝色按键 `SW (PC13)` 再按黑色复位键 `RESET`，保持按住 `SW` 超过 0.6 秒，`boot.py` 会跳过 `main.py` 直接落到 MicroPython REPL 方便恢复。

## 5. 实体硬件盲操与三色灯语义

带出门不看手机时，通过板载按键、可选五向摇杆和三色灯即可完成全部操作：

| 操作方式 | 触发动作 |
| :--- | :--- |
| 长按蓝键 `SW (PC13)` 超过 0.6 秒 | 启动 `MIC1` 录音（默认最长 8 秒，红灯常亮） |
| 录音中松开 `SW`（或达到最大时长） | 停止录音，打包坐标、温湿度与光强经 4G 封存到地图 |
| 短按蓝键 `SW` | 立即拉取并重听当前选中的最近语音胶囊 |
| 摇杆中键 (`PC1`) | 切换开始/结束录音 |
| 摇杆右键 | 拆封播放当前选中的语音胶囊 |
| 摇杆上/下拨或轻摇机身 | 在附近 500 米胶囊列表里切换选中目标 |
| 摇杆左拨 | 立即向云端同步一次附近 500 米胶囊列表 |

板载三色 LED 状态对应关系如下：

- 绿灯常亮：4G 在线，正常雷达扫描探索中（绿灯闪烁表示正在重连网络）。
- 蓝灯闪烁：已步入某枚胶囊的 50 米围栏内，或正在通过 4G 拉取与播放原声留言。
- 红灯常亮：正在通过 `MIC1` 录制语音（红蓝交替闪烁表示正在分块上传封存）。

## 6. 本地纯软件联调与验收命令

没有硬件时，用下面三条命令即可跑完整个端云链路和自动化测试：

```bash
# 1. 启动本地后端和微软 Fluent 2 浅色看板（默认 http://127.0.0.1:8095）
./scripts/sound_bottle.sh start --no-mqtt

# 2. 仿真器需与后端连接同一个 MQTT Broker；启动后端时去掉 --no-mqtt，再另开终端运行
./scripts/sound_bottle.sh sim --cloud-host 127.0.0.1 --cloud-port 8095

# 3. 跑全量语法检查、前端 JS 语法检查与 pytest 单元测试
./scripts/sound_bottle.sh verify
```
