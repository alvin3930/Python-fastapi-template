from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.v1.auth.schema import UserCountResponse
from app.services.entrypoint import ServiceEntrypoint, get_service_entrypoint

router = APIRouter()


@router.get("/users/count", response_model=UserCountResponse)
async def user_count(
    services: Annotated[ServiceEntrypoint, Depends(get_service_entrypoint)],
) -> UserCountResponse:
    return UserCountResponse(count=await services.auth.user_count())
