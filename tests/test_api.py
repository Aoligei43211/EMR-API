"""API 路由测试 —— httpx TestClient + FastAPI dependency_overrides。

不依赖真实内网接口：EmrCenterClient 与 CusInfoClient 都通过
app.dependency_overrides 替换成 MagicMock。
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from fastapi.testclient import TestClient

from Scripts.api.main import app
from Scripts.api.deps import get_client, get_cus_info_client, reset_client
from Scripts.clients.cus_info import (
    CusInfoNoAdm,
    CusInfoAmbiguous,
    CusInfoTimeout,
    CusInfoHttpError,
)
from Scripts.clients.emr_center import (
    EmrCenterNoChart,
    EmrCenterTimeout,
    EmrCenterHttpError,
    EmrCenterContentError,
)


# ---------------------------------------------------------------- Fixtures

@pytest.fixture(autouse=True)
def _clean_deps():
    """每个测试前后清理单例和 dependency_overrides。"""
    reset_client()
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    return TestClient(app)


def _override(emr=None, cus_info=None):
    """替换两个上游 client 依赖。未提供的一端用默认 mock。"""
    emr = emr or MagicMock()
    cus_info = cus_info or MagicMock()
    app.dependency_overrides[get_client] = lambda: emr
    app.dependency_overrides[get_cus_info_client] = lambda: cus_info
    return emr, cus_info


def _default_cus_info(adm_id="12345", adm_date="2026-03-15"):
    mock = MagicMock()
    mock.find_admissions.return_value = [
        {"id": adm_id, "adm_date": adm_date, "adm_type": "O"},
    ]
    return mock


# ---------------------------------------------------------------- mock 数据

SAMPLE_HTML = (
    '<table border="1"><tbody>'
    '<tr><td>姓名:</td><td><span style="code:Header_V001_L0040">张三</span></td>'
    '<td>性别:</td><td><span style="code:Header_V001_L0041">男</span></td>'
    '<td>年龄:</td><td><span style="code:Header_V001_L0042">30岁</span></td>'
    '<td>登记号:</td><td><span style="code:Header_V001_L0043">REG001</span></td></tr>'
    '<tr><td colspan="4">就诊时间：<span style="code:Header_V001_D0001">2026年03月15日</span>'
    '科室：<span style="code:Header_V001_L0045">全科门诊</span></td></tr>'
    '</tbody></table>'
    '<table border="1"><tbody>'
    '<tr><td>主诉：</td><td><span usage="1" type="start" name="X||1^S002"/>发热3天'
    '<span usage="1" type="end" name="X||1^S002"/></td></tr>'
    '<tr><td>现病史：</td><td><span usage="1" type="start" name="X||1^S003"/>三天前受凉后发热'
    '<span usage="1" type="end" name="X||1^S003"/></td></tr>'
    '<tr><td>既往史：</td><td><span usage="1" type="start" name="X||1^S004"/>高血压'
    '<span usage="1" type="end" name="X||1^S004"/></td></tr>'
    '<tr><td>过敏史：</td><td><span usage="1" type="start" name="X||1^S017"/>青霉素'
    '<span usage="1" type="end" name="X||1^S017"/></td></tr>'
    '<tr><td>体格检查：</td><td><span usage="1" type="start" name="X||1^S010"/>体温38.5℃'
    '<span usage="1" type="end" name="X||1^S010"/></td></tr>'
    '<tr><td>辅助检查：</td><td><span usage="1" type="start" name="X||1^S011"/>血常规WBC升高'
    '<span usage="1" type="end" name="X||1^S011"/></td></tr>'
    '<tr><td>诊断：</td><td><span usage="1" type="start" name="X||1^S007"/>'
    '1.上呼吸道感染<br/>2.急性支气管炎'
    '<span usage="1" type="end" name="X||1^S007"/></td></tr>'
    '<tr><td>处理：</td><td><span usage="1" type="start" name="X||1^S015"/>多喝水'
    '<span usage="1" type="end" name="X||1^S015"/></td></tr>'
    '<tr><td>医师签名：</td><td><span usage="1" type="start" name="X||1^S020"/>'
    '医师签名：李医生 日期：2026年03月15日'
    '<span usage="1" type="end" name="X||1^S020"/></td></tr>'
    '</tbody></table>'
)


# ---------------------------------------------------------------- 健康检查

class TestHealth:
    def test_health_ok(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"


# ---------------------------------------------------------------- 参数校验

class TestParamValidation:
    def test_no_params_returns_400(self, client):
        assert client.get("/api/v1/emr").status_code == 400

    def test_adm_no_only_returns_400(self, client):
        _override()
        assert client.get("/api/v1/emr?adm_no=REG001").status_code == 400

    def test_date_only_returns_400(self, client):
        _override()
        assert client.get("/api/v1/emr?date=2026-03-15").status_code == 400

    def test_bad_date_format_400(self, client):
        _override()
        resp = client.get("/api/v1/emr?adm_no=REG001&date=去年三月")
        assert resp.status_code == 400
        assert "日期" in resp.json()["detail"]


# ---------------------------------------------------------------- 正常流程

class TestEmrSuccess:
    def test_full_flow(self, client):
        emr = MagicMock()
        emr.get_first_emr_html.return_value = ("DOC1", SAMPLE_HTML)
        cus_info = _default_cus_info(adm_id="12345")
        _override(emr=emr, cus_info=cus_info)

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2026-03-15")

        assert resp.status_code == 200
        data = resp.json()
        assert data["请求"] == {
            "adm_no": "REG001", "日期": "2026-03-15", "adm_id": "12345",
        }
        assert data["姓名"] == "张三"
        assert data["性别"] == "男"
        assert data["年龄"] == "30岁"
        assert data["就诊时间"] == "2026-03-15"
        assert data["科室"] == "全科门诊"
        assert data["主诉"] == "发热3天"
        assert data["医师签名"] == "李医生"
        assert data["诊断"] == ["上呼吸道感染", "急性支气管炎"]
        assert data["耗时_ms"] >= 0
        assert data["错误"] is None

        # 第一跳被调用，且日期已归一
        cus_info.find_admissions.assert_called_once_with("REG001", "2026-03-15")
        # 第二跳用锁定的 id
        emr.get_first_emr_html.assert_called_once_with(adm_id="12345")

    def test_slash_date_normalized(self, client):
        emr = MagicMock()
        emr.get_first_emr_html.return_value = ("DOC1", SAMPLE_HTML)
        cus_info = _default_cus_info()
        _override(emr=emr, cus_info=cus_info)

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2026/03/15")
        assert resp.status_code == 200
        assert resp.json()["请求"]["日期"] == "2026-03-15"


# ---------------------------------------------------------------- 登记号解析异常

class TestCusInfoErrorMapping:
    def test_no_adm_404(self, client):
        cus_info = MagicMock()
        cus_info.find_admissions.side_effect = CusInfoNoAdm(
            "登记号 REG001 在 2026-03-15 无就诊记录", reg_no="REG001"
        )
        _override(cus_info=cus_info)

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2026-03-15")
        assert resp.status_code == 404
        assert "无就诊记录" in resp.json()["detail"]

    def test_ambiguous_when_multiple_have_chart_409(self, client):
        cus_info = MagicMock()
        cus_info.find_admissions.return_value = [
            {"id": "974783", "adm_date": "2022-05-08", "adm_type": "O"},
            {"id": "974782", "adm_date": "2022-05-08", "adm_type": "O"},
        ]
        emr = MagicMock()
        emr.query_blws.return_value = [{"id": "DOC-1"}]
        _override(emr=emr, cus_info=cus_info)

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2022-05-08")
        assert resp.status_code == 409
        assert [c["adm_id"] for c in resp.json()["candidates"]] == ["974783", "974782"]

    def test_same_day_only_one_has_chart_success(self, client):
        """同日重复登记，只有一条真有病历 → 自动锁定那一条。"""
        cus_info = MagicMock()
        cus_info.find_admissions.return_value = [
            {"id": "974783", "adm_date": "2022-05-08", "adm_type": "O"},
            {"id": "974782", "adm_date": "2022-05-08", "adm_type": "O"},
        ]
        emr = MagicMock()
        emr.query_blws.side_effect = [
            EmrCenterNoChart("无病历", adm_id="974783"),
            [{"id": "DOC-1"}],
        ]
        emr.get_first_emr_html.return_value = ("DOC-1", SAMPLE_HTML)
        _override(emr=emr, cus_info=cus_info)

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2022-05-08")
        assert resp.status_code == 200
        assert resp.json()["请求"]["adm_id"] == "974782"
        emr.get_first_emr_html.assert_called_once_with(adm_id="974782")

    def test_same_day_none_has_chart_404(self, client):
        cus_info = MagicMock()
        cus_info.find_admissions.return_value = [
            {"id": "974783", "adm_date": "2022-05-08", "adm_type": "O"},
            {"id": "974782", "adm_date": "2022-05-08", "adm_type": "O"},
        ]
        emr = MagicMock()
        emr.query_blws.side_effect = EmrCenterNoChart("无病历")
        _override(emr=emr, cus_info=cus_info)

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2022-05-08")
        assert resp.status_code == 404
        assert "均无病历文档" in resp.json()["detail"]

    def test_cus_info_timeout_504(self, client):
        cus_info = MagicMock()
        cus_info.find_admissions.side_effect = CusInfoTimeout("超时", reg_no="REG001")
        _override(cus_info=cus_info)

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2026-03-15")
        assert resp.status_code == 504

    def test_cus_info_http_error_502(self, client):
        cus_info = MagicMock()
        cus_info.find_admissions.side_effect = CusInfoHttpError(
            "code=500", status_code=500, reg_no="REG001"
        )
        _override(cus_info=cus_info)

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2026-03-15")
        assert resp.status_code == 502


# ---------------------------------------------------------------- 病历服务异常

class TestEmrErrorMapping:
    def test_no_chart_404(self, client):
        emr = MagicMock()
        emr.get_first_emr_html.side_effect = EmrCenterNoChart("无病历", adm_id="999")
        _override(emr=emr, cus_info=_default_cus_info(adm_id="999"))

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2026-03-15")
        assert resp.status_code == 404
        assert "999" in resp.json()["adm_id"]

    def test_timeout_504(self, client):
        emr = MagicMock()
        emr.get_first_emr_html.side_effect = EmrCenterTimeout("超时", adm_id="12345")
        _override(emr=emr, cus_info=_default_cus_info())

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2026-03-15")
        assert resp.status_code == 504

    def test_http_error_502(self, client):
        emr = MagicMock()
        emr.get_first_emr_html.side_effect = EmrCenterHttpError(
            "bad gateway", status_code=500, adm_id="12345", doc_id="DOC1"
        )
        _override(emr=emr, cus_info=_default_cus_info())

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2026-03-15")
        assert resp.status_code == 502

    def test_content_error_502(self, client):
        emr = MagicMock()
        emr.get_first_emr_html.side_effect = EmrCenterContentError(
            "htmlStr 为空", adm_id="12345", doc_id="DOC1"
        )
        _override(emr=emr, cus_info=_default_cus_info())

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2026-03-15")
        assert resp.status_code == 502

    def test_parse_error_422(self, client):
        emr = MagicMock()
        emr.get_first_emr_html.return_value = ("DOC1", "")
        _override(emr=emr, cus_info=_default_cus_info())

        resp = client.get("/api/v1/emr?adm_no=REG001&date=2026-03-15")
        assert resp.status_code == 422
