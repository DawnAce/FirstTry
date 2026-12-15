"""旧收件人 API 已封存，仅保留迁移提示。"""

from fastapi import APIRouter, HTTPException, status

router = APIRouter(prefix="/api/recipients", include_in_schema=False)
_RETIRED_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]


@router.api_route("", methods=_RETIRED_METHODS)
@router.api_route("/{legacy_path:path}", methods=_RETIRED_METHODS)
async def legacy_recipients_gone() -> None:
    """拒绝旧收件人及其订阅接口的访问，不读取或写入历史数据。"""
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="旧版收件人接口已下线，请使用新版快递管理（/api/shipping-details）或订单管理（/api/orders）。",
    )
