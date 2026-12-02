# -*- coding: utf-8 -*-
"""poll_and_fill 的回填逻辑测试（不碰真实表格、不碰真实 API）。

覆盖三件事：
1. 就诊 id 从 body["请求"]["adm_id"] 取（顶层没有该字段）；
2. 就诊ID 列存在才写，不存在不写（否则整批 update 会失败）；
3. 行内日期非法（如 2026/1003）就地拦下，不打 API、不猜日期；
4. 日志里不出现诊断原文。
"""

from __future__ import annotations

import logging

import pytest

from Scripts.tools import poll_and_fill as pf


class FakeClient:
    """替身：只实现 run_once 用到的三个方法。"""

    def __init__(self, records, titles):
        self._records = records
        self._titles = titles
        self.updates = None

    def get_records(self, docid, sheet_id):
        return self._records

    def list_fields(self, docid, sheet_id):
        return [{"field_title": t} for t in self._titles]

    def update_records(self, docid, sheet_id, updates):
        self.updates = updates


def _row(rid, **cells):
    return {"record_id": rid, "values": {k: [{"type": "text", "text": v}] for k, v in cells.items()}}


# ---------------------------------------------------------------- 取值路径

def test_extract_adm_id_from_request_context():
    assert pf.extract_adm_id({"请求": {"adm_no": "0000000001", "adm_id": "1000001"}}) == "1000001"


def test_extract_adm_id_missing_or_malformed():
    assert pf.extract_adm_id({}) == ""
    assert pf.extract_adm_id({"请求": None}) == ""
    assert pf.extract_adm_id({"请求": {"adm_id": None}}) == ""


# ---------------------------------------------------------------- 日期校验

@pytest.mark.parametrize("raw, expected", [
    ("2026-10-03", "2026-10-03"),
    ("2026-10-4", "2026-10-04"),
    ("2026/10/04", "2026-10-04"),
    ("2026年10月03日", "2026-10-03"),
    ("2026.10.03", "2026-10-03"),
    ("20261003", "2026-10-03"),
])
def test_normalize_row_date_accepts_known_formats(raw, expected):
    assert pf.normalize_row_date(raw) == expected


@pytest.mark.parametrize("raw", ["2026/1003", "2026.1003", "10月3日", "abc"])
def test_normalize_row_date_rejects_bad_formats(raw):
    """坏格式必须抛 ValueError——上游 API 也只认这几种，猜日期等于制造错数据。"""
    with pytest.raises(ValueError):
        pf.normalize_row_date(raw)


# ---------------------------------------------------------------- 列名解析

def test_resolve_columns_business_table():
    titles = {"登记号", "初步诊断", "上级-接诊日期", "客户姓名", "年龄"}
    cols = pf.resolve_columns(titles)
    assert cols == {"date": "上级-接诊日期", "name": "客户姓名", "age": "年龄"}
    assert "adm_id" not in cols


def test_resolve_columns_legacy_table():
    titles = {"登记号", "接诊日期", "初步诊断", "姓名", "就诊ID"}
    cols = pf.resolve_columns(titles)
    assert cols == {"date": "接诊日期", "name": "姓名", "adm_id": "就诊ID"}


def test_run_once_uses_legacy_column_names(monkeypatch):
    """旧表列名是 接诊日期/姓名：绝不能往 update 里塞「上级-接诊日期」。"""
    records = [_row("rid1", 登记号="0000000002", 接诊日期="2026-10-4")]
    client = FakeClient(records, titles=["登记号", "接诊日期", "初步诊断", "姓名", "就诊ID"])
    _patch_api(monkeypatch, {"请求": {"adm_id": "4007097"}, "姓名": "张三", "诊断": ["A"]})

    pf.run_once(client, None, "http://x", "doc", "sheet", "unique")

    filled = client.updates[0]["values"]
    assert set(filled) == {"初步诊断", "接诊日期", "就诊ID", "姓名"}
    assert filled["接诊日期"] == "2026-10-04"      # 2026-10-4 归一后回写
    assert filled["就诊ID"] == "4007097"


# ---------------------------------------------------------------- run_once

def _patch_api(monkeypatch, body):
    calls = []

    def fake_fetch(base, adm_no, adm_date, timeout=60):
        calls.append((adm_no, adm_date))
        return body

    monkeypatch.setattr(pf, "fetch_emr", fake_fetch)
    return calls


def test_run_once_fills_adm_id_when_column_exists(monkeypatch):
    records = [_row("rid1", 登记号="0000000001")]
    client = FakeClient(records, titles=[pf.COL_REG_NO, pf.COL_DIAG, pf.COL_DATE, pf.COL_ADM_ID])
    calls = _patch_api(monkeypatch, {
        "请求": {"adm_no": "0000000001", "日期": "2026-07-25", "adm_id": "1000001"},
        "姓名": "张三", "年龄": "40", "诊断": ["A", "B"],
    })
    monkeypatch.setattr(pf, "resolve_date",
                        lambda reg_no, row_date, cus, strategy: ("2026-07-25", []))

    pending, ok = pf.run_once(client, None, "http://x", "doc", "sheet", "unique")

    assert (pending, ok) == (1, 1)
    assert calls == [("0000000001", "2026-07-25")]
    filled = client.updates[0]["values"]
    assert filled[pf.COL_ADM_ID] == "1000001"
    assert filled[pf.COL_DATE] == "2026-07-25"
    assert filled[pf.COL_DIAG] == "A / B"


