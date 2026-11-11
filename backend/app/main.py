from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.logging_setup import setup_logging
from app.routers import conversations, health
from app.voice import gateway


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(json_output=settings.env == "prod")
    app = FastAPI(title="Intake Agent")
    # Only the site's own origins, and only what the widget uses (SPEC section 15).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Accept"],
    )
    app.include_router(health.router)
    app.include_router(conversations.router)
    app.include_router(gateway.router)
    return app


app = create_app()
