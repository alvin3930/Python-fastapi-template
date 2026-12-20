from pydantic import BaseModel, ConfigDict


class OAuthProviderListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    providers: list[str]
