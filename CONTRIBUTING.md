# 参与贡献与维护说明

欢迎提 Issue 反馈硬件兼容问题、补充不同载板版本的差异，或者提交 PR 改进固件、后端和看板。

## 本地开发环境

后端不需要装第三方包。要改刷机工具或跑测试，装一下 `requirements.txt` 里的两个包：

```bash
pip install -r requirements.txt
```

前端内联 JS 的语法检查用 Node.js（`node --check`），建议装 Node 18 或更高版本。`verify` 脚本和 CI 都需要 Node.js。

## 改代码的几个约定

### 1. 设备端代码要能在 MicroPython 里跑

`micropython/sound_bottle/` 下的代码最终跑在 STM32 的 MicroPython 上，堆内存只有 186 KB 左右。提交前留意几点：

- 不要一次性把整个音频读进内存，分块读写，单块不超过 2 KB（上传）或 8 KB（下载）。
- 不要在循环里反复创建 `SSLContext` 或开关 TLS，会造成堆碎片，详见 [docs/troubleshooting.md](docs/troubleshooting.md)。
- 引脚一律用 STM32 原生名（如 `PC13`、`PC5`），不要用 `Pin('D8')`，它会占用串口终端。
- 同一份模块在 CPython 测试里也会被导入，不要在模块顶层直接 `import machine`，需要时放进 `try/except` 或函数内部。

### 2. 保持服务端零第三方依赖

`server/` 下只用 Python 3.8+ 标准库。这样在树莓派或刚装好系统的 VPS 上拷贝就能跑。如果确实需要新依赖，请先开 Issue 讨论。

### 3. 改了协议要同步改文档和测试

涉及 MQTT 主题、`cmd` 动作或 HTTP 接口的改动，需要同时更新 [docs/architecture.md](docs/architecture.md) 里对应的表格，并在 `tests/test_sound_bottle.py` 里补用例。

### 4. 不要提交运行数据和隐私信息

下列内容已在 `.gitignore` 里，提交前仍建议用 `git status` 看一眼：

- `*.db`、`*.db-wal`、`*.wav`、`*.csv` 等本地运行产物
- 真实服务器 IP、私有域名、SSH 别名、MQTT 账号密码
- 家里或公司的精确 GPS 坐标。测试和示例请使用公开地标坐标，文档里的 IP 使用 `203.0.113.x` 这类示例地址

### 5. 提交前跑全量验收

```bash
./scripts/sound_bottle.sh verify
```

它会依次做 Python 语法编译、前端 JS 语法检查和 `pytest`。三项都过再发 PR，GitHub Actions 里跑的是同一条命令。

## 分支与提交信息

- 功能或修复从 `main` 切出短分支，例如 `fix/tts-wait-callback`、`feat/multi-pending-queue`。
- 提交信息写清楚改了什么、为什么改，中英文都可以，例如 `Fix UFS append offset by seeking to end before write`。

## 提 Issue 时请附上

1. 载板丝印版本（V1.0 或 V1.1）和 MicroPython 固件版本。
2. `S201`、`S501`、`S502` 的实际位置，是否插了 TF 卡和彩屏扩展板。
3. 完整串口输出，以及 `./scripts/sound_bottle.sh verify` 的结果。
4. 问题出现在录音、上传、下载还是播放哪个环节。
