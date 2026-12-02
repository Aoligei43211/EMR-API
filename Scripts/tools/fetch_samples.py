# -*- coding: utf-8 -*-
"""
fetch_samples.py —— 电子病历 HTML 样本批量拉取工具（一次性/可重复运行）

用途：
    读取候选 TSV 中的就诊 id，依次调用客户中心两个接口
    （queryBlws 取文档 id，getBlwsContent 取 HTML），将原始 HTML
    原样存入指定样本目录（开发阶段不脱敏，见 02 决策 16），并把结构指纹
    （模板 code + 字段标签集合）写入样本索引 CSV，供后续判断模板一致性。

设计约定：
    1. 断点续跑：目标 HTML 文件已存在则跳过该 id，中断后重跑不重复请求。
    2. 原样入库：接口返回的 HTML 原样保存，不做脱敏与重序列化；
       样本仅限本人与 mentor 本地使用，严禁入仓或外发。
       desensitize() 函数保留，供产线侧需要脱敏时启用。
    3. 所有路径基于本文件位置推导，不写死绝对路径，可被 Trae 直接运行。
    4. 日志分级分类：运行日志写 logs/fetch/，报错日志单独写 logs/error/。
    5. 支持打乱候选与目标数量：--limit 按“成功保存份数”计数，
       无病历/失败不占用名额；--shuffle 配合 --seed 可复现抽样。

输入：
    --candidates，默认 <samples-dir>/_candidate_ids.tsv
    （列：id, d, t；含表头，制表符分隔）
输出：
    --samples-dir 下 sample_{adm_id}_{date}_{type}.html
    --index，默认 <samples-dir>/_sample_index.csv
    --log，默认 logs/fetch/sample_fetch.log
    --error-log，默认 logs/error/fetch_error.log（仅 ERROR 及以上）
"""

import argparse
import csv
import json
import logging
import random
import re
import sys
import time
from pathlib import Path

import requests

# ---------------------------------------------------------------- 路径
ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = ROOT / "config" / "settings.json"

# 字段标签关键词（用于结构指纹）
FIELD_KEYWORDS = [
    "主诉", "现病史", "既往史", "过敏史", "体格检查",
    "辅助检查", "诊断", "处理", "医师签名", "就诊时间", "科室",
]

# 脱敏目标：span style 中的 code 标记 -> 占位文本
DESENSITIZE_CODES = {
    "Header_V001_L0040": "【姓名】",
    "Header_V001_L0043": "【登记号】",
}

logger = logging.getLogger("fetch_samples")

# ---------------------------------------------------------------- 配置
with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
    settings = json.load(f)

BASE_URL = settings["center_base_url"]
TIMEOUT = settings["request_timeout_sec"]
RETRY_TIMES = settings["retry_times"]
INTERVAL = settings["request_interval_sec"]
FROM_CENTER = settings["from_center"]


def build_parser():
    parser = argparse.ArgumentParser(description="批量拉取电子病历 HTML 样本")
    parser.add_argument(
        "--samples-dir",
        default=str(ROOT / "data" / "samples"),
        help="样本输出目录，默认 data/samples",
    )
    parser.add_argument(
        "--candidates",
        default="",
        help="候选 TSV 路径，默认 <samples-dir>/_candidate_ids.tsv",
    )
    parser.add_argument(
        "--index",
        default="",
        help="索引 CSV 路径，默认 <samples-dir>/_sample_index.csv",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="目标成功保存份数，0 表示处理全部候选",
    )
    parser.add_argument(
        "--shuffle",
        action="store_true",
        help="打乱候选顺序后再拉取",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=20261106,
        help="打乱随机种子，默认 20261106",
    )
    parser.add_argument(
        "--log",
        default=str(ROOT / "logs" / "fetch" / "sample_fetch.log"),
        help="运行日志路径，只追加",
    )
    parser.add_argument(
        "--error-log",
        default=str(ROOT / "logs" / "error" / "fetch_error.log"),
        help="报错日志路径，只追加，仅 ERROR 及以上",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="控制台输出 DEBUG 级别日志",
    )
    return parser


def configure_logging(log_path, error_log_path, debug):
    """运行日志 + 报错日志 + 控制台，运行日志记录 DEBUG 以上。"""
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s [%(filename)s:%(lineno)d] %(message)s"
    )

    log_path.parent.mkdir(parents=True, exist_ok=True)
    run_handler = logging.FileHandler(log_path, encoding="utf-8")
    run_handler.setLevel(logging.DEBUG)
    run_handler.setFormatter(formatter)
    logger.addHandler(run_handler)

    error_log_path.parent.mkdir(parents=True, exist_ok=True)
    error_handler = logging.FileHandler(error_log_path, encoding="utf-8")
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(formatter)
    logger.addHandler(error_handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.DEBUG if debug else logging.INFO)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)
    return logger


def http_get(url, params):
    """带重试的 GET 请求，返回 JSON。"""
    last_error = None
    for attempt in range(RETRY_TIMES + 1):
        try:
            resp = requests.get(url, params=params, timeout=TIMEOUT)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            logger.warning("请求失败(第%d次) %s params=%s: %s",
                           attempt + 1, url, params, exc)
            time.sleep(1 + attempt)
    raise RuntimeError(f"请求重试耗尽: {last_error}")


def query_documents(adm_id):
    """就诊 id -> 文档数组（queryBlws）。"""
    data = http_get(
        BASE_URL + settings["query_blws_path"],
        params={"id": adm_id, "fromCenter": FROM_CENTER},
    )
    return data.get("result") or []


