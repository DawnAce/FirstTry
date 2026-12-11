"""旧单期发货 API 已封存，仅保留迁移提示。"""

from fastapi import APIRouter, HTTPException, status

router = APIRouter(prefix="/api/issues/{issue_id}/shipping", include_in_schema=False)
_RETIRED_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]


@router.api_route("", methods=_RETIRED_METHODS)
@router.api_route("/{legacy_path:path}", methods=_RETIRED_METHODS)
async def legacy_shipping_gone() -> None:
    """拒绝旧发货接口的访问，包括会自动生成旧发货记录的 GET。"""
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="旧版发货接口已下线，请使用新版快递管理（/api/shipping-details）或订单管理（/api/orders）。",
    )
