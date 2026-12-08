from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import __version__
from app.api.applications import router as applications_router
from app.api.cover import router as cover_router
from app.api.jobs import router as jobs_router
from app.api.match import router as match_router
from app.api.profiles import router as profiles_router
from app.api.render import router as render_router
from app.api.review import router as review_router
from app.api.tailor import router as tailor_router
from app.api.uploads import PARSE_PATH, too_large_detail
from app.api.uploads import router as uploads_router
from app.api.verify import router as verify_router
from app.core import crypto
from app.core.config import get_settings
from app.core.limits import MULTIPART_OVERHEAD, BodySizeLimitMiddleware, ClientHeaderMiddleware
from app.db.session import get_db
from app.parsing import storage


def _upload_body_limit() -> int:
    return get_settings().max_upload_mb * 1024 * 1024 + MULTIPART_OVERHEAD


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(title="Resume Tailor", version=__version__)
    # Added before CORS so CORS stays outermost and 413s still carry CORS headers.
    application.add_middleware(
        BodySizeLimitMiddleware,
        paths={PARSE_PATH},
        max_bytes=_upload_body_limit,
        detail=too_large_detail,
    )
    # State-changing requests need a custom header, which forces a CORS preflight for any
    # cross-site caller; CORS then refuses it. Inside CORS so the 403 carries CORS headers.
    application.add_middleware(ClientHeaderMiddleware)
    # Reject unexpected Host headers (DNS rebinding).
    application.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,  # no cookies or auth; never grant credentialed cross-origin access
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Accept", "X-RT-Client"],
    )

    storage.validate_key_config()  # bad/missing key config fails at startup, not on first upload

    @application.exception_handler(storage.UploadDecryptError)
    def _decrypt_error(_request: Request, _exc: storage.UploadDecryptError) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={
                "detail": "The stored upload could not be decrypted: the encryption key "
                "(RT_FERNET_KEY / RT_FERNET_OLD_KEYS) does not match the one it was saved with."
            },
        )

    @application.exception_handler(crypto.ColumnDecryptError)
    def _column_decrypt_error(_request: Request, exc: crypto.ColumnDecryptError) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": str(exc)})

    @application.exception_handler(storage.FernetConfigError)
    def _key_config_error(_request: Request, exc: storage.FernetConfigError) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": str(exc)})

    application.include_router(uploads_router)
    application.include_router(jobs_router)
    application.include_router(profiles_router)
    application.include_router(render_router)
    application.include_router(tailor_router)
    application.include_router(review_router)
    application.include_router(verify_router)
    application.include_router(match_router)
    application.include_router(applications_router)
    application.include_router(cover_router)

    @application.get("/health")
    def health(db: Annotated[Session, Depends(get_db)]) -> JSONResponse:
        try:
            db.execute(text("SELECT 1"))
        except Exception:  # noqa: BLE001 - any DB failure means unhealthy
            return JSONResponse(
                status_code=503,
                content={"status": "error", "db": "error", "version": __version__},
            )
        return JSONResponse({"status": "ok", "db": "ok", "version": __version__})

    return application


app = create_app()
