from fastapi import FastAPI

from app.config import get_settings
from app.routes import assets, health, images, projects, render, scripts, voiceover, youtube

settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
)
app.include_router(health.router)
app.include_router(projects.router, prefix="/api/v1")
app.include_router(assets.router, prefix="/api/v1")
app.include_router(scripts.router, prefix="/api/v1")
app.include_router(images.router, prefix="/api/v1")
app.include_router(voiceover.router, prefix="/api/v1")
app.include_router(render.router, prefix="/api/v1")
app.include_router(youtube.router, prefix="/api/v1")
