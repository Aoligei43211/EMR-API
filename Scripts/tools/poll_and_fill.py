# -*- coding: utf-8 -*-
"""轮询业务智能表格：只填了登记号的行 → 自动定性日期 → 回填诊断。

业务表约定（business 表由 init_business_sheet.py 创建）：
    - 业务员只填「登记号」，不填日期；
    - 程序负责判断这次是哪一个就诊日期，并回写「上级-接诊日期」（分组列）；
    - 回填「初步诊断」，顺带补「客户姓名」「年龄」（空着才填）。

日期判断策略（--strategy）：
    latest（默认）  多个就诊日期时取最近一次
    unique          只有一个就诊日期才处理，多个则跳过并记录候选
    earliest        多个时取最早一次
    行内「上级-接诊日期」已有值时，优先用行内值，不再推断。

用法：
    python Scripts/tools/poll_and_fill.py                # 60 秒轮询
    python Scripts/tools/poll_and_fill.py --once         # 跑一轮
    python Scripts/tools/poll_and_fill.py --strategy latest --interval 30

幂等：初步诊断非空的行走跳过，不会重复覆盖。
日期校验：行内日期先归一成 YYYY-MM-DD；`2026/1003` 这类非法值就地告警跳过，
          不打到 API 上（也不猜日期）。
就诊ID：列存在才回填（业务表没有该列），值取 API 响应的 `请求.adm_id`。
409：同日多条就诊都有病历、无法唯一锁定时，API 返回 409 + candidates。
     程序**不写诊断列**（避免把「待确认」写进医疗字段），行保持空白，
     日志打 `[待人工确认]` + 候选就诊ID + 候选日期，并在本轮汇总里计数，
     下一轮仍会重试，绝不静默丢弃。
日志：logs/poll_and_fill.log，只记条数/登记号/日期/行号，不记诊断原文。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Scripts.clients.cus_info import CusInfoClient, CusInfoError, normalize_date
from Scripts.clients.wxwork_openapi import WeworkOpenApiClient, WeworkOpenApiError

SETTINGS_FILE = ROOT / "config" / "settings.json"
LOG_DIR = ROOT / "logs"
LOG_FILE = LOG_DIR / "poll_and_fill.log"

COL_REG_NO = "登记号"
COL_DIAG = "初步诊断"
COL_DATE = "上级-接诊日期"
COL_NAME = "客户姓名"
COL_AGE = "年龄"
# 就诊ID 是可选列：业务表（init_business_sheet.py 建的那张）没有这一列，
# 旧的 5 列表（init_wxwork_sheet.py 建的那张）有。运行时先读列名，
# 有才写——往不存在的列名写会让整批 update_records 失败。
COL_ADM_ID = "就诊ID"

API_KEY_DIAG = "诊断"
API_KEY_NAME = "姓名"
API_KEY_AGE = "年龄"

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"


class EmrApiError(Exception):
    """API 返回非 200：带状态码与 detail，供调用方分层处理。"""

    def __init__(self, status: int, detail: str = "",
                 candidates: list[dict] | None = None) -> None:
        super().__init__(f"API {status}: {detail}" if detail else f"API {status}")
        self.status = status
        self.detail = detail
        self.candidates = candidates or []


class NeedsManualConfirmation(EmrApiError):
    """409：同一登记号同一天有多条就诊都有病历，程序不能替人挑。

    业务表上没有诊断 = 仍待处理，行保持空白，等人工确认后再填；
    写「待人工确认」进诊断列会把医疗字段污染成非诊断文本，故不写。
    """


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO, format=LOG_FORMAT,
        handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8"),
                  logging.StreamHandler(sys.stdout)],
    )


def load_settings() -> dict:
    if not SETTINGS_FILE.exists():
        raise SystemExit(f"找不到 {SETTINGS_FILE}")
    return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))


def cell_text(value) -> str:
    """get_records 的单元格 → 纯文本。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list) and value:
        first = value[0]
        if isinstance(first, dict):
            return (first.get("text") or first.get("name") or "").strip()
        return str(first).strip()
    if isinstance(value, dict):
        return (value.get("text") or "").strip()
    return str(value).strip()


