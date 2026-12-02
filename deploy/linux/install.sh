#!/usr/bin/env bash
# 电子病历聚合 API —— Ubuntu 22.04 一键安装脚本
# 用法：把整包放到服务器任意目录解压后执行
#   sudo bash deploy/linux/install.sh
#
# 可选环境变量：
#   APP_DIR    安装目录（默认 /opt/emr-api）
#   RUN_USER   运行用户（默认 emr）
#   REQ_FILE   依赖清单（默认 requirements-prod.txt；
#              离线装不上 uvicorn[standard] 时可改成 requirements-prod-lite.txt）
#   WHEELHOUSE 离线 wheel 目录（默认 包根目录/wheelhouse；存在即自动走离线）
#   DEBS_DIR   离线 deb 目录（默认 包根目录/debs；缺 python3-venv 时用）
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/emr-api}"
RUN_USER="${RUN_USER:-emr}"
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REQ_FILE="${REQ_FILE:-requirements-prod.txt}"
WHEELHOUSE="${WHEELHOUSE:-$SOURCE_DIR/wheelhouse}"
DEBS_DIR="${DEBS_DIR:-$SOURCE_DIR/debs}"

if [[ $EUID -ne 0 ]]; then
    echo "[x] 请用 sudo 运行：sudo bash deploy/linux/install.sh" >&2
    exit 1
fi

# ---------------------------------------------------------------- 1. 系统依赖
# 全程只用 python3：健康检查也改用 python3 urllib，不再依赖 curl。
if ! command -v python3 >/dev/null 2>&1; then
    echo "[x] 系统里没有 python3。Ubuntu 22.04 本应自带；若被精简过，" >&2
    echo "    请先用 apt 或 debs/ 里的离线包装上 python3 再执行本脚本。" >&2
    exit 1
fi

# 这里只确认 python3 存在且版本够；venv 能力在第 5 步建环境时按四级兜底处理
# （Ubuntu 22.04 默认没有 python3-venv，离线时不能用 apt 补）。
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "[x] 需要 Python 3.10+，当前 $(python3 -V)" >&2
    exit 1
fi
echo "[1/6] Python: $(python3 -V)"

# ---------------------------------------------------------------- 2. 运行用户
if ! id "$RUN_USER" >/dev/null 2>&1; then
    useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin "$RUN_USER"
    echo "[2/6] 已创建系统用户 $RUN_USER"
else
    echo "[2/6] 用户 $RUN_USER 已存在"
fi

# ---------------------------------------------------------------- 3. 同步代码
# 支持两种用法：解压到目标目录后原地安装，或解压到 /root 再安装到 APP_DIR。
if [[ "$(cd "$SOURCE_DIR" && pwd -P)" == "$(cd "$APP_DIR" 2>/dev/null && pwd -P || true)" ]]; then
    mkdir -p "$APP_DIR"
    echo "[3/6] 已在目标目录 $APP_DIR，跳过代码同步"
else
    mkdir -p "$APP_DIR"
    tar -C "$SOURCE_DIR" -cf - \
        --exclude=.git --exclude=.venv --exclude=logs --exclude=data \
        --exclude=dist --exclude=__pycache__ --exclude='*.pyc' . \
        | tar -C "$APP_DIR" -xf -
    echo "[3/6] 代码已同步到 $APP_DIR"
fi

# ---------------------------------------------------------------- 4. 配置检查
# 不只查文件存在：占位符（<内网客户中心地址>）没改时 /health 照样绿灯，
# 但每个真实请求都会 502——必须在启动前拦住。
if [[ ! -f "$APP_DIR/config/settings.json" ]]; then
    echo "[x] 缺少 $APP_DIR/config/settings.json" >&2
    echo "    请先把本地 config/settings.json 传到服务器该路径，或用打包脚本的" >&2
    echo "    --with-config 参数重新打包；样例见 config/settings.example.json。" >&2
    exit 1
fi
python3 - "$APP_DIR/config/settings.json" <<'PY'
import json, sys
REQUIRED = ["center_base_url", "cus_info_base_url", "wxwork_corpid",
            "wxwork_corpsecret", "biz_docid", "biz_sheet_id"]
path = sys.argv[1]
try:
    cfg = json.load(open(path, encoding="utf-8"))
except Exception as e:
    sys.exit(f"[x] settings.json 不是合法 JSON: {e}")
missing = [k for k in REQUIRED if not cfg.get(k)]
placeholder = [k for k, v in cfg.items()
               if isinstance(v, str) and "<" in v and ">" in v]
if missing or placeholder:
    if missing:
        print(f"[x] settings.json 必填项为空: {', '.join(missing)}", file=sys.stderr)
    if placeholder:
        print(f"[x] settings.json 仍是样例占位符: {', '.join(placeholder)}", file=sys.stderr)
    sys.exit(1)
print("[4/6] 配置检查通过（必填项齐全，无占位符）")
PY
chmod 600 "$APP_DIR/config/settings.json"
chown "$RUN_USER:$RUN_USER" "$APP_DIR/config/settings.json"

