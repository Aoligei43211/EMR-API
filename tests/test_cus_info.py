# -*- coding: utf-8 -*-
"""CusInfoClient 单元测试 —— 不依赖真实内网，mock requests.Session.post。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import requests

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from Scripts.clients.cus_info import (
    CusInfoClient,
    CusInfoNoAdm,
    CusInfoHttpError,
    CusInfoTimeout,
    normalize_date,
)


# ---------------------------------------------------------------- 假响应

class FakeResponse:
    def __init__(self, payload, status_code=200, text=""):
        self._payload = payload
        self.status_code = status_code
        self.text = text or str(payload)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(
                f"HTTP {self.status_code}", response=self
            )

    def json(self):
        return self._payload


ROWS = [
    {"reg_no": "0000000001", "adm_date": "2021-12-26", "id": 734770, "adm_type": "O"},
    {"reg_no": "0000000001", "adm_date": "2022-05-08", "id": 974783, "adm_type": "O"},
    {"reg_no": "0000000001", "adm_date": "2022-05-08", "id": 974782, "adm_type": "O"},
    {"reg_no": "0000000001", "adm_date": "2023-01-15", "id": 1267914, "adm_type": "E"},
]


def _client_with(payload=None, status_code=200, retry=0):
    client = CusInfoClient(base_url="http://fake:8082", retry=retry)
    client._session.post = lambda *a, **kw: FakeResponse(
        payload if payload is not None else {
            "code": 0, "msg": "success",
            "data": {"success": True, "rowData": ROWS},
        },
        status_code=status_code,
    )
    return client


# ---------------------------------------------------------------- 日期归一

class TestNormalizeDate:
    @pytest.mark.parametrize("raw,expected", [
        ("2026-04-19", "2026-04-19"),
        ("2026/4/19", "2026-04-19"),
        ("2026年04月19日", "2026-04-19"),
        ("20260419", "2026-04-19"),
        ("2026-04-19 10:30:00", "2026-04-19"),
    ])
    def test_supported_formats(self, raw, expected):
        assert normalize_date(raw) == expected

    @pytest.mark.parametrize("raw", ["", "去年三月", "19-04-2026", None])
    def test_invalid_raises(self, raw):
        with pytest.raises(ValueError):
            normalize_date(raw)


# ---------------------------------------------------------------- 查询

class TestListAdmissions:
    def test_returns_rows(self):
        client = _client_with()
        rows = client.list_admissions("0000000001")
        assert len(rows) == 4
        assert rows[0]["id"] == 734770


class TestFindAdmissions:
    def test_unique_match(self):
        client = _client_with()
        rows = client.find_admissions("0000000001", "2021-12-26")
        assert len(rows) == 1
        assert rows[0]["id"] == 734770
        assert rows[0]["adm_type"] == "O"

    def test_date_normalized_before_match(self):
        client = _client_with()
        rows = client.find_admissions("0000000001", "2023年01月15日")
        assert rows[0]["id"] == 1267914

    def test_no_record_on_date(self):
        client = _client_with()
        with pytest.raises(CusInfoNoAdm) as exc_info:
            client.find_admissions("0000000001", "2025-01-01")
        # 错误信息里带可用日期，便于排查
        assert "2021-12-26" in str(exc_info.value)
        assert "2022-05-08" in str(exc_info.value)

    def test_empty_rows(self):
        client = _client_with(payload={"code": 0, "data": {"rowData": []}})
        with pytest.raises(CusInfoNoAdm):
            client.find_admissions("0000000001", "2021-12-26")

    def test_same_day_returns_all(self):
        """同日重复登记：不过滤、不判歧义，全量返回交给上层探测。"""
        client = _client_with()
        rows = client.find_admissions("0000000001", "2022-05-08")
        assert sorted(r["id"] for r in rows) == [974782, 974783]


class TestUpstreamErrors:
    def test_business_code_non_zero(self):
        client = _client_with(payload={"code": 500, "msg": "服务异常"})
        with pytest.raises(CusInfoHttpError) as exc_info:
            client.list_admissions("0000000001")
        assert "500" in str(exc_info.value)

    def test_http_status_error(self):
        client = _client_with(payload={"code": 0}, status_code=500)
        with pytest.raises(CusInfoHttpError):
            client.list_admissions("0000000001")

    def test_timeout(self, monkeypatch):
        client = CusInfoClient(base_url="http://fake:8082", retry=0)

        def _raise(*a, **kw):
            raise requests.exceptions.Timeout("timed out")

        monkeypatch.setattr(client._session, "post", _raise)
        with pytest.raises(CusInfoTimeout):
            client.list_admissions("0000000001")
