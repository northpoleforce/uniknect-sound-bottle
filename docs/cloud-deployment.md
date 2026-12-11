# 云端 HTTPS 服务部署指南

> **部署边界：**云脚本要求每次显式选择附加 Broker：指定 `host:port` 或用 `none` 关闭；省略会在远程操作前失败。本机 Broker 仍为 `127.0.0.1:1883`（SOS 可通过环境变量修改）。升级前请核对现有服务和设备使用的 Broker，选择 `none` 可能导致仍依赖原附加 Broker 的设备断联；使用公共 Broker 时只能传输无敏感信息的模拟数据。设备固件可能仍有公共 Broker 默认值，需单独检查并修改。HTTP API 没有内建身份认证，HTTPS 和环回后端并不提供访问控制；仅在可信网络或 VPN 中使用，公开访问前须另行配置并验证认证、授权和 MQTT 安全通道。共存代理片段拒绝 Nginx 接收到的明文 HTTP；若 TLS 在上游终止，需自行设计并验证安全的代理配置。部署脚本会修改远端配置、重启服务并重载 Nginx，请先检查现有站点及备份。


> **安全风险：**HTTP API 没有内建身份认证；因设备固件的 TLS 主机名校验尚未证实，设备 HTTP(S) 数据连接当前已禁用。默认 MQTT 使用明文公共 Broker，且不受此限制，录音和位置可能被读取或伪造。部署前须自行实现访问控制、证书验证及 MQTT 认证和加密传输。

要把看板发布到公网，同时让手机和电脑浏览器启用 `navigator.mediaDevices.getUserMedia()` 麦克风录音权限，并让 4G 开发板稳定通过 HTTPS 上传下载音频，需要一台带公网 IP 的 Linux 主机（推荐 Ubuntu 22.04 / 24.04 或 Debian 12）。

本项目目前用于可信环境中的原型演示。HTTP 接口没有鉴权；设备 HTTP(S) 数据连接已禁用；MQTT 默认不加密且可能连接公共 Broker。HTTPS 证书本身不能弥补这些限制，部署公网或处理真实录音和坐标前，请先实现身份认证、证书验证、MQTT 加密和访问控制。

文中的 `203.0.113.10` 和 `203-0-113-10.sslip.io` 均为 RFC 5737 示例地址，操作时替换为你的真实公网 IP 与域名。

## 1. 服务器前置条件

放行云主机安全组及系统防火墙的以下入站端口：

- `80/tcp`：Let's Encrypt 证书校验与 HTTP 自动跳转 HTTPS
- `443/tcp`：Nginx HTTPS 看板访问、设备 4G HTTPS 音频上传与 Range 下载
- MQTT 端口：仅向经过授权的设备网络开放，不暴露匿名或明文监听。

登录服务器安装基础组件（后端本身纯标准库运行，不需要 `pip` 装任何包）：

```bash
sudo apt update
sudo apt install -y python3 nginx certbot python3-certbot-nginx mosquitto rsync
```

