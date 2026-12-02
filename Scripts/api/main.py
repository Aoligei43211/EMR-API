# -*- coding: utf-8 -*-
"""电子病历聚合 API —— FastAPI 入口。

路由：
    GET  /health         — 健康检查
    GET  /api/v1/emr     — 按登记号 + 就诊日期取结构化病历（内部先换算就诊 id）

启动（开发，仅本机）：
    uvicorn Scripts.api.main:app --host 127.0.0.1 --port 8000 --reload

注意：本服务无鉴权，禁止用 --host 0.0.0.0 对网段开放；
生产由 deploy/linux/emr-api.service 固定绑定 127.0.0.1。

依赖：
    Scripts.clients.emr_center.EmrCenterClient  — 上游接口
    Scripts.lib.emr_parser.parse_html           — 解析核心（零依赖）
"""

from __future__ import annotations

import logging
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------- 路径补丁：确保 Scripts 包可 import
# 无论从哪个工作目录启动，都能正确 import Scripts.lib / Scripts.clients
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# ---------------------------------------------------------------- FastAPI

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError

from Scripts.api.deps import (
    ClientDep, CusInfoDep, get_client, get_cus_info_client, reset_client,
)
from Scripts.api.schemas import EmrResponse, HealthResponse, ErrorResponse
from Scripts.clients.emr_center import (
    EmrCenterError,
    EmrCenterTimeout,
    EmrCenterNoChart,
    EmrCenterHttpError,
    EmrCenterContentError,
)
from Scripts.clients.cus_info import (
    CusInfoError,
    CusInfoTimeout,
    CusInfoNoAdm,
    CusInfoAmbiguous,
    CusInfoHttpError,
    normalize_date,
)
from Scripts.lib.emr_parser import parse_html, EmrParseError

# ---------------------------------------------------------------- 日志

def _configure_api_logging() -> None:
    """API 专属日志：logs/api/ 运行日志 + logs/error/ 报错日志（只收 ERROR 及以上）。"""
    api_logger = logging.getLogger("emr_api")
    api_logger.setLevel(logging.DEBUG)
    api_logger.propagate = False
    # 避免重复 handler（reload 时 FastAPI 可能重复调用）
    for h in list(api_logger.handlers):
        api_logger.removeHandler(h)
        h.close()

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s [%(filename)s:%(lineno)d] %(message)s"
    )

    # 运行日志
    run_dir = _PROJECT_ROOT / "logs" / "api"
    run_dir.mkdir(parents=True, exist_ok=True)
    run_handler = RotatingFileHandler(
        run_dir / "api.log", maxBytes=5 * 1024 * 1024, backupCount=3,
        encoding="utf-8",
    )
    run_handler.setLevel(logging.DEBUG)
    run_handler.setFormatter(fmt)
    api_logger.addHandler(run_handler)

    # 报错日志（独立，只收 ERROR+）
    err_dir = _PROJECT_ROOT / "logs" / "error"
    err_dir.mkdir(parents=True, exist_ok=True)
    err_handler = RotatingFileHandler(
        err_dir / "api_error.log", maxBytes=5 * 1024 * 1024, backupCount=3,
        encoding="utf-8",
    )
    err_handler.setLevel(logging.ERROR)
    err_handler.setFormatter(fmt)
    api_logger.addHandler(err_handler)

    # 控制台
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(fmt)
    api_logger.addHandler(console)


_configure_api_logging()
logger = logging.getLogger("emr_api")

# ---------------------------------------------------------------- FastAPI app

