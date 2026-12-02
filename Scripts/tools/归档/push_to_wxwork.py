# -*- coding: utf-8 -*-
"""企微智能表格推送脚本 —— P1 阶段。

用途：
    把电子病历的诊断等字段推送到企微智能表格 webhook。
    独立脚本，不影响 API 主体；推送失败只告警不阻断。

字段映射（企微智能表 schema）：
    fwLX3k  初步诊断        — 诊断数组用换行拼接（无标点）
    f04Gwj  接诊日期        — 毫秒时间戳
    fsQUnr  客户姓名        — 姓名
    ffFwIh  登记号          — 登记号

用法：
    # 单条推送（走上游接口 + 解析器）
    python Scripts/tools/push_to_wxwork.py --adm-id 3701060

    # 从已解析的 JSON 批量推送
    python Scripts/tools/push_to_wxwork.py --batch data/output/解析结果.json

配置：
    config/settings.json 中增加 wxwork_webhook_url 字段；
    含 key，敏感，不入仓。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------- 路径补丁
# 确保 Scripts 包可 import，无论从哪个目录启动
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import requests

SETTINGS_FILE = ROOT / "config" / "settings.json"
LOG_DIR = ROOT / "logs" / "push"
ERROR_LOG = ROOT / "logs" / "error" / "push_error.log"


# ---------------------------------------------------------------- 日志

def configure_logging(debug=False):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    ERROR_LOG.parent.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("push_wxwork")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s [%(filename)s:%(lineno)d] %(message)s"
    )

    run = logging.FileHandler(LOG_DIR / "push.log", encoding="utf-8")
    run.setLevel(logging.DEBUG)
    run.setFormatter(fmt)
    logger.addHandler(run)

    err = logging.FileHandler(ERROR_LOG, encoding="utf-8")
    err.setLevel(logging.ERROR)
    err.setFormatter(fmt)
    logger.addHandler(err)

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.DEBUG if debug else logging.INFO)
    console.setFormatter(fmt)
    logger.addHandler(console)

    return logger


# ---------------------------------------------------------------- 企微推送

def _to_millis(date_str: str | None) -> str | None:
    """YYYY-MM-DD[ HH:MM] → 毫秒时间戳（字符串）。"""
    if not date_str:
        return None
    try:
        # 兼容 YYYY-MM-DD 和 YYYY-MM-DD HH:MM
        dt = datetime.fromisoformat(date_str)
        ts = int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)
        return str(ts)
    except (ValueError, TypeError):
        return None


def _build_payload(record: dict) -> dict:
    """把解析结果 dict 转企微 webhook 的 add_records payload。"""
    diagnosis = record.get("诊断") or []
    diagnosis_text = "\n".join(diagnosis) if diagnosis else ""

    date_ms = _to_millis(record.get("就诊时间") or record.get("日期"))

    values: dict = {
        "fwLX3k": diagnosis_text,  # 初步诊断
    }

    if date_ms:
        values["f04Gwj"] = date_ms

    name = record.get("姓名")
    if name and name not in ("【姓名】",):
        values["fsQUnr"] = name

    adm_no = record.get("登记号")
    if adm_no and adm_no not in ("【登记号】",):
        values["ffFwIh"] = adm_no

    return {
        "schema": {},
        "add_records": [{"values": values}],
    }


def push_record(webhook_url: str, record: dict, timeout: int = 10,
                retry: int = 2, logger=None) -> bool:
    """推送单条记录到企微智能表。失败返回 False，记录日志。"""
    log = logger or logging.getLogger("push_wxwork")
    payload = _build_payload(record)
    name = record.get("姓名", "未知")
    adm_no = record.get("登记号", "未知")

    for attempt in range(retry + 1):
        try:
            resp = requests.post(
                webhook_url,
                json=payload,
                timeout=timeout,
                headers={"Content-Type": "application/json"},
            )
            if resp.status_code == 200:
                log.info("推送成功: 姓名=%s 登记号=%s 诊断条数=%d",
                          name, adm_no, len(record.get("诊断") or []))
                return True
            else:
                log.warning("推送返回非200: status=%d body=%s (第%d次)",
                            resp.status_code, resp.text[:200], attempt + 1)
        except requests.exceptions.Timeout:
            log.warning("推送超时(第%d次): 姓名=%s", attempt + 1, name)
        except requests.exceptions.ConnectionError:
            log.warning("推送连接失败(第%d次): 姓名=%s", attempt + 1, name)
        except Exception as exc:  # noqa: BLE001
            log.error("推送异常: %s: %s", type(exc).__name__, exc, exc_info=True)
            break  # 非网络类异常不重试

        if attempt < retry:
            time.sleep(1 + attempt)

    log.error("推送最终失败: 姓名=%s 登记号=%s", name, adm_no)
    return False


# ---------------------------------------------------------------- 单条（走 API）

def push_single(adm_id: str, logger) -> bool:
    """单条推送：调上游接口 → 解析 → 推送。"""
    from Scripts.clients.emr_center import EmrCenterClient, EmrCenterError
    from Scripts.lib.emr_parser import parse_html

    if not SETTINGS_FILE.exists():
        logger.error("settings.json 不存在，无法读取配置")
        return False

    settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    webhook_url = settings.get("wxwork_webhook_url", "")
    if not webhook_url or "<" in webhook_url:
        logger.error("wxwork_webhook_url 未配置或仍是占位符，请在 settings.json 中填入企微 webhook URL")
        return False

    client = EmrCenterClient.from_settings(SETTINGS_FILE)
    try:
        logger.info("拉取 adm_id=%s 的病历...", adm_id)
        doc_id, html = client.get_first_emr_html(adm_id=adm_id)
        logger.info("解析中... doc_id=%s", doc_id)
        record = parse_html(html, source_file=f"doc_{doc_id}")
    except EmrCenterError as exc:
        logger.error("拉取失败: %s", exc)
        return False
    except Exception as exc:  # noqa: BLE001
        logger.error("解析失败: %s: %s", type(exc).__name__, exc, exc_info=True)
        return False
    finally:
        client.close()

    return push_record(webhook_url, record, logger=logger)


# ---------------------------------------------------------------- 批量（从已解析 JSON）

def push_batch(json_file: str, logger) -> tuple[int, int]:
    """从 parse_samples 输出的 JSON 批量推送。返回 (成功数, 失败数)。"""
    if not SETTINGS_FILE.exists():
        logger.error("settings.json 不存在")
        return 0, 0

    settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    webhook_url = settings.get("wxwork_webhook_url", "")
    if not webhook_url or "<" in webhook_url:
        logger.error("wxwork_webhook_url 未配置")
        return 0, 0

    data = json.loads(Path(json_file).read_text(encoding="utf-8"))
    records = data.get("记录", [])
    if not records:
        logger.error("JSON 无记录可推送")
        return 0, 0

    ok = fail = 0
    for i, rec in enumerate(records, 1):
        logger.info("推送 %d/%d: %s (%s)", i, len(records),
                    rec.get("姓名", "?"), rec.get("登记号", "?"))
        if push_record(webhook_url, rec, logger=logger):
            ok += 1
        else:
            fail += 1
        time.sleep(0.3)  # 企微 webhook 限流保护

    logger.info("批量推送完成: 成功=%d 失败=%d 总计=%d", ok, fail, len(records))
    return ok, fail


# ---------------------------------------------------------------- 入口

def main():
    parser = argparse.ArgumentParser(description="推送电子病历诊断到企微智能表")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--adm-id", help="单条推送：就诊 id（走上游接口）")
    group.add_argument("--batch", help="批量推送：已解析的 JSON 文件路径")
    parser.add_argument("--debug", action="store_true", help="控制台 DEBUG 日志")
    args = parser.parse_args()

    logger = configure_logging(args.debug)

    if args.adm_id:
        success = push_single(args.adm_id, logger)
        return 0 if success else 1
    elif args.batch:
        ok, fail = push_batch(args.batch, logger)
        return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
