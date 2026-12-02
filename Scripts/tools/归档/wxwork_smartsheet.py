# -*- coding: utf-8 -*-
"""企微智能表格 OpenAPI 封装（骨架，待 docid/权限实测后启用）。

与 push_to_wxwork.py 的区别：
    webhook       只能 add_records（新增一行），URL 里的 key 就绑定了表；
    OpenAPI       能 get_sheet / get_records / update_records / delete_records，
                  但必须带 docid + sheet_id，且要 corpid + 自建应用 Secret
                  + 企业可信 IP + 文档「可调用的应用」授权。

本文件现在能写的部分：
    - 接口形态与异常分层（结构确定，官方文档已给）
    - 日期格式转换：OpenAPI 用 "2026-04-19 00:00:00"，webhook 用毫秒时间戳，
      两者搞混不会报错但会写出 1970 年，必须由本文件统一转换
    - token 缓存与失效重取（40014/42001）

尚不能写的部分（见设计文档 D3 / 方案集附录 B 五个实验）：
    - docid 从哪来（客户端手建表能否取到）
    - update_records 只传部分字段时，未传列是否保留原值
    - 文本字段换行是否保留
    - get_records 的分页上限
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional

import requests

logger = logging.getLogger("wxwork_smartsheet")

DEFAULT_BASE = "https://qyapi.weixin.qq.com"
# access_token 有效期 7200 秒，提前 200 秒刷新，避免临界失效
TOKEN_TTL_SEC = 7000


# ---------------------------------------------------------------- 异常分层

class SmartSheetError(Exception):
    """智能表格接口基类异常。"""

    def __init__(self, message: str, errcode: Optional[int] = None):
        super().__init__(message)
        self.errcode = errcode


class SmartSheetAuthError(SmartSheetError):
    """corpid / secret 有误，或 token 取不到。"""


class SmartSheetPermissionError(SmartSheetError):
    """无文档权限或 IP 不在可信列表（errcode 48002 / 60020）。"""


class SmartSheetHttpError(SmartSheetError):
    """HTTP 层失败或响应非 JSON。"""


# ---------------------------------------------------------------- 值格式

def to_openapi_datetime(date_str: Optional[str]) -> Optional[str]:
    """`2026-04-19` → `2026-04-19 00:00:00`（OpenAPI 日期列格式）。

    注意：**不要**拿 webhook 的毫秒时间戳来用，格式反了不会报错，
    但表里会显示 1970 年。
    """
    if not date_str:
        return None
    text = str(date_str).strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return f"{text} 00:00:00"
    if len(text) >= 16:
        return text[:19] if len(text) >= 19 else f"{text[:16]}:00"
    return None


# ---------------------------------------------------------------- 客户端

class SmartSheetClient:
    """智能表格 OpenAPI 客户端。所有方法都需要 docid + sheet_id。"""

    def __init__(self, corpid: str, corpsecret: str,
                 base_url: str = DEFAULT_BASE, timeout: int = 15,
                 http_post: Optional[Callable[[str, dict], dict]] = None) -> None:
        self.corpid = corpid
        self.corpsecret = corpsecret
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._post_impl = http_post or self._http_post
        self._token: Optional[str] = None
        self._token_at: float = 0.0

    # ---------- 底层 ----------

    def _http_post(self, path: str, payload: dict) -> dict:
        url = self.base_url + path
        try:
            resp = requests.post(url, json=payload, timeout=self.timeout)
        except requests.exceptions.Timeout as exc:
            raise SmartSheetHttpError(f"请求超时: {url}") from exc
        except requests.exceptions.ConnectionError as exc:
            raise SmartSheetHttpError(f"连接失败: {url}") from exc
        if resp.status_code != 200:
            raise SmartSheetHttpError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            return resp.json()
        except ValueError as exc:
            raise SmartSheetHttpError(f"响应非 JSON: {resp.text[:200]}") from exc

    @staticmethod
    def _check(data: dict, action: str) -> dict:
        """统一检查 errcode，按错误类型分异常。"""
        errcode = data.get("errcode", 0)
        if errcode == 0:
            return data
        msg = f"{action} 失败: errcode={errcode} errmsg={data.get('errmsg')}"
        if errcode in (48002, 60020):
            raise SmartSheetPermissionError(msg, errcode)
        if errcode in (40001, 40013, 40014, 42001):
            raise SmartSheetAuthError(msg, errcode)
        raise SmartSheetError(msg, errcode)

    # ---------- token ----------

    def get_token(self, force: bool = False) -> str:
        """取 access_token，进程内缓存 7000 秒。"""
        if not force and self._token and (time.monotonic() - self._token_at) < TOKEN_TTL_SEC:
            return self._token

        data = self._post_impl("/cgi-bin/gettoken", {
            "corpid": self.corpid, "corpsecret": self.corpsecret,
        })
        self._check(data, "gettoken")
        token = data.get("access_token")
        if not token:
            raise SmartSheetAuthError("gettoken 未返回 access_token")
        self._token = token
        self._token_at = time.monotonic()
        logger.info("access_token 已刷新")
        return token

    def _call(self, path: str, payload: dict, action: str) -> dict:
        """带 token 的调用；token 失效自动重取一次。"""
        data = self._post_impl(f"{path}?access_token={self.get_token()}", payload)
        if data.get("errcode") in (40014, 42001):
            logger.warning("token 失效，重取后重试: %s", action)
            data = self._post_impl(f"{path}?access_token={self.get_token(force=True)}",
                                   payload)
        return self._check(data, action)

    # ---------- 业务接口 ----------

    def get_sheet(self, docid: str) -> dict:
        """取文档下的子表列表（用于拿到 sheet_id）。[待实测] docid 获取方式见 D3。"""
        return self._call("/cgi-bin/wedoc/smartsheet/get_sheet",
                          {"docid": docid}, "get_sheet")

    def get_records(self, docid: str, sheet_id: str) -> dict:
        """读记录。分页上限 [待实测]，大表需按 offset/limit 循环拉。"""
        return self._call("/cgi-bin/wedoc/smartsheet/get_records",
                          {"docid": docid, "sheet_id": sheet_id}, "get_records")

    def add_records(self, docid: str, sheet_id: str,
                    records: list[dict]) -> dict:
        """新增行（values 用字段 ID）。文档已存在时优先用 webhook，成本更低。"""
        return self._call("/cgi-bin/wedoc/smartsheet/add_records",
                          {"docid": docid, "sheet_id": sheet_id,
                           "records": records}, "add_records")

    def update_records(self, docid: str, sheet_id: str,
                       records: list[dict]) -> dict:
        """按 record_id 更新指定行。

        只传要改的字段，未传列是否保持原值 [待实测]（方案集实验 3），
        未验证前不要用在生产表上，否则可能清空人填列。
        """
        return self._call("/cgi-bin/wedoc/smartsheet/update_records",
                          {"docid": docid, "sheet_id": sheet_id,
                           "records": records}, "update_records")
