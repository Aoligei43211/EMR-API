# -*- coding: utf-8 -*-
"""企微自建应用 OpenAPI 客户端测试：注入假 Session，不碰企微。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from Scripts.clients.wxwork_openapi import (
    WeworkApiError,
    WeworkIpError,
    WeworkOpenApiClient,
    WeworkTokenError,
)


class FakeResp:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class FakeSession:
    """按调用顺序回放预设响应，并记录每个请求。

    calls 元素为 (method, url, json_payload)；gettoken 不进 calls。
    """

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls: list[tuple[str, str, dict]] = []

    def _handle(self, method, url, **kw):
        if isinstance(url, str) and "gettoken" in url:
            pass  # 换 token 的 GET，不记录
        else:
            self.calls.append((method, url, kw.get("json") or {}))
        return self._responses.pop(0)

    def get(self, url, **kw):
        return self._handle("GET", url, **kw)

    def post(self, url, **kw):
        return self._handle("POST", url, **kw)


TOKEN_OK = {"errcode": 0, "access_token": "T1", "expires_in": 7200}
TOKEN_OK2 = {"errcode": 0, "access_token": "T2", "expires_in": 7200}


def _client(responses):
    session = FakeSession(responses)
    client = WeworkOpenApiClient(
        corpid="wwcorp", corpsecret="sec", session=session, clock=lambda: 0.0,
    )
    return client, session


class TestToken:
    def test_token_cached(self):
        client, session = _client([
            FakeResp(TOKEN_OK),
            FakeResp({"errcode": 0, "records": [{"record_id": "r1"}]}),
            FakeResp({"errcode": 0, "records": [{"record_id": "r2"}]}),
        ])
        client.add_records("D", "S", [{"登记号": "1"}])
        client.add_records("D", "S", [{"登记号": "2"}])
        # gettoken 只发生一次（FakeSession 只记录 post，gettoken 也在回放里占位）
        assert session._responses == []  # 全部按序消费完

    def test_missing_credentials_raises(self):
        with pytest.raises(WeworkTokenError):
            WeworkOpenApiClient(corpid="", corpsecret="")

    def test_token_error_40013(self):
        client, _ = _client([
            FakeResp({"errcode": 40013, "errmsg": "invalid corpid"}),
        ])
        with pytest.raises(WeworkTokenError):
            client.get_token()

    def test_expired_token_retry_once(self):
        # 第一次 add_records 带 T1 → 42001；重取 T2 后成功
        client, session = _client([
            FakeResp(TOKEN_OK),
            FakeResp({"errcode": 42001, "errmsg": "access_token expired"}),
            FakeResp(TOKEN_OK2),
            FakeResp({"errcode": 0, "records": [{"record_id": "r1"}]}),
        ])
        ids = client.add_records("D", "S", [{"登记号": "1"}])
        assert ids == ["r1"]

    def test_expired_token_twice_raises(self):
        client, _ = _client([
            FakeResp(TOKEN_OK),
            FakeResp({"errcode": 42001, "errmsg": "expired"}),
            FakeResp(TOKEN_OK2),
            FakeResp({"errcode": 42001, "errmsg": "expired again"}),
        ])
        with pytest.raises(WeworkApiError):
            client.add_records("D", "S", [{"登记号": "1"}])


class TestErrorMapping:
    def test_ip_forbidden_60020(self):
        client, _ = _client([
            FakeResp(TOKEN_OK),
            FakeResp({"errcode": 60020, "errmsg": "not allow to access from your ip"}),
        ])
        with pytest.raises(WeworkIpError):
            client.list_sheets("D")

    def test_api_error_48002(self):
        client, _ = _client([
            FakeResp(TOKEN_OK),
            FakeResp({"errcode": 48002, "errmsg": "api unauthorized"}),
        ])
        with pytest.raises(WeworkIpError):
            client.list_sheets("D")

    def test_generic_api_error(self):
        client, _ = _client([
            FakeResp(TOKEN_OK),
            FakeResp({"errcode": 700001, "errmsg": "doc not found"}),
        ])
        with pytest.raises(WeworkApiError):
            client.list_sheets("D")


class TestSmartsheet:
    def test_create_admin_users_optional(self):
        # 实测：create_doc 允许 admin_users=[]（官方文档旧版说必填已松绑）
        client, session = _client([
            FakeResp(TOKEN_OK),
            FakeResp({"errcode": 0, "docid": "DOC", "url": "https://x"}),
        ])
        out = client.create_smartsheet("表", [])
        assert out["docid"] == "DOC"
        assert session.calls[0][2]["admin_users"] == []

    def test_create_payload_and_result(self):
        client, session = _client([
            FakeResp(TOKEN_OK),
            FakeResp({"errcode": 0, "docid": "DOC123", "url": "https://doc/x"}),
        ])
        out = client.create_smartsheet("电子病历-诊断回传", ["zhangsan"])
        assert out == {"docid": "DOC123", "url": "https://doc/x"}
        _, url, payload = session.calls[0]
        assert url.endswith("/wedoc/create_doc")
        assert payload["doc_type"] == 10
        assert payload["admin_users"] == ["zhangsan"]

    def test_list_sheets(self):
        client, session = _client([
            FakeResp(TOKEN_OK),
            FakeResp({"errcode": 0, "sheets": [
                {"sheet_id": "SHEET1", "title": "Sheet1"},
            ]}),
        ])
        assert client.list_sheets("D") == [{"sheet_id": "SHEET1", "title": "Sheet1"}]

    def test_add_fields_payload(self):
        client, session = _client([
            FakeResp(TOKEN_OK),
            FakeResp({"errcode": 0, "fields": [
                {"field_id": "F1", "field_title": "姓名", "field_type": "FIELD_TYPE_TEXT"},
            ]}),
        ])
        out = client.add_fields("D", "S",
                                [{"field_title": "姓名", "field_type": "FIELD_TYPE_TEXT"}])
        assert out[0]["field_id"] == "F1"
        assert session.calls[0][1].endswith("/wedoc/smartsheet/add_fields")
        assert session.calls[0][2]["fields"][0]["field_title"] == "姓名"

    def test_add_records_text_cells(self):
        client, session = _client([
            FakeResp(TOKEN_OK),
            FakeResp({"errcode": 0, "records": [{"record_id": "r9"}]}),
        ])
        ids = client.add_records("D", "S", [{"姓名": "张三", "就诊ID": 1000001}])
        assert ids == ["r9"]
        _, _, payload = session.calls[0]
        assert payload["key_type"] == "CELL_VALUE_KEY_TYPE_FIELD_TITLE"
        record = payload["records"][0]["values"]
        assert record["姓名"] == [{"type": "text", "text": "张三"}]
        assert record["就诊ID"] == [{"type": "text", "text": "1000001"}]  # None/数字转 str

    def test_add_records_empty_rows_noop(self):
        client, session = _client([FakeResp(TOKEN_OK)])
        assert client.add_records("D", "S", []) == []
        assert session.calls == []
