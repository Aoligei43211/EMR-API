"""EmrCenterClient 测试 —— mock requests.Session，不依赖真实内网。"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from Scripts.clients.emr_center import (
    EmrCenterClient,
    EmrCenterNoChart,
    EmrCenterTimeout,
    EmrCenterHttpError,
    EmrCenterContentError,
)


@pytest.fixture
def client():
    return EmrCenterClient(
        base_url="http://test.example.com:9050",
        timeout=2,
        retry=0,  # 测试用不重试，减少等待
    )


# ---------------------------------------------------------------- query_blws

class TestQueryBlws:
    def test_returns_children(self, client):
        # mock session.get
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "success": True,
            "result": [
                {"children": [
                    {"id": "DOC1-1", "title": "门诊病历"},
                    {"id": "DOC1-2", "title": "检查报告"},
                ]},
                {"children": [
                    {"id": "DOC2-1", "title": "住院病历"},
                ]},
            ],
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(client._session, "get", return_value=mock_resp):
            docs = client.query_blws("ADM001")

        assert len(docs) == 3
        assert docs[0]["id"] == "DOC1-1"
        assert docs[2]["id"] == "DOC2-1"

    def test_no_children_raises_no_chart(self, client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"success": True, "result": []}
        mock_resp.raise_for_status = MagicMock()

        with patch.object(client._session, "get", return_value=mock_resp):
            with pytest.raises(EmrCenterNoChart) as excinfo:
                client.query_blws("ADM_EMPTY")

        assert "ADM_EMPTY" in excinfo.value.adm_id

    def test_string_true_success(self, client):
        """东华接口 success 字段有时是 string 'true' 不是 boolean。"""
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "success": "true",
            "result": [{"children": [{"id": "X"}]}],
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(client._session, "get", return_value=mock_resp):
            docs = client.query_blws("ADM_STR")
        assert len(docs) == 1


# ---------------------------------------------------------------- get_blws_content

class TestGetBlwsContent:
    def test_returns_html(self, client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "success": True,
            "result": {"result": {"htmlStr": "<span>测试HTML</span>"}},
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(client._session, "get", return_value=mock_resp):
            html = client.get_blws_content("DOC001")

        assert html == "<span>测试HTML</span>"

    def test_missing_htmlstr_raises_content(self, client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "success": True,
            "result": {},  # 缺少 result.htmlStr
        }
        mock_resp.raise_for_status = MagicMock()

        with patch.object(client._session, "get", return_value=mock_resp):
            with pytest.raises(EmrCenterContentError):
                client.get_blws_content("DOC_BAD")


# ---------------------------------------------------------------- 内部请求异常

class TestInternalRequest:
    def test_http_500_raises_http_error(self, client):
        mock_resp = MagicMock()
        from requests.exceptions import HTTPError
        mock_resp.status_code = 500
        mock_resp.text = "server error"
        mock_resp.raise_for_status.side_effect = HTTPError(response=mock_resp)

        with patch.object(client._session, "get", return_value=mock_resp):
            with pytest.raises(EmrCenterHttpError) as excinfo:
                client.get_blws_content("DOC001")

        assert excinfo.value.status_code == 500

    def test_timeout_raises_timeout(self, client):
        from requests.exceptions import Timeout

        with patch.object(client._session, "get", side_effect=Timeout("timeout")):
            with pytest.raises(EmrCenterTimeout):
                client.get_blws_content("DOC001")


# ---------------------------------------------------------------- get_first_emr_html 便捷方法

class TestGetFirstEmrHtml:
    def test_convenience_returns_first(self, client):
        with patch.object(client, "query_blws", return_value=[
            {"id": "DOC_FIRST", "title": "第一份"},
            {"id": "DOC_SECOND", "title": "第二份"},
        ]):
            with patch.object(client, "get_blws_content", return_value="<html>内容</html>"):
                doc_id, html = client.get_first_emr_html("ADM001")

        assert doc_id == "DOC_FIRST"
        assert html == "<html>内容</html>"
