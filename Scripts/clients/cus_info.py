# -*- coding: utf-8 -*-
"""就诊 id 解析客户端 —— 登记号 + 日期 → PAADM_RowID。

上游接口（见 文档与工作流/接口工具/根据登记号查询就诊id.md）：
    POST http://<登记号服务地址>:8082/data-service/api/internal/base/cus-info/id
    body: {"regNo": "0000000001"}
    → data.rowData[] 每条含 reg_no / adm_date / id / adm_type

该接口只接受登记号，一次返回该患者全部就诊记录，
所以"登记号 + 日期"的锁定在客户端侧完成：按日期过滤 rowData。

异常分层（继承 CusInfoError）：
    CusInfoTimeout    上游超时（重试耗尽）
    CusInfoNoAdm      该登记号无就诊记录，或指定日期无记录
    CusInfoAmbiguous  同一天存在多条就诊记录，无法唯一锁定
    CusInfoHttpError  HTTP 非 200 或业务码非 0
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Optional

import requests

logger = logging.getLogger("cus_info_client")


# ---------------------------------------------------------------- 异常层

class CusInfoError(Exception):
    """登记号换算就诊 id 的基类异常。"""

    def __init__(self, message: str, reg_no: Optional[str] = None):
        super().__init__(message)
        self.reg_no = reg_no


class CusInfoTimeout(CusInfoError):
    """上游接口超时（重试耗尽）。"""


class CusInfoNoAdm(CusInfoError):
    """无就诊记录。"""


class CusInfoAmbiguous(CusInfoError):
    """同一日期有多条就诊记录，无法唯一锁定。"""

    def __init__(self, message: str, candidates: list[dict], **kwargs):
        super().__init__(message, **kwargs)
        self.candidates = candidates


class CusInfoHttpError(CusInfoError):
    """HTTP 非 200 或业务码非 0。"""

    def __init__(self, message: str, status_code: Optional[int] = None,
                 response_text: str = "", **kwargs):
        super().__init__(message, **kwargs)
        self.status_code = status_code
        self.response_text = response_text[:500] if response_text else ""


# ---------------------------------------------------------------- 日期归一

_DATE_PATTERNS = (
    re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})"),
    re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})"),
    re.compile(r"^(\d{4})\.(\d{1,2})\.(\d{1,2})"),
    re.compile(r"^(\d{4})年(\d{1,2})月(\d{1,2})日"),
    re.compile(r"^(\d{4})(\d{2})(\d{2})$"),
)


def normalize_date(value: str) -> str:
    """把多种日期写法统一成 YYYY-MM-DD。

    支持：2026-04-19 / 2026/04/19 / 2026.04.19 / 2026年04月19日 / 20260419
    以及带时间的 2026-04-19 10:30:00（只取日期部分）。
    无法识别时抛 ValueError。
    """
    if not value:
        raise ValueError("日期为空")
    text = str(value).strip()
    for pattern in _DATE_PATTERNS:
        m = pattern.match(text)
        if m:
            y, mo, d = m.groups()
            return f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"
    raise ValueError(f"无法识别的日期格式: {value!r}（支持 2026-04-19 / 2026/04/19 / 2026年04月19日）")


# ---------------------------------------------------------------- 客户端

class CusInfoClient:
    """登记号 → 就诊记录列表，并按日期锁定单条。"""

    def __init__(self, base_url: str,
                 path: str = "/data-service/api/internal/base/cus-info/id",
                 timeout: int = 30, retry: int = 2) -> None:
        self.base_url = base_url.rstrip("/")
        self.url = self.base_url + path
        self.timeout = timeout
        self.retry = retry
        self._session = requests.Session()
        self._session.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        logger.info("CusInfoClient 初始化: url=%s timeout=%ds retry=%d",
                    self.url, self.timeout, self.retry)

    @classmethod
    def from_settings(cls, settings_path: str | Path) -> "CusInfoClient":
        settings_path = Path(settings_path)
        with open(settings_path, "r", encoding="utf-8") as f:
            settings = json.load(f)
        return cls(
            base_url=settings["cus_info_base_url"],
            path=settings["cus_info_path"],
            timeout=int(settings.get("request_timeout_sec", 30)),
            retry=int(settings.get("retry_times", 2)),
        )

    # ---------- 内部请求 ----------

    def _post(self, payload: dict, reg_no: Optional[str] = None) -> dict:
        last_error: Optional[Exception] = None
        for attempt in range(self.retry + 1):
            try:
                resp = self._session.post(self.url, json=payload, timeout=self.timeout)
                resp.raise_for_status()
                data = resp.json()
                if data.get("code") != 0:
                    raise CusInfoHttpError(
                        f"接口返回 code={data.get('code')} msg={data.get('msg')}",
                        status_code=resp.status_code,
                        response_text=resp.text,
                        reg_no=reg_no,
                    )
                return data
            except requests.exceptions.Timeout as exc:
                last_error = exc
                logger.warning("请求超时(第%d次) url=%s: %s", attempt + 1, self.url, exc)
            except requests.exceptions.ConnectionError as exc:
                last_error = exc
                logger.warning("连接失败(第%d次) url=%s: %s", attempt + 1, self.url, exc)
            except requests.exceptions.HTTPError as exc:
                raise CusInfoHttpError(
                    f"HTTP {exc.response.status_code if exc.response else 'unknown'}: {exc}",
                    status_code=exc.response.status_code if exc.response else None,
                    response_text=exc.response.text if exc.response is not None else "",
                    reg_no=reg_no,
                ) from exc
            except json.JSONDecodeError as exc:
                raise CusInfoHttpError(
                    f"响应不是合法 JSON: {exc}", reg_no=reg_no
                ) from exc

            if attempt < self.retry:
                time.sleep(1 + attempt)

        raise CusInfoTimeout(
            f"请求重试耗尽({self.retry + 1}次): {last_error}", reg_no=reg_no
        )

    # ---------- 公开接口 ----------

    def list_admissions(self, reg_no: str) -> list[dict]:
        """登记号 → 该患者全部就诊记录（rowData 原样）。"""
        data = self._post({"regNo": reg_no}, reg_no=reg_no)
        rows = ((data.get("data") or {}).get("rowData")) or []
        return [r for r in rows if isinstance(r, dict)]

    def find_admissions(self, reg_no: str, adm_date: str) -> list[dict]:
        """登记号 + 日期 → 该日期下的全部就诊记录（可能多条）。

        只负责按日期过滤，不判断歧义——同一日期可能在接口里返回多条
        （实测有同日重复登记的情况），是否可用要由调用方结合病历是否存在判断。

        抛：
            ValueError    日期格式无法识别
            CusInfoNoAdm  无任何记录，或该日期无记录
        """
        target = normalize_date(adm_date)
        rows = self.list_admissions(reg_no)
        if not rows:
            raise CusInfoNoAdm(f"登记号 {reg_no} 无任何就诊记录", reg_no=reg_no)

        matched: list[dict] = []
        for row in rows:
            raw = row.get("adm_date")
            try:
                if normalize_date(str(raw)) == target:
                    matched.append(row)
            except ValueError:
                continue

        if not matched:
            available = sorted({
                str(r.get("adm_date")) for r in rows if r.get("adm_date")
            })
            raise CusInfoNoAdm(
                f"登记号 {reg_no} 在 {target} 无就诊记录；"
                f"该患者共有 {len(available)} 个就诊日期：{', '.join(available)}",
                reg_no=reg_no,
            )

        logger.info("登记号 %s 在 %s 命中 %d 条就诊记录: %s",
                    reg_no, target, len(matched),
                    [m.get("id") for m in matched])
        return matched

    def close(self) -> None:
        self._session.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