def test_run_once_does_not_write_adm_id_when_column_absent(monkeypatch):
    """业务表没有「就诊ID」列：不能带这个 key，否则整批 update 会被接口拒绝。"""
    records = [_row("rid1", 登记号="0000000001")]
    client = FakeClient(records, titles=[pf.COL_REG_NO, pf.COL_DIAG, pf.COL_DATE])
    _patch_api(monkeypatch, {"请求": {"adm_id": "1000001"}, "诊断": ["A"]})
    monkeypatch.setattr(pf, "resolve_date",
                        lambda reg_no, row_date, cus, strategy: ("2026-07-25", []))

    pf.run_once(client, None, "http://x", "doc", "sheet", "unique")

    assert pf.COL_ADM_ID not in client.updates[0]["values"]


def test_run_once_rejects_bad_row_date_without_calling_api(monkeypatch, caplog):
    records = [_row("rid1", **{pf.COL_REG_NO: "0000000003", pf.COL_DATE: "2026/1003"})]
    client = FakeClient(records, titles=[pf.COL_REG_NO, pf.COL_DIAG, pf.COL_DATE])
    calls = _patch_api(monkeypatch, {"请求": {"adm_id": "1"}, "诊断": ["A"]})

    caplog.set_level(logging.INFO)
    pending, ok = pf.run_once(client, None, "http://x", "doc", "sheet", "unique")

    assert (pending, ok) == (1, 0)
    assert calls == []                      # 没打到 API，不会产生 400
    assert client.updates is None           # 也没写表
    assert "2026/1003" in caplog.text and "不是合法日期" in caplog.text


def test_run_once_log_has_no_diagnosis_text(monkeypatch, caplog):
    """日志可能被转发，诊断原文不许进日志，只记条数。"""
    records = [_row("rid1", 登记号="0000000001")]
    client = FakeClient(records, titles=[pf.COL_REG_NO, pf.COL_DIAG, pf.COL_DATE])
    _patch_api(monkeypatch, {"请求": {"adm_id": "1000001"},
                             "诊断": ["极密诊断原文甲", "极密诊断原文乙"]})
    monkeypatch.setattr(pf, "resolve_date",
                        lambda reg_no, row_date, cus, strategy: ("2026-07-25", []))

    caplog.set_level(logging.INFO)
    pf.run_once(client, None, "http://x", "doc", "sheet", "unique")

    assert "极密诊断原文甲" not in caplog.text
    assert "诊断条数=2" in caplog.text


# ---------------------------------------------------------------- 409 待人工确认

class _Resp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def test_fetch_emr_409_raises_with_candidates(monkeypatch):
    """409 必须抛 NeedsManualConfirmation 并带 candidates，不能当 None 静默跳过。"""
    body = {"detail": "同日 2 条均有病历", "candidates": [
        {"adm_id": "3947111", "adm_date": "2026-10-04", "adm_type": "O"},
        {"adm_id": "3947112", "adm_date": "2026-10-04", "adm_type": "O"},
    ]}
    monkeypatch.setattr(pf.requests, "get", lambda *a, **k: _Resp(409, body))

    with pytest.raises(pf.NeedsManualConfirmation) as ei:
        pf.fetch_emr("http://x", "0000000001", "2026-10-04")

    assert ei.value.status == 409
    assert [c["adm_id"] for c in ei.value.candidates] == ["3947111", "3947112"]


def test_fetch_emr_other_non_200_raises_api_error(monkeypatch):
    monkeypatch.setattr(pf.requests, "get",
                        lambda *a, **k: _Resp(404, {"detail": "无病历"}))

    with pytest.raises(pf.EmrApiError) as ei:
        pf.fetch_emr("http://x", "0000000001", "2026-10-04")

    assert not isinstance(ei.value, pf.NeedsManualConfirmation)
    assert ei.value.status == 404


def test_run_once_409_keeps_row_blank_and_logs_candidates(monkeypatch, caplog):
    """409 时绝不写诊断列（不污染医疗字段），但要留可追查的告警与候选。"""
    records = [_row("rid1", 登记号="0000000001")]
    client = FakeClient(records, titles=[pf.COL_REG_NO, pf.COL_DIAG, pf.COL_DATE])
    monkeypatch.setattr(pf, "resolve_date",
                        lambda reg_no, row_date, cus, strategy: ("2026-10-04", []))

    def fake_fetch(base, adm_no, adm_date, timeout=60):
        raise pf.NeedsManualConfirmation(409, "同日 2 条均有病历", [
            {"adm_id": "3947111", "adm_date": "2026-10-04"},
            {"adm_id": "3947112", "adm_date": "2026-10-04"},
        ])

    monkeypatch.setattr(pf, "fetch_emr", fake_fetch)

    caplog.set_level(logging.INFO)
    pending, ok = pf.run_once(client, None, "http://x", "doc", "sheet", "latest")

    assert (pending, ok) == (1, 0)
    assert client.updates is None
    assert "[待人工确认]" in caplog.text
    assert "3947111(2026-10-04)" in caplog.text
    assert "另有 1 行待人工确认" in caplog.text