def get_html(instance_data_id):
    """文档 id -> HTML 字符串（getBlwsContent）。"""
    data = http_get(
        BASE_URL + settings["get_blws_content_path"],
        params={"instanceDataId": instance_data_id, "fromCenter": FROM_CENTER},
    )
    return data["result"]["result"]["htmlStr"]


def desensitize(html):
    """字符串级脱敏：替换姓名/登记号 span 的文本，其余原样保留。

    当前开发阶段不启用（见 02 决策 16：仅本人与 mentor 接触数据，
    样本原样入库）；产线对外服务如需脱敏再启用。
    """
    for code, mask in DESENSITIZE_CODES.items():
        pattern = re.compile(
            r"(code:" + re.escape(code) + r"[^>]*>)([^<]*)(</span>)"
        )
        html = pattern.sub(lambda m: m.group(1) + mask + m.group(3), html)
    return html


def fingerprint(html):
    """计算结构指纹：模板 code + 命中字段标签集合。"""
    codes = re.findall(r"code:(\d+)\|\|", html)
    template_code = max(set(codes), key=codes.count) if codes else "UNKNOWN"
    hit_fields = [kw for kw in FIELD_KEYWORDS if kw in html]
    return template_code, "|".join(hit_fields)


def load_candidates(candidate_file):
    """读取单个候选 TSV，按 adm_id 去重。"""
    rows = []
    seen = set()
    with open(candidate_file, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter="\t")
        for row in reader:
            adm_id = row["id"].strip()
            if adm_id in seen:
                continue
            seen.add(adm_id)
            rows.append({
                "adm_id": adm_id,
                "adm_date": row["d"].strip(),
                "adm_type": row["t"].strip(),
            })
    return rows


def main():
    args = build_parser().parse_args()
    try:
        configure_logging(Path(args.log), Path(args.error_log), args.debug)
    except Exception as exc:
        print(f"日志初始化失败：{exc}", file=sys.stderr)
        return 2

    samples_dir = Path(args.samples_dir)
    samples_dir.mkdir(parents=True, exist_ok=True)
    candidate_file = Path(args.candidates) if args.candidates else (
        samples_dir / "_candidate_ids.tsv"
    )
    index_file = Path(args.index) if args.index else (
        samples_dir / "_sample_index.csv"
    )

    logger.info("开始拉取：samples_dir=%s candidates=%s limit=%s shuffle=%s",
                samples_dir, candidate_file, args.limit or "全部", args.shuffle)
    if not candidate_file.exists():
        logger.error("候选文件不存在：%s", candidate_file)
        return 1

    candidates = load_candidates(candidate_file)
    logger.info("候选就诊 id 共 %d 个", len(candidates))
    if args.shuffle:
        random.seed(args.seed)
        random.shuffle(candidates)
        logger.info("已打乱候选，seed=%d", args.seed)

    index_rows = []
    ok = no_chart = errors = skipped = 0
    for position, item in enumerate(candidates, start=1):
        if args.limit and ok >= args.limit:
            logger.info("已达到目标份数 %d，停止拉取", args.limit)
            break

        adm_id = item["adm_id"]
        out_file = samples_dir / (
            f"sample_{adm_id}_{item['adm_date']}_{item['adm_type']}.html"
        )

        # 断点续跑：HTML 已存在则只补登记信息状态
        if out_file.exists():
            skipped += 1
            ok += 1
            logger.info("跳过(已存在): %s", out_file.name)
            index_rows.append({
                **item, "doc_id": "", "doc_title": "", "doc_count": "",
                "html_len": out_file.stat().st_size, "template_code": "",
                "fields": "", "status": "skipped_existing",
            })
            continue

        try:
            docs = query_documents(adm_id)
            # 展平 children，取第一份文档
            children = []
            for doc in docs:
                children.extend(doc.get("children", []))
            if not children:
                no_chart += 1
                logger.info("无病历文档: adm_id=%s", adm_id)
                index_rows.append({
                    **item, "doc_id": "", "doc_title": "", "doc_count": 0,
                    "html_len": 0, "template_code": "", "fields": "",
                    "status": "no_chart",
                })
                time.sleep(INTERVAL)
                continue

            first = children[0]
            doc_id = first["id"]
            html_raw = get_html(doc_id)
            template_code, fields = fingerprint(html_raw)

            out_file.write_text(html_raw, encoding="utf-8")
            ok += 1
            logger.info(
                "已保存(%d/%s): %s 模板=%s 长度=%d 字段=[%s] 文档数=%d",
                ok, args.limit or "全部", out_file.name, template_code,
                len(html_raw), fields, len(children),
            )
            index_rows.append({
                **item,
                "doc_id": doc_id,
                "doc_title": first.get("title", ""),
                "doc_count": len(children),
                "html_len": len(html_raw),
                "template_code": template_code,
                "fields": fields,
                "status": "ok",
            })
        except Exception as exc:  # noqa: BLE001
            errors += 1
            logger.exception("处理失败 adm_id=%s position=%d: %s",
                             adm_id, position, exc)
            index_rows.append({
                **item, "doc_id": "", "doc_title": "", "doc_count": "",
                "html_len": 0, "template_code": "", "fields": "",
                "status": f"error: {exc}",
            })

        time.sleep(INTERVAL)

    fieldnames = [
        "adm_id", "adm_date", "adm_type", "doc_id", "doc_title",
        "doc_count", "html_len", "template_code", "fields", "status",
    ]
    with open(index_file, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(index_rows)

    logger.info("完成: 成功=%d(含跳过已有=%d) 无病历=%d 失败=%d 已处理=%d/%d",
                ok, skipped, no_chart, errors, len(index_rows), len(candidates))
    logger.info("索引：%s", index_file)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
