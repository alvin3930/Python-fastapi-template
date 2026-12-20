from pydantic import BaseModel, ConfigDict


class UserCountResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    count: int
