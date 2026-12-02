# Ubuntu 22.04 部署说明

## 包内结构

```
emr-api-ubuntu22/
├── Scripts/                     # API、解析器、企微客户端、轮询/建表脚本
├── config/
│   └── settings.example.json    # 配置样例（settings.json 需单独放入）
├── deploy/linux/
│   ├── install.sh               # 一键安装
│   ├── emr-api.service          # API 服务单元
│   ├── emr-poll.service         # 轮询服务单元
│   └── README.md                # 本文件
├── requirements-prod.txt        # 服务器只装这三项
├── requirements.txt             # 全量依赖（含测试，服务器不用）
└── README.md                    # 项目说明
```

> 生产包不含 `Scripts/bot/`（长连接，已弃用）和 `Scripts/tools/归档/`（webhook 写表，已弃用）；
> 根目录 README 的目录树是开发仓库视角，服务器上不需要这两块。

## 前置条件

1. 服务器能访问内网 `<内网客户中心地址>:9050`（客户中心）与 `<登记号服务地址>:8082`（登记号服务）。
2. 服务器能访问公网 `qyapi.weixin.qq.com:443`（企微接口）。
3. Ubuntu 22.04 自带 Python 3.10，满足要求；需要 `sudo`。
4. 本机出网 IP 已加入企微自建应用「企业可信 IP」，否则写表报 `60020`。

## 首次部署

1. 传包并解压：

```bash
scp emr-api-ubuntu22.tar.gz root@<服务器IP>:/root/
ssh root@<服务器IP>
mkdir -p /opt/emr-api && tar -xzf /root/emr-api-ubuntu22.tar.gz -C /opt/emr-api --strip-components=1
```

2. 准备配置（二选一）：

```bash
# 方式 A：从本机直接拷真实配置（推荐，凭证不落包）
scp config/settings.json root@<服务器IP>:/opt/emr-api/config/settings.json

# 方式 B：在服务器上按样例手填
cp /opt/emr-api/config/settings.example.json /opt/emr-api/config/settings.json
vi /opt/emr-api/config/settings.json
```

3. 执行安装（会建用户、装依赖、注册并启动两个 systemd 服务）：

```bash
sudo bash /opt/emr-api/deploy/linux/install.sh
```

4. 验证：

```bash
systemctl status emr-api emr-poll --no-pager
curl -s http://127.0.0.1:8000/health
tail -n 20 /opt/emr-api/logs/poll_and_fill.log
```

预期：`/health` 返回 `{"status":"ok",...}`；轮询日志出现「本轮 N 行，无待处理 ✅」；
发一条真实请求能拿到诊断，说明内网与配置都通。

5. 手工跑一轮（可选，验证单次链路）：

```bash
sudo -u emr /opt/emr-api/.venv/bin/python /opt/emr-api/Scripts/tools/poll_and_fill.py --once
```

## 日常运维

```bash
systemctl restart emr-api emr-poll     # 改完配置后重启
journalctl -u emr-api -n 100 --no-pager
journalctl -u emr-poll -n 100 --no-pager
tail -f /opt/emr-api/logs/poll_and_fill.log
```

改配置只改 `/opt/emr-api/config/settings.json`，改完 `systemctl restart emr-api emr-poll`。

## 注意

1. **只能跑一个轮询实例**，多开会重复调接口、重复写表。
2. API 只监听 `127.0.0.1:8000`；若别的系统要调用，再改 unit 里的 `--host` 并加防火墙白名单，接口本身无鉴权。
3. 换服务器后必须重新确认企微「可信 IP」，这是最常见的 60020 来源。
4. 首次装完如果轮询报 `settings.json 找不到`，检查 `/opt/emr-api/config/settings.json` 是否存在且属主为 `emr`。
