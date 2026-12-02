# -*- coding: utf-8 -*-
"""
analyze_samples.py —— HTML 样本结构指纹分析工具

用途：
    遍历 data/samples/sample_*.html，以稳定的字段语义编码（S 编码，
    形如 code:123||1^S002）作为结构指纹，逐样本输出编码集合，
    并按指纹分组汇总，用于判断不同年份/类型的病历模板是否同构。

背景：
    字段中文标签带不定数量空格（如“主    诉”），不能直接做字符串匹配；
    而 S 编码是东华模板的字段槽位编码，跨模板稳定，是更可靠的锚点。
    头部就诊日期编码为 D0001（code:Header_V001_D0001），一并纳入语义映射。

输入：
    data/samples/sample_*.html
输出：
    logs/analysis/sample_analysis.txt（同时打印到控制台）
"""

import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SAMPLES_DIR = ROOT / "data" / "samples"
OUT_FILE = ROOT / "logs" / "analysis" / "sample_analysis.txt"
OUT_FILE.parent.mkdir(parents=True, exist_ok=True)

# 已观测到的字段编码语义（S 槽位 + 头部日期，后续可增补）
S_CODE_MEANING = {
    "D0001": "就诊日期",
    "S002": "主诉",
    "S003": "现病史",
    "S004": "既往史",
    "S007": "诊断",
    "S010": "体格检查",
    "S011": "辅助检查",
    "S015": "处理",
    "S017": "过敏史",
    "S020": "医师签名",
    "S021": "新冠流调",
}

S_CODE_PATTERN = re.compile(r"\^([A-Z]\d{3})|code:Header_V001_(D0001)")
FILE_PATTERN = re.compile(r"sample_(\d+)_(\d{4}-\d{2}-\d{2})_([A-Z])\.html")


def main():
    lines = []
    fingerprints = []
    files = sorted(SAMPLES_DIR.glob("sample_*.html"))

    for fp in files:
        meta = FILE_PATTERN.match(fp.name)
        adm_id, adm_date, adm_type = meta.groups()
        html = fp.read_text(encoding="utf-8")
        s_codes = sorted(
            {m.group(1) or m.group(2) for m in S_CODE_PATTERN.finditer(html)}
        )
        fingerprint = ",".join(s_codes)
        fingerprints.append(fingerprint)

        meaning = "|".join(
            S_CODE_MEANING.get(code, code) for code in s_codes
        )
        lines.append(
            f"{adm_date} [{adm_type}] id={adm_id:<8} 长度={len(html):<7} "
            f"编码=[{fingerprint}] 语义=[{meaning}]"
        )

    lines.append("")
    lines.append("==== 按结构指纹分组（贝叶斯证据：同构样本计数）====")
    for fingerprint, count in Counter(fingerprints).most_common():
        lines.append(f"{count:>3} 个样本  指纹=[{fingerprint}]")

    report = "\n".join(lines)
    OUT_FILE.write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