# ---------------------------------------------------------------- 5. 虚拟环境
# 建 venv 的四级兜底（Ubuntu 22.04 默认不带 python3-venv，离线时 apt 补不上）：
#   ① python3 -m venv        —— 系统已装 python3-venv 时走这条
#   ② virtualenv wheel       —— wheelhouse 里自带，它把 pip/setuptools 打包在内部，
#                               不依赖 ensurepip，也不需要 apt
#   ③ debs/ 里的 deb         —— 用户自己放进来的，版本必须与本机 python3.10 精确匹配
#   ④ apt-get install        —— 只有能出网时才可能成功
make_venv() {
    if python3 -c 'import venv, ensurepip' >/dev/null 2>&1; then
        python3 -m venv "$APP_DIR/.venv" && { echo "    方式① python3 -m venv 成功"; return 0; }
    fi

    local vw="" libs=""
    for w in "$WHEELHOUSE"/virtualenv-*.whl; do [[ -f "$w" ]] && vw="$w"; done
    if [[ -n "$vw" ]]; then
        # 把 wheelhouse 里所有 wheel 都挂到 PYTHONPATH 上，virtualenv 的依赖就能导入
        for w in "$WHEELHOUSE"/*.whl; do
            [[ -f "$w" ]] || continue
            libs="${libs:+$libs:}$w"
        done
        if PYTHONPATH="$libs" python3 -m virtualenv --no-download \
                --python /usr/bin/python3 "$APP_DIR/.venv" >/dev/null 2>&1; then
            echo "    方式② virtualenv（wheel 内置 pip）成功"
            return 0
        fi
        echo "    方式② 失败，继续尝试 deb"
    fi

    if [[ -d "$DEBS_DIR" ]] && ls "$DEBS_DIR"/*.deb >/dev/null 2>&1; then
        echo "    方式③ 离线 deb：$DEBS_DIR"
        dpkg -i "$DEBS_DIR"/*.deb >/dev/null 2>&1 || apt-get -f install -y >/dev/null 2>&1 || true
        python3 -m venv "$APP_DIR/.venv" && { echo "    方式③ 成功"; return 0; }
    fi

    if apt-get install -y --no-install-recommends python3-venv python3-pip >/dev/null 2>&1; then
        python3 -m venv "$APP_DIR/.venv" && { echo "    方式④ apt 安装 python3-venv 成功"; return 0; }
    fi

    echo "[x] 四种方式都建不出虚拟环境。" >&2
    echo "    检查：$WHEELHOUSE 里是否有 virtualenv-*.whl（离线包应自带）" >&2
    return 1
}

if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
    make_venv || exit 1
fi
PIP="$APP_DIR/.venv/bin/pip"
if [[ ! -x "$PIP" ]]; then
    echo "[x] 虚拟环境里没有 pip（异常）。删掉 $APP_DIR/.venv 后重跑本脚本。" >&2
    exit 1
fi
if [[ -d "$WHEELHOUSE" ]] && ls "$WHEELHOUSE"/*.whl >/dev/null 2>&1; then
    echo "[5/6] 离线模式：从 $WHEELHOUSE 安装 $REQ_FILE"
    "$PIP" install --no-index --find-links "$WHEELHOUSE" -r "$APP_DIR/$REQ_FILE" -q
else
    echo "[5/6] 在线模式：从 PyPI 安装 $REQ_FILE"
    "$PIP" install --upgrade pip -q
    "$PIP" install -r "$APP_DIR/$REQ_FILE" -q
fi
echo "[5/6] 依赖安装完成"

mkdir -p "$APP_DIR/logs/api" "$APP_DIR/logs/poll" "$APP_DIR/logs/error" "$APP_DIR/logs/parse"
chown -R "$RUN_USER:$RUN_USER" "$APP_DIR/logs" "$APP_DIR/Scripts" "$APP_DIR/.venv"

# ---------------------------------------------------------------- 6. systemd
install -m 644 "$SOURCE_DIR/deploy/linux/emr-api.service" /etc/systemd/system/emr-api.service
install -m 644 "$SOURCE_DIR/deploy/linux/emr-poll.service" /etc/systemd/system/emr-poll.service
sed -i "s#/opt/emr-api#$APP_DIR#g; s#User=emr#User=$RUN_USER#g; s#Group=emr#Group=$RUN_USER#g" \
    /etc/systemd/system/emr-api.service /etc/systemd/system/emr-poll.service

systemctl daemon-reload
systemctl enable --now emr-api.service
sleep 3
systemctl enable --now emr-poll.service
echo "[6/6] 服务已启动"

echo
echo "---- 健康检查（只证明进程活着，不证明能取数）----"
python3 - <<'PY'
import sys, urllib.request
try:
    with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=5) as r:
        print(r.read().decode())
except Exception as e:
    sys.exit(f"[!] /health 未通过: {e}\n    排查：journalctl -u emr-api -n 50 --no-pager")
PY

echo
echo "下一步（真实验收，不通过就是没装好）："
echo "  curl -s 'http://127.0.0.1:8000/api/v1/emr?adm_no=0000000001&date=2026-07-25' | head -c 200"
echo
echo "查看状态：systemctl status emr-api emr-poll --no-pager"
echo "查看日志：tail -f $APP_DIR/logs/poll_and_fill.log"
echo "提醒：把本机出网 IP 加入企微自建应用「企业可信 IP」，否则写表报 60020"
