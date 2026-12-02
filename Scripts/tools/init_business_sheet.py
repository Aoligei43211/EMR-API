# -*- coding: utf-8 -*-
"""按业务表结构初始化智能表格（程序自建，拿到 docid）。

背景：企微智能表格的 docid 只能来自 create_doc，人工建的表拿不到
（实测 URL 里的 s3_xxx 不是 docid，get_sheet 直接 301085），
所以业务表必须由程序创建，再把列结构按业务表复制过来。

列结构来源：业务表截图（登记号 / 客户姓名 / 联系电话 / 性别 / 年龄 /
客户经理 / 是否初诊 / 初步诊断 / 就诊医生 / 病人来源1 / 健管师 /
随访类别 / 病历 / 检验/检查项目 / 功能医学项目 / 随访计划1-6 /
随访日期1-6 / 复查指标/复购处方4-6 / 随访情况1-6 / 上级-接诊日期）。

字段类型（2026-11-17 实测结论）：
    FIELD_TYPE_TEXT            文本（登记号、诊断、计划、情况、日期文本）
    FIELD_TYPE_USER            成员（客户经理）
    FIELD_TYPE_CHECKBOX        复选框（是否初诊）
    FIELD_TYPE_ATTACHMENT      附件/文件（病历、复查指标/复购处方）
    FIELD_TYPE_DATE_TIME       日期，必须带 property_date_time.format=yyyy-mm-dd
    FIELD_TYPE_SINGLE_SELECT   单选；多选 = is_multiple=true + options
                               选项颜色用 style（1-27），无公开对照表，按常见顺序近似

用法：
    python Scripts/tools/init_business_sheet.py            # 新建并写回 settings
    python Scripts/tools/init_business_sheet.py --force    # 先删旧业务表再建
    python Scripts/tools/init_business_sheet.py --dry-run  # 只打印将要建的字段
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Scripts.clients.wxwork_openapi import WeworkOpenApiClient, WeworkOpenApiError

SETTINGS_FILE = ROOT / "config" / "settings.json"
DOC_NAME = "电子病历-诊断回传（业务表）"

# ---- 选项颜色：style 1-27。无公开对照表，按「1 红 2 橙 3 黄 4 绿 5 青 6 蓝 7 紫 8 灰」
#      的常见顺序近似分配（1-4 已由线上表肉眼核对，8 灰为推断）。
#      与业务表截图核对过：性别(男绿/女红)、病人来源1、随访类别、检验/检查项目、
#      功能医学项目、健管师 均已对齐；改色只需改这里再 --force 重建，
#      或用 update_fields 原地改（不丢数据）。
S_RED, S_ORANGE, S_YELLOW, S_GREEN, S_CYAN, S_BLUE, S_PURPLE = 1, 2, 3, 4, 5, 6, 7
S_GRAY = 8


def _text(title: str) -> dict:
    return {"field_title": title, "field_type": "FIELD_TYPE_TEXT"}


def _date(title: str) -> dict:
    return {"field_title": title, "field_type": "FIELD_TYPE_DATE_TIME",
            "property_date_time": {"format": "yyyy-mm-dd"}}


def _user(title: str) -> dict:
    return {"field_title": title, "field_type": "FIELD_TYPE_USER",
            "property_user": {"is_multiple": False, "is_notified": False}}


def _checkbox(title: str) -> dict:
    return {"field_title": title, "field_type": "FIELD_TYPE_CHECKBOX",
            "property_checkbox": {"checked": False}}


def _attachment(title: str) -> dict:
    return {"field_title": title, "field_type": "FIELD_TYPE_ATTACHMENT"}


def _select(title: str, options: list[tuple[str, int]], multiple: bool = True) -> dict:
    return {
        "field_title": title,
        "field_type": "FIELD_TYPE_SINGLE_SELECT",
        "property_single_select": {
            "is_multiple": multiple,
            "is_quick_add": False,
            "options": [{"text": t, "style": s} for t, s in options],
        },
    }


# ---- 列结构：顺序 = 业务表从左到右 ----
SCHEMA: list[dict] = [
    _text("登记号"),
    _text("客户姓名"),
    _text("联系电话"),
    _select("性别", [("男", S_GREEN), ("女", S_RED)], multiple=False),
    _text("年龄"),
    _user("客户经理"),
    _checkbox("是否初诊"),
    _text("初步诊断"),
    _select("就诊医生", [("熊吉", S_RED), ("王小林", S_ORANGE),
                          ("余国灵", S_PURPLE), ("樊海悦", S_RED)]),
    _select("病人来源1", [("B端-市场", S_BLUE), ("C端-咨询", S_CYAN),
                           ("体检-转诊、要客、异常值", S_GREEN),
                           ("政企-移动门诊", S_RED), ("自来", S_YELLOW)]),
    _select("健管师", [("陈奉君", S_CYAN), ("傅鑫月", S_GREEN), ("张俊", S_ORANGE),
                        ("卢俊宇", S_RED), ("贾珊珊", S_YELLOW), ("杨运", S_RED),
                        ("雷明淑", S_RED), ("蒋萍", S_BLUE), ("朱海燕", S_CYAN),
                        ("吕印飞", S_GREEN), ("林玉", S_ORANGE), ("黄钰", S_PURPLE)]),
    _select("随访类别", [("专项随访", S_PURPLE), ("一般随访", S_ORANGE),
                          ("复诊随访", S_GREEN)]),
    _attachment("病历"),
    _select("检验/检查项目", [("压力", S_YELLOW), ("胃肠", S_RED),
                              ("乳糜泻", S_RED), ("脂蛋白分型", S_PURPLE),
                              ("甲功5项", S_YELLOW), ("C13检查", S_ORANGE),
                              ("B族维生素", S_RED), ("钙卫蛋白", S_GREEN),
                              ("维生素D", S_BLUE)]),
    _select("功能医学项目", [("C13呼气试验", S_GREEN), ("糖氨甲烷呼气试验", S_RED),
                              ("叶酸代谢分析", S_GREEN), ("慢性食物敏感分析22项", S_ORANGE),
                              ("肠道菌群基因检测", S_GREEN), ("脂蛋白分型", S_BLUE),
                              ("脂蛋白", S_YELLOW), ("雌激素代谢", S_PURPLE),
                              ("毒性", S_RED), ("全套有机酸分析", S_RED),
                              ("营养与毒素元素分析", S_PURPLE), ("压力荷尔蒙分析", S_YELLOW),
                              ("组织转谷氨酰胺抗体", S_ORANGE), ("麦胶蛋白抗体", S_RED),
                              ("慢性食物敏感90项", S_GREEN), ("肠道功能评估", S_GRAY),
                              ("肠道菌群分析", S_BLUE), ("乳糜泻基因筛查", S_BLUE)]),
]

# 随访 1-3：计划 / 日期 / 情况
for i in (1, 2, 3):
    SCHEMA += [_text(f"随访计划{i}"), _date(f"随访日期{i}"), _text(f"随访情况{i}")]

# 随访 4-6：多一个「复查指标/复购处方」
for i in (4, 5, 6):
    SCHEMA += [_text(f"随访计划{i}"), _date(f"随访日期{i}"),
               _attachment(f"复查指标/复购处方{i}"), _text(f"随访情况{i}")]

# 分组用：业务表按接诊日期分组，业务员只填登记号，这一列由程序回填
SCHEMA.append(_text("上级-接诊日期"))


def load_settings() -> dict:
    if not SETTINGS_FILE.exists():
        raise SystemExit(f"找不到 {SETTINGS_FILE}")
    return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))


def save_settings(settings: dict) -> None:
    SETTINGS_FILE.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="初始化业务智能表格")
    parser.add_argument("--force", action="store_true", help="先删已有业务表再建")
    parser.add_argument("--dry-run", action="store_true", help="只打印结构")
    args = parser.parse_args(argv)

    if args.dry_run:
        for i, f in enumerate(SCHEMA, 1):
            print(f"{i:>2}. {f['field_title']:<20} {f['field_type']}")
        print(f"\n共 {len(SCHEMA)} 列")
        return 0

    settings = load_settings()
    corpid = settings.get("wxwork_corpid")
    corpsecret = settings.get("wxwork_corpsecret")
    admin_users = settings.get("wxwork_admin_user_ids") or []
    if not corpid or not corpsecret:
        raise SystemExit("settings.json 缺 wxwork_corpid / wxwork_corpsecret")

    client = WeworkOpenApiClient(corpid=corpid, corpsecret=corpsecret)

    if args.force and settings.get("biz_docid"):
        try:
            client.delete_doc(settings["biz_docid"])
            print(f"已删除旧业务表 {settings['biz_docid']}")
        except WeworkOpenApiError as exc:
            print(f"删旧表失败（继续新建）: {exc}")

    created = client.create_smartsheet(DOC_NAME, admin_users)
    docid, url = created["docid"], created["url"]
    print(f"建表成功 docid={docid}\n链接: {url}")

    sheets = client.list_sheets(docid)
    if not sheets:
        raise SystemExit("新表没有子表，无法建列")
    sheet_id = sheets[0]["sheet_id"]
    print(f"默认子表: {sheet_id} ({sheets[0].get('title', '')})")

    # 新表自带 5 个默认列（文本/单选/人员/数字/日期），先删掉；
    # 接口不允许删到 0 列，所以留 1 列兜底，建完再删。
    existing = client.list_fields(docid, sheet_id)
    default_ids = [f["field_id"] for f in existing if f.get("field_id")]
    reserve = default_ids[-1:]
    if default_ids:
        try:
            client.delete_fields(docid, sheet_id,
                                 [i for i in default_ids if i not in reserve])
            print(f"已删除默认列 {len(default_ids) - len(reserve)} 个")
        except WeworkOpenApiError as exc:
            print(f"删默认列失败（继续）: {exc}")

    # 注意：add_fields 是前插——新列会插到最左边。
    # 所以按倒序建列，最终顺序才与业务表一致（1 登记号 → 37 上级-接诊日期）。
    try:
        client.add_fields(docid, sheet_id, list(reversed(SCHEMA)))
        print(f"批量建列成功：{len(SCHEMA)} 列")
    except WeworkOpenApiError as exc:
        print(f"批量建列失败（转逐列倒序）: {exc}")
        for i, field in enumerate(reversed(SCHEMA), 1):
            try:
                client.add_fields(docid, sheet_id, [field])
            except WeworkOpenApiError as exc2:
                raise SystemExit(f"建列失败 {field['field_title']}: {exc2}")

    if reserve:
        try:
            client.delete_fields(docid, sheet_id, reserve)
        except WeworkOpenApiError as exc:
            print(f"删兜底列失败: {exc}")

    actual = [f["field_title"] for f in client.list_fields(docid, sheet_id)]
    expected = [f["field_title"] for f in SCHEMA]
    print(f"回读列数: {len(actual)}，期望 {len(expected)}")
    if actual != expected:
        for idx, (a, e) in enumerate(zip(actual, expected), 1):
            if a != e:
                print(f"  首个顺序差异 第{idx}列: 实际={a} 期望={e}")
                break
        if len(actual) != len(expected):
            print(f"  多余/缺失: 实际={actual[len(expected):]}")
    else:
        print("列顺序与业务表一致 ✅")

    settings["biz_docid"] = docid
    settings["biz_sheet_id"] = sheet_id
    settings["biz_url"] = url
    save_settings(settings)
    print(f"已写回 settings.json: biz_docid / biz_sheet_id / biz_url")
    print(f"\n表格链接（发给业务员）: {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
