from fastapi import APIRouter, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.health.schema import HealthResponse
from app.database.engine_maker.async_engine import get_async_engine

router = APIRouter()


@router.get("/live", response_model=HealthResponse)
async def live() -> HealthResponse:
    """Process liveness: no network/database dependency."""
    return HealthResponse(status="alive")


@router.get("/ready", response_model=HealthResponse)
async def ready() -> HealthResponse:
    """Readiness: verify the configured database is reachable."""
    try:
        async with get_async_engine().connect() as connection:
            await connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is not ready",
        ) from exc
    return HealthResponse(status="ready")
