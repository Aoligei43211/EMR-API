# -*- coding: utf-8 -*-
"""依赖注入 —— 配置加载、客户端单例。

FastAPI 通过 Depends 注入配置好的 EmrCenterClient / CusInfoClient，
避免每个路由都手动从 settings.json 创建。
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from fastapi import Depends

from Scripts.clients.cus_info import CusInfoClient
from Scripts.clients.emr_center import EmrCenterClient

logger = logging.getLogger("emr_api")

# ---------------------------------------------------------------- 路径定位

def _find_settings() -> Path:
    """向上查找 config/settings.json，从当前工作目录或 Scripts 起。"""
    candidates = [
        Path.cwd() / "config" / "settings.json",
        Path.cwd().parent / "config" / "settings.json",
    ]
    # 也尝试从 Scripts 位置推导
    scripts_dir = Path(__file__).resolve().parents[1]
    candidates.append(scripts_dir.parent / "config" / "settings.json")

    for c in candidates:
        if c.exists():
            logger.info("找到配置文件: %s", c)
            return c

    # 最后兜底：cwd/config/settings.example.json
    logger.warning("settings.json 不存在，尝试加载 example 模板")
    example = Path.cwd() / "config" / "settings.example.json"
    if example.exists():
        return example
    raise FileNotFoundError(
        f"找不到 config/settings.json，请从 settings.example.json 复制创建。"
    )


# ---------------------------------------------------------------- 单例客户端

_client: EmrCenterClient | None = None
_cus_info_client: CusInfoClient | None = None


def get_client() -> EmrCenterClient:
    """返回已初始化的 EmrCenterClient 单例。首次调用时加载配置。"""
    global _client
    if _client is None:
        settings_path = _find_settings()
        _client = EmrCenterClient.from_settings(settings_path)
    return _client


def get_cus_info_client() -> CusInfoClient:
    """返回已初始化的 CusInfoClient 单例。首次调用时加载配置。"""
    global _cus_info_client
    if _cus_info_client is None:
        settings_path = _find_settings()
        _cus_info_client = CusInfoClient.from_settings(settings_path)
    return _cus_info_client


def reset_client() -> None:
    """关闭并重置全部单例（测试用）。"""
    global _client, _cus_info_client
    if _client is not None:
        _client.close()
        _client = None
    if _cus_info_client is not None:
        _cus_info_client.close()
        _cus_info_client = None


ClientDep = Annotated[EmrCenterClient, Depends(get_client)]
CusInfoDep = Annotated[CusInfoClient, Depends(get_cus_info_client)]
