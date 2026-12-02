"""电子病历客户端模块。

封装三类内网接口：
    emr_center  客户中心两个接口：queryBlws（就诊id→文档列表）、
                getBlwsContent（文档id→HTML）
    cus_info    登记号 + 日期 → 就诊 id（PAADM_RowID）

连接池复用，结构化异常。
"""

from .emr_center import (
    EmrCenterClient,
    EmrCenterError,
    EmrCenterTimeout,
    EmrCenterNoChart,
    EmrCenterHttpError,
    EmrCenterContentError,
)
from .cus_info import (
    CusInfoClient,
    CusInfoError,
    CusInfoTimeout,
    CusInfoNoAdm,
    CusInfoAmbiguous,
    CusInfoHttpError,
    normalize_date,
)

__all__ = [
    "EmrCenterClient",
    "EmrCenterError",
    "EmrCenterTimeout",
    "EmrCenterNoChart",
    "EmrCenterHttpError",
    "EmrCenterContentError",
    "CusInfoClient",
    "CusInfoError",
    "CusInfoTimeout",
    "CusInfoNoAdm",
    "CusInfoAmbiguous",
    "CusInfoHttpError",
    "normalize_date",
]
