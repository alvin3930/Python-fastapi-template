from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.v1.passkey.schema import PasskeyStatusResponse
from app.services.entrypoint import ServiceEntrypoint, get_service_entrypoint

router = APIRouter()


@router.get("/status", response_model=PasskeyStatusResponse)
async def passkey_status(
    services: Annotated[ServiceEntrypoint, Depends(get_service_entrypoint)],
) -> PasskeyStatusResponse:
    available, message = services.passkey.status()
    return PasskeyStatusResponse(available=available, message=message)