def is_empty(value) -> bool:
    if value in (None, "", [], {}):
        return True
    return not cell_text(value)


# 逻辑列 → 表里可能的列名（先命中先用）。缺失的列一律不写：
# 企微 update_records 遇到不存在的列名会整批报 2022004，一行写不进去。
COL_ALIASES = {
    "date": (COL_DATE, "接诊日期"),
    "name": (COL_NAME, "姓名"),
    "age": (COL_AGE,),
    "adm_id": (COL_ADM_ID,),
}


def resolve_columns(titles: set[str]) -> dict[str, str]:
    """按表里实际存在的列名，解析出逻辑列 → 真实列名。缺的列不出现在结果里。"""
    cols: dict[str, str] = {}
    for key, candidates in COL_ALIASES.items():
        for title in candidates:
            if title in titles:
                cols[key] = title
                break
    return cols


def extract_adm_id(body: dict) -> str:
    """从 API 响应里取就诊 id。

    真源是 body["请求"]["adm_id"]（main.py 构造 EmrResponse 时写在 请求
    上下文里），顶层没有「就诊ID」字段——所以不能 body.get("就诊ID")。
    """
    req = body.get("请求")
    if isinstance(req, dict):
        return str(req.get("adm_id") or "").strip()
    return ""


def normalize_row_date(raw: str) -> str:
    """把行内日期转成 YYYY-MM-DD；非法格式抛 ValueError（由调用方告警跳过）。

    为什么要这一步：表格是人手填的，形如 2026/1003、2026.10.04 的值都会
    原样打到 API 上，API 直接 400。这里先校验，坏值就地拦下并告警，
    而不是猜一个日期（医疗数据不猜）。
    """
    return normalize_date(raw)


def resolve_date(reg_no: str, row_date: str, cus: CusInfoClient,
                 strategy: str) -> tuple[str | None, list[str]]:
    """返回 (采用的日期, 候选日期列表)。取不到日期时第一项为 None。

    两侧日期都先归一成 YYYY-MM-DD：行内值来自人工填写，登记号服务返回
    的 adm_date 也实测存在多种写法，不归一就会出现「多一个候选」的假象。
    """
    if row_date:
        return row_date, []
    try:
        rows = cus.list_admissions(reg_no)
    except CusInfoError as exc:
        logging.warning(f"    登记号服务失败: {exc}")
        return None, []

    dates: list[str] = []
    for r in rows:
        raw = str(r.get("adm_date") or "").strip()
        if not raw:
            continue
        try:
            dates.append(normalize_date(raw))
        except ValueError:
            logging.warning(f"    登记号服务返回无法识别的日期，已忽略: {raw}")
    dates = sorted(set(dates))
    if not dates:
        logging.info("    该登记号无任何就诊记录")
        return None, []
    if len(dates) == 1:
        return dates[0], dates
    if strategy == "latest":
        return dates[-1], dates
    if strategy == "earliest":
        return dates[0], dates
    logging.info(f"    有 {len(dates)} 个就诊日期，unique 策略跳过: {', '.join(dates)}")
    return None, dates


def fetch_emr(emr_api_base: str, adm_no: str, adm_date: str,
              timeout: int = 60) -> dict | None:
    """调 API。网络失败返回 None；非 200 抛 EmrApiError（409 抛子类）。

    非 200 必须抛而不是返回 None：原先 409 被当成「无诊断」静默跳过，
    业务员在表里看不到任何痕迹，这行会永远停在待处理。
    """
    url = f"{emr_api_base.rstrip('/')}/api/v1/emr"
    try:
        resp = requests.get(url, params={"adm_no": adm_no, "date": adm_date},
                            timeout=timeout)
    except requests.exceptions.RequestException as exc:
        logging.warning(f"    API 请求失败: {exc}")
        return None
    if resp.status_code != 200:
        try:
            payload = resp.json()
        except ValueError:
            payload = {}
        detail = str(payload.get("detail", "") or resp.text)[:160]
        if resp.status_code == 409:
            raise NeedsManualConfirmation(
                resp.status_code, detail, payload.get("candidates") or [])
        raise EmrApiError(resp.status_code, detail)
    try:
        return resp.json()
    except ValueError:
        logging.warning("    API 返回非 JSON")
        return None


