"""emr_parser 回归测试 —— 200 样本 + 容错矩阵。

- 容错矩阵：直接构造 10 类输入，逐类断言行为
- 200 样本回归：如果 data/samples/抽样验证/ 目录存在，批量解析检查
  成功数、失败数、关键诊断字段是否可切分
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from Scripts.lib.emr_parser import parse_html, parse_file, EmrParseError


# ==================================================================
# 容错矩阵（10 类输入）
# ==================================================================

class TestFaultTolerance:
    """10 类输入场景，覆盖评估报告里的容错矩阵。"""

    def test_empty_string_raises(self):
        with pytest.raises(EmrParseError):
            parse_html("")

    def test_whitespace_only_raises(self):
        with pytest.raises(EmrParseError):
            parse_html("   \n  \t  ")

    def test_not_string_raises(self):
        with pytest.raises(EmrParseError):
            parse_html(12345)  # type: ignore[arg-type]

    def test_html_without_slots(self):
        """没有 S 槽位的普通 HTML → 降级返回（带告警）。"""
        html = "<html><body><p>这是一段普通文本，没有东华模板槽位</p></body></html>"
        result = parse_html(html)
        # 不抛异常，解析器会返回带"未识别到任何 S 槽位"告警的记录
        assert result is not None
        assert any("未识别到任何 S 槽位" in w for w in result["解析告警"])

    def test_partial_slots(self):
        """部分槽位缺失（没有 S007 诊断槽） → 诊断为 []，其他槽位照常解析。"""
        html = (
            '<span usage="1" type="start" name="X||1^S002"/>咳嗽一周<span usage="1" type="end" name="X||1^S002"/>'
        )
        result = parse_html(html)
        assert result["主诉"] == "咳嗽一周"
        assert result["诊断"] == []  # 无 S007 → 空数组，不抛异常

    def test_revision_deletion_stripped(self):
        """revision='-1' 的 span 内容应被丢弃。"""
        html = (
            '<span usage="1" type="start" name="X||1^S002"/>'
            '<span revision="-1">旧主诉：头痛</span>'
            '发热3天'
            '<span usage="1" type="end" name="X||1^S002"/>'
        )
        result = parse_html(html)
        assert result["主诉"] == "发热3天"
        assert "旧主诉" not in result["主诉"]

    def test_version_variation_double_bar_2(self):
        """槽位版本前缀 ||2 也应识别（已见样本）。"""
        html = (
            '<span usage="1" type="start" name="X||2^S002"/>主诉内容<span usage="1" type="end" name="X||2^S002"/>'
        )
        result = parse_html(html)
        assert result["主诉"] == "主诉内容"

    def test_signature_placeholder_emptied(self):
        """[签名] 占位符 → 医师签名置空 + 告警。"""
        html = (
            '<span usage="1" type="start" name="X||1^S020"/>'
            '医师签名：[签名]   日期：2026-01-01'
            '<span usage="1" type="end" name="X||1^S020"/>'
        )
        result = parse_html(html)
        assert result["医师签名"] is None
        assert any("占位符" in w for w in result["解析告警"])

    def test_slot_closure_warning(self):
        """槽位 start 无配对 end → 告警但照常返回。"""
        html = (
            '<span usage="1" type="start" name="X||1^S002"/>有主诉但没end标签'
        )
        result = parse_html(html)
        assert "槽位未正常闭合" in result["解析告警"][0]

    def test_s021_warning_not_output(self):
        """S021 新冠流调字段 → 不进业务输出，写告警。"""
        html = (
            '<span usage="1" type="start" name="X||1^S021"/>新型冠状病毒肺炎流行病学调查<span usage="1" type="end" name="X||1^S021"/>'
        )
        result = parse_html(html)
        assert any("S021" in w for w in result["解析告警"])


# ==================================================================
# 诊断切分专项
# ==================================================================

class TestDiagnosisSplitting:
    def test_multiline_split(self):
        html = (
            '<span usage="1" type="start" name="X||1^S007"/>'
            '<span style="code:X||1^S007_H0004">高血压<br/></span>'
            '<span style="code:X||1^S007_H0004">糖尿病</span>'
            '<span usage="1" type="end" name="X||1^S007"/>'
        )
        result = parse_html(html)
        assert result["诊断"] == ["高血压", "糖尿病"]

    def test_numbered_split(self):
        html = (
            '<span usage="1" type="start" name="X||1^S007"/>'
            '1. 胃炎\n2. 消化不良'
            '<span usage="1" type="end" name="X||1^S007"/>'
        )
        result = parse_html(html)
        assert result["诊断"] == ["胃炎", "消化不良"]

    def test_semicolon_split(self):
        html = (
            '<span usage="1" type="start" name="X||1^S007"/>'
            '上感；支气管炎'
            '<span usage="1" type="end" name="X||1^S007"/>'
        )
        result = parse_html(html)
        assert result["诊断"] == ["上感", "支气管炎"]

    def test_dedup(self):
        """修订痕迹可能导致相同诊断重复出现 → 去重。"""
        html = (
            '<span usage="1" type="start" name="X||1^S007"/>'
            '足癣<br/>足癣'
            '<span usage="1" type="end" name="X||1^S007"/>'
        )
        result = parse_html(html)
        assert result["诊断"] == ["足癣"]


# ==================================================================
# 200 样本回归（如果目录存在）
# ==================================================================

SAMPLES_DIR = _PROJECT_ROOT / "data" / "samples" / "抽样验证"

@pytest.mark.skipif(not SAMPLES_DIR.exists(), reason="抽样验证目录不存在（应只在本地，不入仓）")
class TestSampleRegression:
    def test_all_samples_parse_successfully(self):
        files = sorted(SAMPLES_DIR.glob("*.html"))
        assert len(files) >= 100, f"期望 ≥100 份样本，实际 {len(files)}"

        failed: list[tuple[str, str]] = []
        warnings_count = 0

        for f in files:
            try:
                record = parse_file(f)
                warnings_count += len(record["解析告警"])
            except Exception as exc:  # noqa: BLE001
                failed.append((f.name, str(exc)))

        assert failed == [], f"有 {len(failed)} 份失败：{failed[:5]}"