为设备配置独立 MQTT 凭据、主题 ACL 和加密通道，并先验证设备端与服务端均可安全连接。设备 HTTPS 当前已禁用；参阅[快速上手](quickstart.md#3-配置目标服务端地址)确认恢复条件，在完成适配前只在隔离网络中使用模拟数据。

重启 Mosquitto 并确认 1883 端口在监听：

```bash
sudo systemctl enable --now mosquitto
ss -tlnp | grep 1883
```

## 2. 域名解析与 HTTPS 证书

如果手头没有已备案域名，可以直接用免配置的通配解析 `sslip.io`：把公网 IP 中的点换成短横线，例如 `203.0.113.10` 对应 `203-0-113-10.sslip.io`，它会自动解析回这台主机并支持申请 Let's Encrypt 正式证书。

先准备一个基础的 Nginx 站点配置（如 `/etc/nginx/sites-available/sound-bottle`）并链接到 `sites-enabled`：

```nginx
server {
    listen 80;
    server_name 203-0-113-10.sslip.io;

    location /.well-known/acme-challenge/ {
        root /var/www/html;
    }

    location / {
        return 302 https://$host$request_uri;
    }
}

server {
    listen 443 ssl http2;
    server_name 203-0-113-10.sslip.io;

    ssl_certificate /etc/letsencrypt/live/203-0-113-10.sslip.io/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/203-0-113-10.sslip.io/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;

    include /etc/nginx/snippets/quectel-coexist-*.conf;
}
```

如果首次建站还没有证书，先临时用 `certbot certonly --webroot -w /var/www/html -d 203-0-113-10.sslip.io` 签出证书，再启用上面的 443 server 块。

## 3. 一键部署后端与 Nginx 路由

确保本地机器能免密 SSH 登录服务器（例如在 `~/.ssh/config` 中配好别名 `my-vps`），在仓库根目录执行：

```bash
./scripts/deploy_sound_bottle_cloud.sh my-vps 203.0.113.10 203-0-113-10.sslip.io none
```

脚本执行以下动作：

1. 本地编译检查相关 Python 模块，并用 `node --check` 校验 `web/sound_bottle.html` 内联 JS 语法。
2. 通过 `rsync` 仅同步服务端代码、看板、vendored Leaflet 静态库及共享的 `sb_config.py` / `sb_geo.py` 到远端 `/opt/quectel-sound-bottle`。
3. 检查本地端口 `127.0.0.1:8095` 是否被其他非本服务进程占用（可通过环境变量 `BOTTLE_BIND_PORT` 调整端口，`BOTTLE_BASE_PATH` 调整挂载子路径）。
4. 写入 `quectel-sound-bottle.service` 守护进程和独立 Nginx 片段 `/etc/nginx/snippets/quectel-coexist-sound-bottle.conf`（内含 `client_max_body_size 8m` 以允许上传较长的浏览器录音）。如果 `nginx -t` 校验失败，脚本会自动回滚原配置，不破坏主机上已运行的其他服务。
5. 重启服务、重载 Nginx，并对 `https://<domain>/bottle/` 与 `/bottle/api/health` 做公网验活。

## 4. 校验音频流、Range 分段与设备对接

部署完成后，用宿主机验活脚本检查完整公网接口：

```bash
python3 tools/verify_sound_bottle.py --https-url https://203-0-113-10.sslip.io/bottle/
```

也可以手动测试 RFC 7233 `Range` 206 响应（开发板下载音频依赖此能力）：

```bash
curl -4 -fsSI -H "Range: bytes=0-1023" https://203-0-113-10.sslip.io/bottle/api/capsules/cap_demo_morning/audio.wav
```

正常情况下响应头会包含 `HTTP/2 206`、`content-length: 1024` 和 `content-range: bytes 0-1023/67244`。

最后把 `micropython/sound_bottle/sb_config.py` 中的 `cloud_host` 改成你的域名、`mqtt_broker` 改成你的服务器公网 IP，重新运行 `./scripts/sound_bottle.sh flash`，等待约 15 秒刷新网页看板，右上角设备下拉框即可看到真机 `sound_bottle_01 [真机在线]`。

## 5. 日常运维与数据备份

服务端运行日志查看：

```bash
journalctl -u quectel-sound-bottle -f
```

所有胶囊元数据和真实录音文件集中在 `/opt/quectel-sound-bottle/data/` 下：

- `/opt/quectel-sound-bottle/data/sound_bottle.db`：SQLite WAL 数据库
- `/opt/quectel-sound-bottle/data/audio/*.wav`：已规范化为 8 kHz 单声道的真实 WAV 音频文件

备份时先停服务以获得一致的 SQLite 数据库和录音快照，再归档整个 `/opt/quectel-sound-bottle/data/` 目录，完成后启动服务。CSV 导出只保留表格记录，不包含录音文件。
