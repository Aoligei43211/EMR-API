# -*- coding: utf-8 -*-
"""Pydantic 请求/响应模型。

API 响应结构复用 emr_parser.parse_html() 的输出字段，
在外层包上请求元信息、耗时、错误等。
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------- 健康检查

class HealthResponse(BaseModel):
    status: str = "ok"
    uptime_ms: Optional[int] = None
    parser: str = "emr_parser v1.0"


# ---------------------------------------------------------------- 请求上下文

class RequestContext(BaseModel):
    adm_no: Optional[str] = Field(default=None, description="登记号（入参）")
    日期: Optional[str] = Field(default=None, description="就诊日期（入参，YYYY-MM-DD）")
    adm_id: Optional[str] = Field(default=None, description="就诊 id (PAADM_RowID)，由登记号+日期锁定")


# ---------------------------------------------------------------- 单条病历响应

class EmrResponse(BaseModel):
    # 请求元信息
    请求: RequestContext
    源文件: Optional[str] = None

    # 头部字段
    姓名: Optional[str] = None
    性别: Optional[str] = None
    年龄: Optional[str] = None
    登记号: Optional[str] = None
    就诊时间: Optional[str] = None
    科室: Optional[str] = None

    # 临床槽位
    主诉: Optional[str] = None
    现病史: Optional[str] = None
    既往史: Optional[str] = None
    过敏史: Optional[str] = None
    体格检查: Optional[str] = None
    辅助检查: Optional[str] = None
    诊断: list[str] = Field(default_factory=list)
    处理: Optional[str] = None
    医师签名: Optional[str] = None
    日期: Optional[str] = None

    # 解析告警（源数据问题如实上报）
    解析告警: list[str] = Field(default_factory=list)

    # API 层元信息
    耗时_ms: int = 0
    错误: Optional[str] = None


# ---------------------------------------------------------------- 错误响应

class ErrorResponse(BaseModel):
    detail: str
    adm_id: Optional[str] = None
    doc_id: Optional[str] = None
    candidates: Optional[list[dict]] = Field(
        default=None,
        description="同日多条就诊记录时的候选列表（仅 409 返回）",
    )
