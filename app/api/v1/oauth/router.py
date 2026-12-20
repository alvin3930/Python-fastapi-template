from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.v1.oauth.schema import OAuthProviderListResponse
from app.services.entrypoint import ServiceEntrypoint, get_service_entrypoint

router = APIRouter()


@router.get("/providers", response_model=OAuthProviderListResponse)
async def oauth_providers(
    services: Annotated[ServiceEntrypoint, Depends(get_service_entrypoint)],
) -> OAuthProviderListResponse:
    return OAuthProviderListResponse(providers=services.oauth.configured_providers())
