from fastapi import APIRouter, Depends, HTTPException, status

from app.config import Settings, get_settings
from app.models.youtube import YouTubeMetadata
from app.routes.projects import get_project_service
from app.services.project_service import InvalidProjectState, ProjectService
from app.services.youtube_metadata_service import (
    YouTubeMetadataGenerationError,
    YouTubeMetadataService,
)

router = APIRouter(prefix="/projects", tags=["youtube"])


def get_youtube_metadata_service(
    settings: Settings = Depends(get_settings),
    project_service: ProjectService = Depends(get_project_service),
) -> YouTubeMetadataService:
    return YouTubeMetadataService(settings, project_service)


@router.post("/{project_id}/youtube-metadata", response_model=YouTubeMetadata)
def generate_youtube_metadata(
    project_id: str,
    service: YouTubeMetadataService = Depends(get_youtube_metadata_service),
) -> YouTubeMetadata:
    try:
        return service.generate(project_id)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project or script not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except YouTubeMetadataGenerationError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error