app = FastAPI(
    title="电子病历聚合 API",
    description=(
        "东华 HIS 电子病历结构化解析 HTTP 服务。\n\n"
        "- 上游：客户中心两个内网接口（queryBlws / getBlwsContent）\n"
        "- 核心：Scripts/lib/emr_parser.py（零第三方依赖）\n"
        "- 内网无鉴权，裸跑"
    ),
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

_START_TIME = time.time()


# ---------------------------------------------------------------- 生命周期

@app.on_event("startup")
def on_startup() -> None:
    """启动时预创建 client，验证配置可达。"""
    try:
        client = get_client()
        cus_info = get_cus_info_client()
        logger.info("API 启动成功，client 初始化完成: center=%s cus_info=%s",
                    client.base_url, cus_info.url)
    except Exception as exc:
        logger.error("API 启动失败: %s", exc, exc_info=True)
        raise


@app.on_event("shutdown")
def on_shutdown() -> None:
    reset_client()
    logger.info("API 关闭，client 已释放")


# ---------------------------------------------------------------- 全局异常处理器

@app.exception_handler(EmrCenterTimeout)
async def timeout_handler(request: Request, exc: EmrCenterTimeout):
    logger.error("上游超时: %s adm_id=%s", exc, exc.adm_id, exc_info=True)
    return JSONResponse(
        status_code=504,
        content=ErrorResponse(
            detail=f"上游接口超时（重试耗尽）：{exc}",
            adm_id=exc.adm_id, doc_id=exc.doc_id,
        ).model_dump(),
    )


@app.exception_handler(EmrCenterNoChart)
async def no_chart_handler(request: Request, exc: EmrCenterNoChart):
    logger.warning("无病历文档: adm_id=%s", exc.adm_id)
    return JSONResponse(
        status_code=404,
        content=ErrorResponse(
            detail=str(exc),
            adm_id=exc.adm_id, doc_id=exc.doc_id,
        ).model_dump(),
    )


@app.exception_handler(EmrCenterHttpError)
async def http_error_handler(request: Request, exc: EmrCenterHttpError):
    logger.error("上游 HTTP 异常: %s status=%s adm_id=%s doc_id=%s",
                  exc, exc.status_code, exc.adm_id, exc.doc_id, exc_info=True)
    return JSONResponse(
        status_code=502,
        content=ErrorResponse(
            detail=str(exc),
            adm_id=exc.adm_id, doc_id=exc.doc_id,
        ).model_dump(),
    )


@app.exception_handler(EmrCenterContentError)
async def content_error_handler(request: Request, exc: EmrCenterContentError):
    logger.error("上游内容缺失: %s adm_id=%s doc_id=%s",
                  exc, exc.adm_id, exc.doc_id, exc_info=True)
    return JSONResponse(
        status_code=502,
        content=ErrorResponse(
            detail=str(exc),
            adm_id=exc.adm_id, doc_id=exc.doc_id,
        ).model_dump(),
    )


@app.exception_handler(EmrParseError)
async def parse_error_handler(request: Request, exc: EmrParseError):
    logger.error("解析失败: %s", exc, exc_info=True)
    return JSONResponse(
        status_code=422,
        content=ErrorResponse(
            detail=str(exc),
        ).model_dump(),
    )


@app.exception_handler(CusInfoNoAdm)
async def no_adm_handler(request: Request, exc: CusInfoNoAdm):
    logger.warning("登记号未锁定就诊 id: %s", exc)
    return JSONResponse(
        status_code=404,
        content=ErrorResponse(detail=str(exc)).model_dump(),
    )


@app.exception_handler(CusInfoAmbiguous)
async def ambiguous_adm_handler(request: Request, exc: CusInfoAmbiguous):
    logger.warning("同日多条就诊记录: %s", exc)
    return JSONResponse(
        status_code=409,
        content=ErrorResponse(
            detail=str(exc), candidates=exc.candidates,
        ).model_dump(),
    )


@app.exception_handler(CusInfoTimeout)
async def cus_info_timeout_handler(request: Request, exc: CusInfoTimeout):
    logger.error("登记号服务超时: %s", exc, exc_info=True)
    return JSONResponse(
        status_code=504,
        content=ErrorResponse(detail=f"登记号服务超时（重试耗尽）：{exc}").model_dump(),
    )


@app.exception_handler(CusInfoHttpError)
async def cus_info_http_handler(request: Request, exc: CusInfoHttpError):
    logger.error("登记号服务异常: %s status=%s", exc, exc.status_code, exc_info=True)
    return JSONResponse(
        status_code=502,
        content=ErrorResponse(detail=str(exc)).model_dump(),
    )


@app.exception_handler(Exception)
async def unhandled_handler(request: Request, exc: Exception):
    logger.error("未处理异常: %s: %s", type(exc).__name__, exc, exc_info=True)
    return JSONResponse(
        status_code=500,
        content=ErrorResponse(
            detail=f"内部错误: {type(exc).__name__}: {exc}",
        ).model_dump(),
    )


# ---------------------------------------------------------------- 路由

@app.get("/health", response_model=HealthResponse, summary="健康检查")
async def health_check():
    uptime_ms = int((time.time() - _START_TIME) * 1000)
    return HealthResponse(status="ok", uptime_ms=uptime_ms)


def _lock_admission(cus_info, client, adm_no: str, adm_date: str) -> dict:
    """登记号 + 日期 → 唯一可用就诊记录。

    同一日期在登记号服务里可能返回多条（实测存在同日重复登记，
    其中部分在 PA_ADM 无对应就诊、也没有病历）。因此：
        1 条        → 直接用它
        多条        → 逐条探测客户中心是否有病历文档
                      只有 1 条有病历 → 用它
                      多条有病历     → 409 无法唯一锁定
                      全都无病历     → 404
    """
    admissions = cus_info.find_admissions(adm_no, adm_date)
    if len(admissions) == 1:
        return admissions[0]

    logger.info("同日多条就诊记录(%d)，逐条探测病历: %s",
                len(admissions), [a.get("id") for a in admissions])
    with_chart: list[dict] = []
    for row in admissions:
        adm_id = str(row.get("id"))
        try:
            client.query_blws(adm_id)
        except EmrCenterNoChart:
            logger.info("候选无病历，跳过: adm_id=%s", adm_id)
            continue
        with_chart.append(row)

    if len(with_chart) == 1:
        logger.info("同日多条中仅一条有病历，锁定: adm_id=%s", with_chart[0].get("id"))
        return with_chart[0]

    if not with_chart:
        raise EmrCenterNoChart(
            f"登记号 {adm_no} 在 {adm_date} 有 {len(admissions)} 条就诊记录，"
            f"均无病历文档",
        )

    candidates = [
        {"adm_id": r.get("id"), "adm_date": r.get("adm_date"),
         "adm_type": r.get("adm_type")}
        for r in with_chart
    ]
    raise CusInfoAmbiguous(
        f"登记号 {adm_no} 在 {adm_date} 有 {len(with_chart)} 条就诊记录均有病历，"
        f"无法唯一锁定：{[c['adm_id'] for c in candidates]}",
        candidates=candidates, reg_no=adm_no,
    )


@app.get(
    "/api/v1/emr",
    response_model=EmrResponse,
    summary="按登记号 + 日期获取结构化病历",
    description=(
        "入参为登记号 + 就诊日期：先调登记号服务锁定唯一 PAADM_RowID（就诊 id），"
        "再用该 id 从客户中心拉取病历 HTML，经 emr_parser 解析后返回结构化 JSON。"
    ),
)
async def get_emr(
    client: ClientDep,
    cus_info: CusInfoDep,
    adm_no: Optional[str] = Query(
        default=None,
        description="登记号（regNo），如 0000000001",
    ),
    date: Optional[str] = Query(
        default=None,
        description="就诊日期，如 2026-04-19；也接受 2026/04/19、2026年04月19日",
    ),
):
    # 参数校验
    if not adm_no or not date:
        raise HTTPException(
            status_code=400,
            detail="必须同时提供 adm_no（登记号）和 date（就诊日期）。",
        )

    start = time.perf_counter()

    # 第一跳：登记号 + 日期 → 就诊 id
    try:
        adm_date = normalize_date(date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"日期格式错误：{exc}") from exc

    admission = _lock_admission(cus_info, client, adm_no, adm_date)
    adm_id = str(admission["id"])
    logger.info("锁定就诊 id: adm_no=%s date=%s adm_id=%s type=%s",
                adm_no, adm_date, adm_id, admission.get("adm_type"))

    # 第二跳：就诊 id → 病历 HTML → 结构化字段
    doc_id, html = client.get_first_emr_html(adm_id=adm_id)
    logger.info("拉取成功: adm_id=%s doc_id=%s html_len=%d", adm_id, doc_id, len(html))

    record = parse_html(html, source_file=f"doc_{doc_id}")
    elapsed_ms = int((time.perf_counter() - start) * 1000)

    response = EmrResponse(
        请求={"adm_no": adm_no, "日期": adm_date, "adm_id": adm_id},
        源文件=record.pop("源文件", None),
        **record,
        耗时_ms=elapsed_ms,
        错误=None,
    )
    logger.info("解析完成: adm_no=%s adm_id=%s 耗时=%dms 诊断条数=%d 告警数=%d",
                adm_no, adm_id, elapsed_ms, len(response.诊断), len(response.解析告警))
    return response
