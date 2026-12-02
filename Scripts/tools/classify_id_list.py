# -*- coding: utf-8 -*-
"""
classify_id_list.py —— 区分清单中的登记号与就诊 id

背景（Doris 实证，2026-11-16）：
    - 就诊 id：`ods_his_pa_adm.PAADM_RowID`，bigint 裸数字、不补零，
      就诊维度（一个患者多次就诊各一个），直接作为 queryBlws 的 id 参数。
    - 登记号：`ods_his_pa_patmas.PAPMI_IPNo`（= OPNo），10 位定长 varchar、
      前补零，患者维度（一个患者终身一个号），需先经 data-service 接口
      转成就诊 id 才能取病历。
    - 注意：两表 RowId 号段共享，同一数值在两张表都可能存在行，
      因此归属只能靠**格式**判定，不能靠数值在哪个表命中。

输入：
    一个文本文件，token 之间用空格/换行/制表/逗号/分号分隔。
输出（写入同输入文件所在目录）：
    *_adm_id.txt      就诊 id 清单（裸数字，去重保序）
    *_reg_no.txt      登记号清单（10 位补零串，去重保序）
    *_rejected.txt     无法判定的 token（日期、长度异常、非数字等）
    控制台打印各分类数量。

用法：
    python classify_id_list.py <输入文件路径>
"""

import re
import sys
from pathlib import Path

# 登记号：10 位定长数字串（库里实测全部 10 位、前补零）
REGNO_PATTERN = re.compile(r"^\d{10}$")
# 就诊 id：裸数字、不以 0 开头、长度 1–9 位（bigint，不补零）
ADMID_PATTERN = re.compile(r"^[1-9]\d{0,8}$")
# 分隔符：空白、逗号、分号
SPLIT_PATTERN = re.compile(r"[\s,;，；]+")


def classify(token: str) -> str:
    token = token.strip()
    if not token:
        return "empty"
    if REGNO_PATTERN.match(token):
        return "reg_no"
    if ADMID_PATTERN.match(token):
        return "adm_id"
    return "rejected"


def main():
    if len(sys.argv) != 2:
        print("用法: python classify_id_list.py <输入文件路径>")
        sys.exit(1)

    input_path = Path(sys.argv[1])
    raw = input_path.read_text(encoding="utf-8")
    tokens = [t for t in SPLIT_PATTERN.split(raw) if t]

    buckets = {"adm_id": [], "reg_no": [], "rejected": []}
    seen = {"adm_id": set(), "reg_no": set(), "rejected": set()}

    for token in tokens:
        kind = classify(token)
        if kind == "empty" or token in seen[kind]:
            continue
        seen[kind].add(token)
        buckets[kind].append(token)

    parent = input_path.parent
    stem = input_path.stem
    outputs = {
        "adm_id": parent / f"{stem}_adm_id.txt",
        "reg_no": parent / f"{stem}_reg_no.txt",
        "rejected": parent / f"{stem}_rejected.txt",
    }
    for kind, path in outputs.items():
        path.write_text("\n".join(buckets[kind]) + "\n", encoding="utf-8")

    print(f"输入 token 数(去重前): {len(tokens)}")
    print(f"就诊 id: {len(buckets['adm_id'])}  -> {outputs['adm_id'].name}")
    print(f"登记号 : {len(buckets['reg_no'])}  -> {outputs['reg_no'].name}")
    print(f"无法判定: {len(buckets['rejected'])}  -> {outputs['rejected'].name}")


if __name__ == "__main__":
    main()
