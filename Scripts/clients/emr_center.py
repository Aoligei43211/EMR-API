# -*- coding: utf-8 -*-
"""病历中心客户端 —— 封装两个内网接口。

接口：
    1. GET /customer/center/queryBlws?id=<PAADM_RowID>&fromCenter=true
       → 按就诊 id 取病历文档数组，展平 children[] 后返回。
    2. GET /customer/center/getBlwsContent?instanceDataId=<doc_id>&fromCenter=true
       → 按文档 id 取 HTML 字符串（路径 result.result.htmlStr）。

设计：
    - 用 requests.Session() 做连接池复用，避免每次请求新建连接。
    - 连接失败/超时自动重试，次数与间隔由 settings 配置。
    - 异常分层继承 EmrCenterError，调用方可精确捕获：
        EmrCenterTimeout    → 上游超时（重试耗尽）
        EmrCenterNoChart    → 就诊 id 无任何病历文档
        EmrCenterHttpError  → HTTP 非 200 或 JSON 里 success=false
        EmrCenterContentError → HTML 字段缺失或为空
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Optional

import requests


# ---------------------------------------------------------------- 异常层

class EmrCenterError(Exception):
    """病历中心接口调用的基类异常。"""

    def __init__(self, message: str, adm_id: Optional[str] = None,
                 doc_id: Optional[str] = None):
        super().__init__(message)
        self.adm_id = adm_id
        self.doc_id = doc_id


class EmrCenterTimeout(EmrCenterError):
    """上游接口超时（重试耗尽）。"""


class EmrCenterNoChart(EmrCenterError):
    """就诊 id 在客户中心无任何病历文档。"""


class EmrCenterHttpError(EmrCenterError):
    """HTTP 非 200 或 JSON 里 success=false。"""

    def __init__(self, message: str, status_code: Optional[int] = None,
                 response_text: str = "", **kwargs):
        super().__init__(message, **kwargs)
        self.status_code = status_code
        self.response_text = response_text[:500] if response_text else ""


class EmrCenterContentError(EmrCenterError):
    """返回结构里找不到 htmlStr 字段，或 htmlStr 为空。"""


# ---------------------------------------------------------------- 客户端

logger = logging.getLogger("emr_center_client")


class EmrCenterClient:
    """病历中心 API 客户端。

    Parameters
    ----------
    base_url : str
        客户中心 base URL，如 http://<内网客户中心地址>:9050
    query_path : str
        queryBlws 接口路径
    content_path : str
        getBlwsContent 接口路径
    from_center : str
        fromCenter 参数固定值，默认 "true"
    timeout : int
        单次请求超时秒数
    retry : int
        重试次数（不含首次），默认 2 → 共 3 次尝试
    """

    def __init__(
        self,
        base_url: str,
        query_path: str = "/customer/center/queryBlws",
        content_path: str = "/customer/center/getBlwsContent",
        from_center: str = "true",
        timeout: int = 30,
        retry: int = 2,
        cache_ttl_sec: int = 300,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.query_url = self.base_url + query_path
        self.content_url = self.base_url + content_path
        self.from_center = from_center
        self.timeout = timeout
        self.retry = retry
        self.cache_ttl = cache_ttl_sec
        self._cache: dict[str, tuple[float, object]] = {}
        self._session: requests.Session = requests.Session()
        self._session.headers.update({
            "User-Agent": "emr-api-client/1.0",
            "Accept": "application/json",
        })
        logger.info("EmrCenterClient 初始化: base=%s timeout=%ds retry=%d cache_ttl=%ds",
                     self.base_url, self.timeout, self.retry, self.cache_ttl)

    # ---------- 配置加载 ----------

    @classmethod
    def from_settings(cls, settings_path: str | Path) -> "EmrCenterClient":
        """从 settings.json 加载配置创建客户端。"""
        settings_path = Path(settings_path)
        if not settings_path.exists():
            raise FileNotFoundError(
                f"配置文件不存在：{settings_path}（复制 settings.example.json 创建 settings.json）"
            )
        with open(settings_path, "r", encoding="utf-8") as f:
            settings = json.load(f)
        return cls(
            base_url=settings["center_base_url"],
            query_path=settings["query_blws_path"],
            content_path=settings["get_blws_content_path"],
            from_center=settings.get("from_center", "true"),
            timeout=int(settings.get("request_timeout_sec", 30)),
            retry=int(settings.get("retry_times", 2)),
        )

    # ---------- 内部请求 ----------

    def _get(self, url: str, params: dict, adm_id: Optional[str] = None,
             doc_id: Optional[str] = None) -> dict:
        """带重试的 GET，返回 JSON dict。失败分层抛异常。"""
        last_error: Optional[Exception] = None
        for attempt in range(self.retry + 1):
            try:
                resp = self._session.get(url, params=params, timeout=self.timeout)
                resp.raise_for_status()
                data = resp.json()
                # 东华接口 success 有 boolean 和 string 两种可能
                success = data.get("success")
                if success is False or (isinstance(success, str) and success.lower() != "true"):
                    raise EmrCenterHttpError(
                        f"接口返回 success={success} message={data.get('message')}",
                        status_code=resp.status_code,
                        response_text=resp.text,
                        adm_id=adm_id, doc_id=doc_id,
                    )
                return data
            except requests.exceptions.Timeout as exc:
                last_error = exc
                logger.warning("请求超时(第%d次) url=%s params=%s: %s",
                               attempt + 1, url, params, exc)
            except requests.exceptions.ConnectionError as exc:
                last_error = exc
                logger.warning("连接失败(第%d次) url=%s params=%s: %s",
                               attempt + 1, url, params, exc)
            except requests.exceptions.HTTPError as exc:
                resp_text = ""
                if exc.response is not None:
                    resp_text = exc.response.text
                raise EmrCenterHttpError(
                    f"HTTP {exc.response.status_code if exc.response else 'unknown'}: {exc}",
                    status_code=exc.response.status_code if exc.response else None,
                    response_text=resp_text,
                    adm_id=adm_id, doc_id=doc_id,
                ) from exc
            except json.JSONDecodeError as exc:
                raise EmrCenterHttpError(
                    f"响应不是合法 JSON: {exc}",
                    response_text=str(exc),
                    adm_id=adm_id, doc_id=doc_id,
                ) from exc

            # 重试等待：1s, 2s, 3s ...
            if attempt < self.retry:
                time.sleep(1 + attempt)

        raise EmrCenterTimeout(
            f"请求重试耗尽({self.retry + 1}次): {last_error}",
            adm_id=adm_id, doc_id=doc_id,
        )

    # ---------- 缓存辅助 ----------

    def _cache_get(self, key: str):
        """返回缓存值或 None（已过期视为 miss）。"""
        entry = self._cache.get(key)
        if entry is None:
            return None
        ts, value = entry
        if time.monotonic() - ts > self.cache_ttl:
            self._cache.pop(key, None)
            return None
        return value

    def _cache_set(self, key: str, value) -> None:
        self._cache[key] = (time.monotonic(), value)

    def cache_clear(self) -> None:
        """清空全部缓存（部署/重启/显式失效时用）。"""
        self._cache.clear()

    def cache_info(self) -> dict:
        """返回缓存命中/大小等统计。"""
        now = time.monotonic()
        active = [k for k, (ts, _) in self._cache.items() if now - ts <= self.cache_ttl]
        return {"总条目": len(self._cache), "活跃条目": len(active),
                "ttl_sec": self.cache_ttl}

    # ---------- 公开接口 ----------

    def query_blws(self, adm_id: str) -> list[dict]:
        """就诊 id → 病历文档数组。

        返回 list[dict]，每个元素是文档对象（含 id、title 等）。
        如果无病历抛 EmrCenterNoChart。
        自动缓存结果 cache_ttl_sec（默认 300s）。
        """
        cache_key = f"q:{adm_id}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            logger.debug("query_blws 缓存命中 adm_id=%s", adm_id)
            return cached

        data = self._get(
            self.query_url,
            params={"id": adm_id, "fromCenter": self.from_center},
            adm_id=adm_id,
        )
        # 东华接口结构：data["result"] 是顶层数组，每个元素有 children[]
        result = data.get("result") or []
        children: list[dict] = []
        for item in result:
            if isinstance(item, dict):
                children.extend(item.get("children", []))
        if not children:
            raise EmrCenterNoChart(
                f"就诊 id {adm_id} 在客户中心无病历文档",
                adm_id=adm_id,
            )
        self._cache_set(cache_key, children)
        logger.debug("query_blws adm_id=%s 文档数=%d 首文档=%s",
                      adm_id, len(children), children[0].get("id"))
        return children

    def get_blws_content(self, doc_id: str) -> str:
        """文档 id → HTML 字符串。

        抛 EmrCenterContentError 如果 htmlStr 缺失或为空。
        自动缓存结果 cache_ttl_sec（默认 300s）。
        """
        cache_key = f"c:{doc_id}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            logger.debug("get_blws_content 缓存命中 doc_id=%s", doc_id)
            return cached

        data = self._get(
            self.content_url,
            params={"instanceDataId": doc_id, "fromCenter": self.from_center},
            doc_id=doc_id,
        )
        # 嵌套路径：result.result.htmlStr
        try:
            html_str = data["result"]["result"]["htmlStr"]
        except (KeyError, TypeError) as exc:
            raise EmrCenterContentError(
                f"响应结构缺少 htmlStr 字段: {exc}",
                doc_id=doc_id,
            ) from exc
        if not html_str or not html_str.strip():
            raise EmrCenterContentError(
                f"htmlStr 为空: doc_id={doc_id}",
                doc_id=doc_id,
            )
        self._cache_set(cache_key, html_str)
        logger.debug("get_blws_content doc_id=%s html_len=%d",
                      doc_id, len(html_str))
        return html_str

    def get_first_emr_html(self, adm_id: str) -> tuple[str, str]:
        """便捷方法：就诊 id → (doc_id, html_str)，自动取第一份文档。"""
        docs = self.query_blws(adm_id)
        first = docs[0]
        doc_id = first.get("id")
        if not doc_id:
            raise EmrCenterContentError(
                f"首文档无 id 字段: {first}", adm_id=adm_id
            )
        html = self.get_blws_content(doc_id)
        return doc_id, html

    def close(self) -> None:
        """关闭连接池。"""
        self._session.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
