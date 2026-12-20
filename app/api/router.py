from fastapi import APIRouter

from app.api.v1.version_router import router as v1_router
from app.config import get_settings

router = APIRouter(prefix=get_settings().api_prefix)
router.include_router(v1_router)
