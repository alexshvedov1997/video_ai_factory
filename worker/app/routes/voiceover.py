from fastapi import APIRouter, Depends, HTTPException, status

from app.config import Settings, get_settings
from app.models.voiceover import GeneratedVoiceoverResult
from app.routes.projects import get_project_service
from app.services.project_service import InvalidProjectState, ProjectService
from app.services.voiceover_service import (
    InvalidVoiceover,
    VoiceoverGenerationError,
    VoiceoverService,
)

router = APIRouter(prefix="/projects", tags=["voiceover"])


def get_voiceover_service(
    settings: Settings = Depends(get_settings),
    project_service: ProjectService = Depends(get_project_service),
) -> VoiceoverService:
    return VoiceoverService(settings, project_service)


@router.post(
    "/{project_id}/shots/{shot_number}/voiceover",
    response_model=GeneratedVoiceoverResult,
)
def generate_voiceover(
    project_id: str,
    shot_number: int,
    service: VoiceoverService = Depends(get_voiceover_service),
) -> GeneratedVoiceoverResult:
    try:
        return service.generate_voiceover(project_id, shot_number)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project or script not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except InvalidVoiceover as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    except VoiceoverGenerationError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error
