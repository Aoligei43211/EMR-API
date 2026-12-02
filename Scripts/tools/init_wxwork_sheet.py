# -*- coding: utf-8 -*-
"""一次性初始化：自建应用创建智能表格，把 docid/sheet_id 回写 settings.json。

用法：
    python Scripts/tools/init_wxwork_sheet.py
        已有 docid → 仅补权限（给协作者加可编辑）；无 docid → 建表 + 建列 + 补权限

    python Scripts/tools/init_wxwork_sheet.py --force
        忽略已有 docid，强制重建新表

    python Scripts/tools/init_wxwork_sheet.py --add-access user1 user2
        对 settings 里已有 docid 的表，追加指定 userid 的可编辑权限

前置条件（config/settings.json，不入仓）：
    wxwork_corpid          企业 ID
    wxwork_corpsecret      自建应用 Secret
    wxwork_admin_user_ids  协作者企微 userid 列表（通讯录成员详情里的「账号」字段）
                           新建表时 = create_doc 的 admin_users + 补权限的 userid
                           已有表补权限时 = 要加成编辑者的 userid
    wxwork_doc_name        新表名（默认「电子病历-诊断回传」）

流程：
    无 docid → create_doc(doc_type=10) → get_sheets → add_fields × 5 → 回写配置
    有 docid → 跳过建表建列，直接补权限
    两种情况都会调 file_acl_add 给协作者加可编辑——这步是必须的，
    API 创建的文档默认只有应用本身能访问，后台 UI 找不到入口改权限，
    不补协作者点进去就是「暂不支持申请权限」（02 决策 26 实测）。

列（与 bot/service.py 的 PUSH_COLUMNS 一致，改一处必须同步另一处）：
    姓名 / 登记号 / 接诊日期 / 初步诊断 / 就诊ID —— 全部文本类型。

退出码：成功 0；配置缺失/接口失败 1。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Scripts.clients.wxwork_openapi import (
    WeworkOpenApiClient,
    WeworkOpenApiError,
)

SETTINGS_FILE = ROOT / "config" / "settings.json"

COLUMNS = [
    {"field_title": "姓名", "field_type": "FIELD_TYPE_TEXT"},
    {"field_title": "登记号", "field_type": "FIELD_TYPE_TEXT"},
    {"field_title": "接诊日期", "field_type": "FIELD_TYPE_TEXT"},
    {"field_title": "初步诊断", "field_type": "FIELD_TYPE_TEXT"},
    {"field_title": "就诊ID", "field_type": "FIELD_TYPE_TEXT"},
]


def load_settings() -> dict:
    if not SETTINGS_FILE.exists():
        raise SystemExit(
            f"找不到 {SETTINGS_FILE}，请从 config/settings.example.json 复制并填写。"
        )
    return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))


def save_settings(settings: dict) -> None:
    SETTINGS_FILE.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="初始化企微智能表格（自建应用路线）")
    parser.add_argument("--force", action="store_true",
                        help="settings 里已有 wxwork_docid 时也强制重建新表")
    parser.add_argument("--add-access", nargs="+", default=None, metavar="USERID",
                        help="对已有 docid 的表追加指定 userid 的可编辑权限")
    parser.add_argument("--no-all-company", action="store_true",
                        help="不给根部门加全员可编辑权限（默认给）")
    parser.add_argument("--view-only", action="store_true",
                        help="全员仅浏览（默认全员可编辑）")
    args = parser.parse_args(argv)

    settings = load_settings()

    corpid = settings.get("wxwork_corpid")
    corpsecret = settings.get("wxwork_corpsecret")

    missing = [k for k, v in (
        ("wxwork_corpid", corpid),
        ("wxwork_corpsecret", corpsecret),
    ) if not v]
    if missing:
        print("缺少配置项：", "、".join(missing))
        print("请先在 config/settings.json 填写后重跑。")
        return 1

    client = WeworkOpenApiClient(corpid=corpid, corpsecret=corpsecret)
    root_dept_id = int(settings.get("wxwork_root_department_id", 1))
    auth_level = 1 if args.view_only else 2

    # ---- 单独补权限模式 ----
    if args.add_access:
        docid = settings.get("wxwork_docid")
        if not docid:
            print("没有 wxwork_docid，无法补权限。先建表再跑本命令。")
            return 1
        try:
            client.add_collaborators(docid, args.add_access, auth=auth_level)
            print(f"已添加协作者: {', '.join(args.add_access)}")
            if not args.no_all_company:
                client.add_root_department_access(docid, auth=auth_level,
                                                  root_department_id=root_dept_id)
                print(f"已给根部门(id={root_dept_id})全员加{'可编辑' if auth_level==2 else '仅浏览'}权限")
            return 0
        except WeworkOpenApiError as exc:
            print("补权限失败:", exc)
            return 1

    # ---- 已有 docid：跳过建表建列，直接补权限 ----
    if settings.get("wxwork_docid") and not args.force:
        docid = settings["wxwork_docid"]
        print(f"settings.json 已有 wxwork_docid = {docid}")
        print("跳过建表建列，直接补全员权限…")
        try:
            if not args.no_all_company:
                client.add_root_department_access(docid, auth=auth_level,
                                                  root_department_id=root_dept_id)
                print(f"已给根部门(id={root_dept_id})全员加{'可编辑' if auth_level==2 else '仅浏览'}权限")
            # 同时给 admin_users 个人加一份（双重保险）
            admin_users = settings.get("wxwork_admin_user_ids") or []
            if admin_users:
                client.add_collaborators(docid, admin_users, auth=auth_level)
                print(f"已给管理员加权限: {', '.join(admin_users)}")
            url = settings.get("wxwork_table_url", "")
            if url:
                print(f"表链接: {url}")
            print("现在在企微里打开表应该能正常访问了。")
        except WeworkOpenApiError as exc:
            print("补权限失败:", exc)
            return 1
        return 0

    # ---- 无 docid 或 --force：建表 → 建列 → 补权限 ----
    admin_users = settings.get("wxwork_admin_user_ids") or []
    if not admin_users:
        print("⚠️  wxwork_admin_user_ids 为空！")
        print("   create_doc 空列表能过，但**空列表时没人能访问**")
        print("   请填至少一个企微 userid（通讯录成员详情→账号字段）")
        print("   或者传 --force 强制重建（但建完还是进不去）")
        if not args.force:
            return 1
        print("   --force 已启用，继续…")

    doc_name = settings.get("wxwork_doc_name", "电子病历-诊断回传")

    # --force：先删旧表再新建
    if args.force and settings.get("wxwork_docid"):
        old_docid = settings["wxwork_docid"]
        print(f"--force：删除旧表 docid={old_docid}…")
        try:
            client.delete_doc(old_docid)
            print("旧表已删除")
        except WeworkOpenApiError as exc:
            print(f"⚠️  删除旧表失败: {exc}")
            print("   可能旧表已被手动删除或不是本应用创建的，继续尝试新建…")

    try:
        # create_doc 的 admin_users 填上后，这些人自动成为文档管理员 → 能直接访问
        # 不需要再调 add_collaborators（那个走微盘域，48002）
        created = client.create_smartsheet(doc_name, admin_users)
        docid, url = created["docid"], created.get("url", "")
        print("✅ 建表成功 docid =", docid)
        if admin_users:
            print(f"   admin_users = {', '.join(admin_users)} 已设为文档管理员，可直接访问")

        sheets = client.list_sheets(docid)
        if not sheets:
            raise WeworkOpenApiError(
                "新建表格没有默认子表（待实测项 T2）", errcode=-1)
        sheet_id = sheets[0]["sheet_id"]
        print("默认子表 sheet_id =", sheet_id)

        existing = {f["field_title"] for f in client.list_fields(docid, sheet_id)}
        to_create = [c for c in COLUMNS if c["field_title"] not in existing]
        for col in to_create:
            client.add_fields(docid, sheet_id, [col])
            print("建列:", col["field_title"])

        # 全员权限（需要微盘接口权限，48002 时跳过并提示）
        if not args.no_all_company:
            try:
                client.add_root_department_access(docid, auth=auth_level,
                                                  root_department_id=root_dept_id)
                print(f"✅ 已给根部门(id={root_dept_id})全员加{'可编辑' if auth_level==2 else '仅浏览'}权限")
            except WeworkOpenApiError as exc:
                if exc.errcode == 48002:
                    print(f"⚠️  全员权限跳过: {exc}")
                    print("   → 自建应用需开「微盘」接口权限（企微后台→应用管理→你的应用→应用权限→微盘）")
                    print("   → 或让管理员在企微云文档里手动给表加全员可编辑")
                else:
                    raise

        settings["wxwork_docid"] = docid
        settings["wxwork_sheet_id"] = sheet_id
        if url:
            settings["wxwork_table_url"] = url
        save_settings(settings)
        print("已回写 config/settings.json")
        print(f"表链接: {url or '(在企微文档里搜索表名)'}")
        return 0
    except WeworkOpenApiError as exc:
        print("初始化失败:", exc)
        if exc.errcode in (60020, 48002):
            print("→ 到企微后台自建应用详情页配置「企业可信IP」后重试。")
        return 1


if __name__ == "__main__":
    sys.exit(main())