def run_once(client: WeworkOpenApiClient, cus: CusInfoClient, emr_api_base: str,
             docid: str, sheet_id: str, strategy: str) -> tuple[int, int]:
    """跑一轮，返回 (待处理行数, 成功回填行数)。"""
    try:
        records = client.get_records(docid, sheet_id)
    except WeworkOpenApiError as exc:
        logging.error(f"get_records 失败: {exc}")
        return 0, 0

    # 列名必须按表里实际存在的取：往不存在的列名写，整批 update 会直接
    # 2022004 field not exists 全灭（日期列在两套表里名字就不一样）。
    try:
        titles = {f.get("field_title") for f in client.list_fields(docid, sheet_id)}
    except WeworkOpenApiError as exc:
        logging.error(f"读列名失败，本轮跳过: {exc}")
        return 0, 0
    cols = resolve_columns(titles)
    if "date" not in cols:
        logging.warning("表里没有日期列（上级-接诊日期/接诊日期），回填只写诊断")
    logging.info(f"列映射: {cols}")

    pending = []
    for r in records:
        vals = r.get("values") or {}
        rid = r.get("record_id")
        if not rid:
            continue
        if cell_text(vals.get(COL_REG_NO)) and is_empty(vals.get(COL_DIAG)):
            pending.append(r)

    if not pending:
        logging.info(f"本轮 {len(records)} 行，无待处理 ✅")
        return 0, 0

    logging.info(f"本轮 {len(records)} 行，待处理 {len(pending)} 行")
    updates: list[dict] = []
    success = 0
    manual = 0

    for r in pending:
        vals = r.get("values") or {}
        reg_no = cell_text(vals.get(COL_REG_NO))
        date_col = cols.get("date")
        raw_date = cell_text(vals.get(date_col)) if date_col else ""
        logging.info(f"  {r['record_id']} 登记号={reg_no} 行内日期={raw_date or '-'}")

        row_date = ""
        if raw_date:
            try:
                row_date = normalize_row_date(raw_date)
            except ValueError:
                logging.warning(
                    f"    行内日期 {raw_date!r} 不是合法日期，跳过（表格里人工填的格式"
                    f"问题，不是代码问题）：请把该格改成 2026-10-03 这类写法")
                continue
            if row_date != raw_date:
                logging.info(f"    行内日期已归一: {raw_date!r} → {row_date}")

        adm_date, candidates = resolve_date(reg_no, row_date, cus, strategy)
        if not adm_date:
            logging.info("    → 未确定日期，跳过")
            continue

        try:
            body = fetch_emr(emr_api_base, reg_no, adm_date)
        except NeedsManualConfirmation as exc:
            # 409：同日多条就诊都有病历，程序不替人挑，也不写诊断列
            cands = "；".join(
                f"{c.get('adm_id')}({c.get('adm_date', '')})"
                for c in exc.candidates
            ) or "未返回候选"
            logging.warning(
                f"    [待人工确认] 同日 {len(exc.candidates)} 条就诊均有病历，"
                f"该行保持空白，需人工确认：{cands}")
            manual += 1
            continue
        except EmrApiError as exc:
            logging.warning(f"    API {exc.status}: {exc.detail}")
            continue
        if body is None:
            continue

        diagnoses = body.get(API_KEY_DIAG) or []
        if not diagnoses:
            logging.info("    → 无诊断（可能无病历），跳过")
            continue

        adm_id = extract_adm_id(body)
        fill: dict[str, str] = {COL_DIAG: " / ".join(str(d) for d in diagnoses)}
        if date_col:
            fill[date_col] = adm_date
        if cols.get("adm_id") and adm_id:
            fill[cols["adm_id"]] = adm_id
        name = (body.get(API_KEY_NAME) or "").strip()
        age = str(body.get(API_KEY_AGE) or "").strip()
        if name and cols.get("name") and is_empty(vals.get(cols["name"])):
            fill[cols["name"]] = name
        if age and cols.get("age") and is_empty(vals.get(cols["age"])):
            fill[cols["age"]] = age

        updates.append({"record_id": r["record_id"], "values": fill})
        success += 1
        # 日志不写诊断原文（可能被转发）：只记条数 + 登记号 + 日期 + 行号
        logging.info(f"    → 日期={adm_date} 就诊ID={adm_id or '-'} "
                     f"诊断条数={len(diagnoses)} 行={r['record_id']}")

    if updates:
        try:
            client.update_records(docid, sheet_id, updates)
            logging.info(f"回填 {len(updates)} 行 ✅")
        except WeworkOpenApiError as exc:
            logging.error(f"update_records 失败: {exc}")
            return len(pending), 0

    if manual:
        logging.warning(f"本轮另有 {manual} 行待人工确认（同日多条病历），"
                        f"已保持空白并逐行打印候选，下一轮继续重试")
    return len(pending), success


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="轮询业务表，按登记号回填诊断")
    parser.add_argument("--interval", type=int, default=60, help="轮询间隔秒（默认 60）")
    parser.add_argument("--once", action="store_true", help="只跑一轮")
    parser.add_argument("--strategy", choices=["unique", "latest", "earliest"],
                        default="latest",
                        help="一个登记号多个就诊日期时如何选（默认 latest）")
    parser.add_argument("--docid", help="临时指定 docid（默认取 settings 的 biz_docid）")
    parser.add_argument("--sheet-id", help="临时指定子表 id（默认取 settings 的 biz_sheet_id）")
    args = parser.parse_args(argv)

    setup_logging()
    settings = load_settings()
    corpid = settings.get("wxwork_corpid")
    corpsecret = settings.get("wxwork_corpsecret")
    docid = args.docid or settings.get("biz_docid") or settings.get("wxwork_docid")
    sheet_id = args.sheet_id or settings.get("biz_sheet_id") or settings.get("wxwork_sheet_id")
    emr_api_base = settings.get("emr_api_base", "http://127.0.0.1:8000")

    missing = [k for k, v in (("wxwork_corpid", corpid),
                              ("wxwork_corpsecret", corpsecret),
                              ("biz_docid", docid),
                              ("biz_sheet_id", sheet_id)) if not v]
    if missing:
        logging.error(f"缺少配置: {', '.join(missing)}")
        return 1

    client = WeworkOpenApiClient(corpid=corpid, corpsecret=corpsecret)
    cus = CusInfoClient.from_settings(SETTINGS_FILE)
    logging.info(f"轮询启动 interval={args.interval}s strategy={args.strategy} "
                 f"emr_api={emr_api_base}")
    logging.info(f"biz_docid={docid[:16]}... sheet={sheet_id}")

    if args.once:
        pending, ok = run_once(client, cus, emr_api_base, docid, sheet_id, args.strategy)
        return 0 if ok == pending else 1

    round_no = 0
    try:
        while True:
            round_no += 1
            logging.info(f"--- 第 {round_no} 轮 {datetime.now().strftime('%H:%M:%S')} ---")
            try:
                run_once(client, cus, emr_api_base, docid, sheet_id, args.strategy)
            except Exception as exc:  # 单轮异常不终止常驻
                logging.error(f"第 {round_no} 轮异常: {exc}", exc_info=True)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        logging.info("收到 Ctrl+C，退出")
    finally:
        cus.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
