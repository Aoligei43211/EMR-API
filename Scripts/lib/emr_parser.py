# -*- coding: utf-8 -*-
"""电子病历 HTML 解析库。

用途：
    把 getBlwsContent 返回的 HTML 字符串解析为结构化病历字典。
输入：
    HTML 字符串，或 data/samples 下的 .html 文件。
输出：
    字段顺序与电子病历样图一致的 dict；空值输出 None，诊断输出列表。
设计约定：
    1. 以模板槽位 name="<实例id>||<版本号>^Sxxx" 的 usage=1 起止标记为锚点，
       版本号不固定（已见 ||1 与 ||2）；
    2. <span revision="-1"> 为修订删除片段，丢弃；revision="1" 保留；
    3. 诊断取整个 S007 文本，按换行、分号、序号切分；
    4. 只用标准库，不依赖第三方包；
    5. HTML 里的 code:Header_V001_xxx 与 code:<id>||1^Sxxx 写在 style 属性内。
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional

# 头部字段：编码 -> 输出字段名
HEADER_FIELDS = [
    ("L0040", "姓名"),
    ("L0041", "性别"),
    ("L0042", "年龄"),
    ("L0043", "登记号"),
    ("D0001", "就诊时间"),
    ("L0045", "科室"),
]

# 临床槽位：编码 -> 输出字段名（S021 不进入输出，仅原文备查）
SLOT_FIELDS = [
    ("S002", "主诉"),
    ("S003", "现病史"),
    ("S004", "既往史"),
    ("S017", "过敏史"),
    ("S010", "体格检查"),
    ("S011", "辅助检查"),
    ("S007", "诊断"),
    ("S015", "处理"),
    ("S020", "医师签名"),
]

FIELDS = (
    ["源文件"]
    + [name for _, name in HEADER_FIELDS]
    + [name for _, name in SLOT_FIELDS]
    + ["日期", "解析告警"]
)

# 顶层槽位前缀中的版本号不固定：既有 ||1^S002，也有 ||2^S002
_TOP_SLOT_RE = re.compile(r"\|\d+\^S(\d{3})$")
_STYLE_CODE_RE = re.compile(r"code:([^;]+)")
_LABEL_RE = re.compile(
    r"^(主 ?诉|现 ?病 ?史|既 ?往 ?史|诊 ?断|体格检查|辅助检查|处 ?理|过 ?敏 ?史|医师签名)\s*[:：]\s*"
)
_DATE_RE = re.compile(
    r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日(?:\s*(\d{1,2}:\d{2}))?"
)
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:\s*\d{1,2}:\d{2})?")
_SIGNATURE_RE = re.compile(
    r"医师签名\s*[:：]\s*(.*?)\s*(?:记录者签名\s*[:：]\s*(.*?)\s*)?"
    r"日期\s*[:：]\s*((?:\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}-\d{2}-\d{2})(?:\s*\d{1,2}:\d{2})?)",
    re.S,
)
_SIGNATURE_PLACEHOLDERS = {"[签名]", "【签名】", "签名"}


class EmrParseError(ValueError):
    """电子病历 HTML 解析失败，异常信息带源文件上下文。"""


class _EmrHTMLParser(HTMLParser):
    """按 S 编码锚点收集槽位文本，同时丢弃修订删除片段。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.slots: dict[str, list[str]] = {}
        self.headers: dict[str, list[str]] = {}
        self.warnings: list[str] = []
        self.deleted_spans = 0
        self._active_slot: Optional[str] = None
        self._active_header: Optional[str] = None
        self._deleted_depth = 0
        self._span_stack: list[dict] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag != "span":
            return
        a = dict(attrs)
        deleted = a.get("revision") == "-1"
        style = a.get("style") or ""
        m = _STYLE_CODE_RE.search(style)
        code = m.group(1).strip() if m else ""
        header_field = None
        if code.startswith("Header_V001_"):
            header_field = code[len("Header_V001_"):]
            self._active_header = header_field
            self.headers.setdefault(header_field, [])
        self._span_stack.append({"deleted": deleted, "header": header_field})
        if deleted:
            self._deleted_depth += 1
            self.deleted_spans += 1
        self._handle_marker(a)

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        if tag == "br":
            self._append_text("\n")
            return
        if tag == "span":
            self._handle_marker(dict(attrs))

    def handle_data(self, data: str) -> None:
        self._append_text(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "span" or not self._span_stack:
            return
        entry = self._span_stack.pop()
        if entry["deleted"]:
            self._deleted_depth -= 1
        if entry["header"] and self._active_header == entry["header"]:
            self._active_header = None

    def _handle_marker(self, attrs: dict) -> None:
        if attrs.get("usage") != "1":
            return
        m = _TOP_SLOT_RE.search(attrs.get("name") or "")
        if not m:
            return
        code = "S" + m.group(1)
        if attrs.get("type") == "start":
            self.slots.setdefault(code, [])
            self._active_slot = code
        elif attrs.get("type") == "end":
            self._active_slot = None

    def _append_text(self, text: str) -> None:
        if self._deleted_depth:
            return
        if self._active_slot is not None:
            self.slots[self._active_slot].append(text)
        if self._active_header is not None:
            self.headers[self._active_header].append(text)


def _normalize(text: str) -> str:
    """统一空白：全角空格转半角、折叠连续空白、去空行。"""
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _value(text: str) -> Optional[str]:
    """去标签文字清洗：折叠空白、去掉固定中文标签；空串归 None。"""
    value = _normalize(text)
    value = _LABEL_RE.sub("", value, count=1).strip()
    return value or None


def _diagnosis(text: str) -> list[str]:
    """诊断切分：换行 -> 分号 -> 去掉序号 -> 去重。"""
    value = _value(text)
    if not value:
        return []
    items: list[str] = []
    for line in value.split("\n"):
        for part in line.split("；"):
            part = re.sub(r"^\s*\d+\s*[.、)]\s*", "", part)
            part = part.strip().strip("；;").strip()
            if part:
                items.append(part)
    seen: set[str] = set()
    result = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _normalize_date(text: str) -> Optional[str]:
    """把 2021年04月19日 / 2021-04-19 统一为 YYYY-MM-DD[ HH:MM]。"""
    value = _normalize(text)
    if not value:
        return None
    m = _DATE_RE.search(value)
    if m:
        year, month, day, clock = m.groups()
        result = f"{year}-{int(month):02d}-{int(day):02d}"
        return f"{result} {clock}" if clock else result
    m = _ISO_DATE_RE.search(value)
    return m.group(0) if m else value


def _signature(text: str) -> tuple[Optional[str], Optional[str], Optional[str], list[str]]:
    """从 S020 取医师签名、记录者签名、日期。"""
    value = _normalize(text)
    warnings: list[str] = []
    m = _SIGNATURE_RE.search(value)
    if not m:
        return None, None, None, warnings
    name = (m.group(1) or "").strip() or None
    recorder = (m.group(2) or "").strip() or None
    date = _normalize_date(m.group(3))
    if name in _SIGNATURE_PLACEHOLDERS:
        warnings.append("医师签名为占位符，已置空")
        name = None
    return name, recorder, date, warnings


def parse_html(html_str: str, source_file: Optional[str] = None) -> dict:
    """解析单个 HTML，返回结构化病历字典；失败抛 EmrParseError。"""
    try:
        return _parse_html(html_str, source_file)
    except EmrParseError:
        raise
    except Exception as exc:
        raise EmrParseError(
            f"解析失败（{source_file or '未知来源'}）：{type(exc).__name__}: {exc}"
        ) from exc


def _parse_html(html_str: str, source_file: Optional[str]) -> dict:
    if not isinstance(html_str, str):
        raise EmrParseError(
            f"输入不是字符串（{source_file or '未知来源'}）：{type(html_str).__name__}"
        )
    if not html_str.strip():
        raise EmrParseError(f"HTML 内容为空（{source_file or '未知来源'}）")

    parser = _EmrHTMLParser()
    parser.feed(html_str)
    parser.close()

    warnings: list[str] = list(parser.warnings)
    if parser._span_stack:
        warnings.append(f"HTML 结构异常：{len(parser._span_stack)} 个 span 未闭合")
    if parser._active_slot:
        warnings.append(f"槽位未正常闭合：{parser._active_slot}")
    if not parser.slots:
        warnings.append("未识别到任何 S 槽位，检查 HTML 结构或接口返回内容")
    record: dict = {}
    if source_file:
        record["源文件"] = source_file

    for code, name in HEADER_FIELDS:
        raw = "".join(parser.headers.get(code, []))
        if not raw.strip():
            warnings.append(f"头部字段缺失：{name}")
        record[name] = _normalize_date(raw) if code == "D0001" else _value(raw)

    for code, name in SLOT_FIELDS:
        raw = "".join(parser.slots.get(code, []))
        if code == "S007":
            record[name] = _diagnosis(raw)
        elif code == "S020":
            continue  # 签名在下方统一处理
        else:
            record[name] = _value(raw)
        if code not in parser.slots:
            warnings.append(f"槽位缺失：{code} {name}")

    if "S003" in parser.slots and "流行病学调查" in (record.get("现病史") or ""):
        warnings.append("现病史包含新冠流调文本，疑似槽位串位")

    if "S021" in parser.slots:
        warnings.append("含 S021 新冠流调，未纳入输出")

    sign_name, recorder, sign_date, sign_warnings = _signature("".join(parser.slots.get("S020", [])))
    warnings.extend(sign_warnings)
    record["医师签名"] = sign_name
    record["日期"] = sign_date or record.get("就诊时间")

    if parser.deleted_spans:
        warnings.append(f"已丢弃 {parser.deleted_spans} 处修订删除片段")

    record["解析告警"] = warnings
    return record


def parse_file(path: Path | str) -> dict:
    """解析单个样本文件，源文件名写入 源文件 字段。"""
    path = Path(path)
    return parse_html(path.read_text(encoding="utf-8"), source_file=path.name)
