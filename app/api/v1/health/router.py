from fastapi import APIRouter
from sqlalchemy import text

from app.api.v1.health.schema import HealthResponse
from app.config import get_settings
from app.database.engine_maker.async_engine import get_async_engine

router = APIRouter()


@router.get("/live", response_model=HealthResponse)
async def live() -> HealthResponse:
    return HealthResponse(status="alive")


@router.get("/ready", response_model=HealthResponse)
async def ready() -> HealthResponse:
    if get_settings().db_validate_on_startup:
        async with get_async_engine().connect() as connection:
            await connection.execute(text("SELECT 1"))
    return HealthResponse(status="ready")
