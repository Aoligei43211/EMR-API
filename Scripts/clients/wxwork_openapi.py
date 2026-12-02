# -*- coding: utf-8 -*-
"""企微自建应用 OpenAPI 客户端：智能表格建表 / 建列 / 写行。

路线背景（02 决策 26，2026-11-17）：
    表格回填从「webhook 写人工建的表」切换到「自建应用 OpenAPI 写
    程序自建的表」。人工建的表拿不到 docid（官方 FAQ 明确：只能通过
    API 新建文档获取），webhook 路子已归档。

接口事实（对照官方文档与第三方实测文章整理，标注待实测项）：
    gettoken     GET /cgi-bin/gettoken?corpid=&corpsecret= → access_token（7200s）
    create_doc   POST /cgi-bin/wedoc/create_doc → docid、url
                 doc_type=10 才是智能表格；admin_users 必传（文档管理员的企微 userid）
    get_sheets   POST /cgi-bin/wedoc/smartsheet/get_sheets → 子表（sheet_id）列表
    get_fields   POST /cgi-bin/wedoc/smartsheet/get_fields → 字段（列）列表
    add_fields   POST /cgi-bin/wedoc/smartsheet/add_fields → 建列
                 文本 FIELD_TYPE_TEXT；日期 FIELD_TYPE_DATE_TIME + property_date_time.format
    add_records  POST /cgi-bin/wedoc/smartsheet/add_records → record_id 列表
                 key_type=CELL_VALUE_KEY_TYPE_FIELD_TITLE 时 values 的 key 直接用列名，
                 列名唯一，不必再查字段 id
值结构：文本单元格 [{"type": "text", "text": "..."}]

待实测项（真凭证到位后逐个验证，见 02 决策 26）：
    T1 create_doc 的 admin_users 是否接受任意成员 userid（还是仅管理员）
    T2 新建智能表格是否自带默认子表（决定 init 是否需要 add_sheet）
    T3 日期类型列的写入值格式——当前列全部建为文本，规避此坑
    T4 add_records 单次条数上限
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

import requests

logger = logging.getLogger("bot")

BASE_URL = "https://qyapi.weixin.qq.com/cgi-bin"

KEY_TYPE_FIELD_TITLE = "CELL_VALUE_KEY_TYPE_FIELD_TITLE"

# token 失效错误码：清缓存重取一次再试
TOKEN_EXPIRED_CODES = {40014, 42001}
# 可信 IP / 应用权限类错误码：单独分层，提示去后台配置
IP_FORBIDDEN_CODES = {60020, 48002}


class WeworkOpenApiError(Exception):
    """基类：带 errcode/errmsg 的 OpenAPI 错误。"""

    def __init__(self, message: str, errcode: int = -1, errmsg: str = "") -> None:
        super().__init__(message)
        self.errcode = errcode
        self.errmsg = errmsg


class WeworkTokenError(WeworkOpenApiError):
    """凭证错误：corpid / corpsecret 不对（40013、40091 等）。"""


class WeworkIpError(WeworkOpenApiError):
    """可信 IP / 应用可见性错误（60020 IP 非法、48002 API 无权限）。"""


class WeworkApiError(WeworkOpenApiError):
    """其他业务错误：参数错、表格不存在等。"""


class WeworkNetworkError(WeworkOpenApiError):
    """网络层失败：连不上 / 超时 / 非 JSON。"""


class WeworkOpenApiClient:
    """自建应用身份调用企微 OpenAPI（智能表格一组接口）。

    一个实例可长期复用：access_token 进程内缓存，过期自动重取；
    遇 token 失效错误码自动重取一次并重试原请求。
    """

    def __init__(
        self,
        corpid: str,
        corpsecret: str,
        base_url: str = BASE_URL,
        timeout: int = 30,
        session: Optional[requests.Session] = None,
        clock: Any = None,
    ) -> None:
        if not corpid or not corpsecret:
            raise WeworkTokenError(
                "缺少 wxwork_corpid / wxwork_corpsecret："
                "请在 config/settings.json 中配置自建应用凭证。"
            )
        self.corpid = corpid
        self.corpsecret = corpsecret
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._session = session or requests.Session()
        self._clock = clock or time.time
        self._token: Optional[str] = None
        self._token_expire_at: float = 0.0

    # ------------------------------------------------------------ token

    def get_token(self, force: bool = False) -> str:
        now = self._clock()
        if not force and self._token and now < self._token_expire_at:
            return self._token
        try:
            resp = self._session.get(
                f"{self.base_url}/gettoken",
                params={"corpid": self.corpid, "corpsecret": self.corpsecret},
                timeout=self.timeout,
            )
            body = resp.json()
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            raise WeworkNetworkError(f"获取 access_token 网络失败: {exc}") from exc
        except ValueError as exc:
            raise WeworkNetworkError("获取 access_token 返回非 JSON") from exc

        errcode = body.get("errcode", 0)
        if errcode != 0:
            raise self._map_error(errcode, body.get("errmsg", ""), "gettoken")
        self._token = body["access_token"]
        # 官方 7200s，提前 300s 作废，避免临界过期
        self._token_expire_at = now + int(body.get("expires_in", 7200)) - 300
        return self._token

    # ------------------------------------------------------------ 智能表格

    def create_smartsheet(self, doc_name: str, admin_users: list[str]) -> dict:
        """新建智能表格（doc_type=10），返回 {"docid", "url"}。

        admin_users 是文档管理员的企微 userid 列表。实测填上后这些人
        成为文档管理员，**能直接访问**——不需要再调 file_acl_add。
        空列表也能过（02 决策 26 T1 已验证），但空列表时只有应用本身能访问，
        任何人点进去都是"暂不支持申请权限"。

        注意：企微设计上 API 创建的文档默认只有应用能编辑，
        admin_users 是"辅助管理"角色（可访问、可管理权限），
        不是"全员可见"。要全员可见需走 file_acl_add 给根部门加权限
        （需要微盘接口权限，见 add_root_department_access）。
        """
        body = self._post("/wedoc/create_doc", {
            "doc_name": doc_name,
            "doc_type": 10,  # 10 = 智能表格
            "admin_users": list(admin_users),
        })
        return {"docid": body["docid"], "url": body.get("url", "")}

    def delete_doc(self, docid: str) -> None:
        """删除文档/智能表格。

        POST /cgi-bin/wedoc/del_doc。应用必须是文档创建者或管理员。
        删了就没了，无回收站（企微 API 文档没提 recoverable 参数）。
        """
        self._post("/wedoc/del_doc", {"docid": docid})

    def add_collaborators(self, docid: str, userids: list[str],
                           auth: int = 2) -> None:
        """给文档加协作者（企微 userid 列表）。

        企微接口 POST /cgi-bin/wedrive/file_acl_add。
        type=1 个人，auth=1 仅浏览 / auth=2 可编辑。
        这是 API 创建的文档能被人访问的必经一步——否则点进去就是
        "暂不支持申请权限"（见 create_smartsheet 注释）。
        """
        if not userids:
            return
        auth_info = [{"type": 1, "userid": uid, "auth": auth} for uid in userids]
        self._post("/wedrive/file_acl_add", {"fileid": docid, "auth_info": auth_info})

    def add_root_department_access(self, docid: str, auth: int = 2,
                                   root_department_id: int = 1) -> None:
        """给根部门加权限——等于全公司所有人都可编辑/浏览。

        企微根部门 departmentid 默认 1（可在 settings 配 wxwork_root_department_id）。
        这是让 API 创建的文档"全员可见"的最简方式——没有"默认全员"参数，
        只能通过给根部门加权限实现。

        auth=1 仅浏览，auth=2 可编辑（默认可编辑）。
        """
        self._post("/wedrive/file_acl_add", {
            "fileid": docid,
            "auth_info": [{"type": 2, "departmentid": root_department_id, "auth": auth}],
        })

    def list_sheets(self, docid: str) -> list[dict]:
        """列出子表（工作表）：[{sheet_id, title}]。

        接口名是 get_sheet（单数），返回 sheet_list（不是 sheets）——
        实测发现，写成复数 get_sheets 会 404。
        """
        body = self._post("/wedoc/smartsheet/get_sheet", {"docid": docid})
        sheets = body.get("sheet_list") or body.get("sheets") or []
        return [
            {"sheet_id": s.get("sheet_id"), "title": s.get("title", "")}
            for s in sheets
        ]

    def list_fields(self, docid: str, sheet_id: str) -> list[dict]:
        """列出字段（列）：[{field_id, field_title, field_type}]。"""
        body = self._post("/wedoc/smartsheet/get_fields", {
            "docid": docid, "sheet_id": sheet_id,
        })
        fields = body.get("fields") or []
        return [
            {
                "field_id": f.get("field_id"),
                "field_title": f.get("field_title") or f.get("title", ""),
                "field_type": f.get("field_type"),
            }
            for f in fields
        ]

    def add_fields(self, docid: str, sheet_id: str,
                   fields: list[dict]) -> list[dict]:
        """建列。fields 元素形如 {"field_title": "姓名", "field_type": "FIELD_TYPE_TEXT"}。

        返回创建后的字段列表（含 field_id）。
        """
        body = self._post("/wedoc/smartsheet/add_fields", {
            "docid": docid, "sheet_id": sheet_id, "fields": fields,
        })
        return body.get("fields") or []

    def update_fields(self, docid: str, sheet_id: str,
                      fields: list[dict]) -> list[dict]:
        """改列（建完再改选项/颜色用这个，不丢数据）。

        实测 POST /wedoc/smartsheet/update_fields 可用：fields 里传
        field_id + field_title + field_type + property_xxx 全量定义，
        返回更新后的字段。改单选选项 style 只需带上 options 的 id/text/style。
        """
        body = self._post("/wedoc/smartsheet/update_fields", {
            "docid": docid, "sheet_id": sheet_id, "fields": fields,
        })
        return body.get("fields") or []

    def delete_fields(self, docid: str, sheet_id: str,
                      field_ids: list[str]) -> None:
        """删列。field_ids 是 list_fields 返回的 field_id 列表。"""
        if not field_ids:
            return
        self._post("/wedoc/smartsheet/delete_fields", {
            "docid": docid, "sheet_id": sheet_id, "field_ids": field_ids,
        })

    def add_records(self, docid: str, sheet_id: str,
                    rows: list[dict]) -> list[str]:
        """按列名写新行。rows 是 {列名: 文本值} 的列表，返回 record_id 列表。

        key_type=FIELD_TITLE：key 直接用列名，省掉查字段 id 一跳；
        所有值按文本单元格写入（{"type": "text", "text": str(v)}）。
        """
        if not rows:
            return []
        records = [{
            "values": {
                key: [{"type": "text", "text": "" if val is None else str(val)}]
                for key, val in row.items()
            }
        } for row in rows]
        body = self._post("/wedoc/smartsheet/add_records", {
            "docid": docid,
            "sheet_id": sheet_id,
            "key_type": KEY_TYPE_FIELD_TITLE,
            "records": records,
        })
        return [r.get("record_id", "") for r in (body.get("records") or [])]

    def get_records(self, docid: str, sheet_id: str) -> list[dict]:
        """获取表格全部行。返回 [{record_id, values: {列名: [{type, text}]}}]。

        实测 get_records 返回的 values 是 {列名: [{"type":"text","text":"..."}]}，
        不是 FIELD_TITLE key_type——直接用列名当 key 就行。
        """
        body = self._post("/wedoc/smartsheet/get_records", {
            "docid": docid, "sheet_id": sheet_id,
        })
        return body.get("records") or []

    def update_records(self, docid: str, sheet_id: str,
                       updates: list[dict]) -> None:
        """按 record_id 回填同一行。updates 是 [{record_id, values: {列名: 文本值}}]。

        实测参数格式：records=[{record_id, values: {列名: [{type:"text","text":...}]}}]
        不需要 key_type，列名直接用中文列标题。
        """
        if not updates:
            return
        records = [{
            "record_id": u["record_id"],
            "values": {
                key: [{"type": "text", "text": "" if val is None else str(val)}]
                for key, val in u["values"].items()
            }
        } for u in updates]
        self._post("/wedoc/smartsheet/update_records", {
            "docid": docid,
            "sheet_id": sheet_id,
            "records": records,
        })

    def delete_records(self, docid: str, sheet_id: str,
                       record_ids: list[str]) -> None:
        """删行。"""
        if not record_ids:
            return
        self._post("/wedoc/smartsheet/delete_records", {
            "docid": docid, "sheet_id": sheet_id, "record_ids": record_ids,
        })

    # ------------------------------------------------------------ 内部

    def _post(self, path: str, payload: dict,
              retried: bool = False) -> dict:
        """POST JSON。token 失效自动重取一次重试；其余错误按层抛。"""
        token = self.get_token()
        try:
            resp = self._session.post(
                f"{self.base_url}{path}",
                params={"access_token": token},
                json=payload,
                timeout=self.timeout,
            )
            body = resp.json()
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            raise WeworkNetworkError(f"请求 {path} 网络失败: {exc}") from exc
        except ValueError as exc:
            raise WeworkNetworkError(f"请求 {path} 返回非 JSON") from exc

        errcode = body.get("errcode", 0)
        if errcode == 0:
            return body
        if errcode in TOKEN_EXPIRED_CODES and not retried:
            logger.info("token 失效(errcode=%s)，重取后重试 %s", errcode, path)
            self.get_token(force=True)
            return self._post(path, payload, retried=True)
        raise self._map_error(errcode, body.get("errmsg", ""), path)

    def _map_error(self, errcode: int, errmsg: str, where: str) -> WeworkOpenApiError:
        message = f"{where} 失败 errcode={errcode} errmsg={errmsg}"
        if errcode == 40013 or errcode == 40091:
            return WeworkTokenError(message, errcode, errmsg)
        if errcode in IP_FORBIDDEN_CODES:
            return WeworkIpError(
                message + "（提示：到自建应用后台配置「企业可信IP」，"
                "填部署机器的出网 IP）", errcode, errmsg)
        return WeworkApiError(message, errcode, errmsg)
