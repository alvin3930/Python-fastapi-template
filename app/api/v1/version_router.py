from fastapi import APIRouter

from app.api.v1.auth.router import router as auth_router
from app.api.v1.health.router import router as health_router
from app.api.v1.oauth.router import router as oauth_router
from app.api.v1.passkey.router import router as passkey_router

router = APIRouter(prefix="/v1")
router.include_router(health_router, prefix="/health", tags=["health"])
router.include_router(auth_router, prefix="/auth", tags=["auth"])
router.include_router(passkey_router, prefix="/passkeys", tags=["passkeys"])
router.include_router(oauth_router, prefix="/oauth", tags=["oauth"])
