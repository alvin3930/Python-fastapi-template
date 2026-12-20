from pydantic import BaseModel, ConfigDict


class PasskeyStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    available: bool
    message: str
