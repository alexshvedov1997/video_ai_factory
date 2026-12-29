from fastapi import APIRouter, Depends, HTTPException, status

from app.config import Settings, get_settings
from app.models.image import GeneratedImageResult, ImagePromptResult
from app.routes.projects import get_project_service
from app.services.comfyui_service import ComfyUIImageService, ImageGenerationError
from app.services.image_service import (
    ImagePromptGenerationError,
    ImagePromptService,
    InvalidShot,
)
from app.services.project_service import InvalidProjectState, ProjectService

router = APIRouter(prefix="/projects", tags=["images"])


def get_image_prompt_service(
    settings: Settings = Depends(get_settings),
    project_service: ProjectService = Depends(get_project_service),
) -> ImagePromptService:
    return ImagePromptService(settings, project_service)


def get_comfyui_image_service(
    settings: Settings = Depends(get_settings),
    project_service: ProjectService = Depends(get_project_service),
    prompt_service: ImagePromptService = Depends(get_image_prompt_service),
) -> ComfyUIImageService:
    return ComfyUIImageService(settings, project_service, prompt_service)


@router.post(
    "/{project_id}/shots/{shot_number}/image-prompt",
    response_model=ImagePromptResult,
)
def generate_image_prompt(
    project_id: str,
    shot_number: int,
    service: ImagePromptService = Depends(get_image_prompt_service),
) -> ImagePromptResult:
    try:
        return service.generate_prompt(project_id, shot_number)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project or script not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except InvalidShot as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    except ImagePromptGenerationError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error


@router.post(
    "/{project_id}/shots/{shot_number}/image",
    response_model=GeneratedImageResult,
)
def generate_shot_image(
    project_id: str,
    shot_number: int,
    service: ComfyUIImageService = Depends(get_comfyui_image_service),
) -> GeneratedImageResult:
    try:
        return service.generate_image(project_id, shot_number)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project, script or asset not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except InvalidShot as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    except (ImagePromptGenerationError, ImageGenerationError) as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error
