from fastapi import APIRouter, Depends, Request

from app.integrations.weknora import WeKnoraAdapter
from app.schemas import WeKnoraStatus

from .deps import Principal, get_principal

router = APIRouter(prefix="/integrations", tags=["integrations"])


@router.get("/weknora/status", response_model=WeKnoraStatus)
def weknora_status(request: Request, principal: Principal = Depends(get_principal)) -> dict:
    settings = request.app.state.settings
    adapter = WeKnoraAdapter(settings)
    return {
        "configured": adapter.configured,
        "mock_mode": adapter.should_mock,
        "base_url": settings.weknora_base_url,
        "default_kb_id": settings.weknora_default_kb_id,
        "mode_label": "演示模式" if adapter.should_mock else "已连接",
    }
