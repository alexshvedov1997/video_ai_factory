from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse

from app.config import Settings, get_settings
from app.routes.projects import get_project_service
from app.routes.voiceover import get_voiceover_service
from app.services.project_service import InvalidProjectState, ProjectService
from app.services.render_service import InvalidRender, RenderError, RenderService
from app.services.voiceover_service import VoiceoverService

router = APIRouter(prefix="/projects", tags=["render"])


def get_render_service(
    settings: Settings = Depends(get_settings),
    project_service: ProjectService = Depends(get_project_service),
    voiceover_service: VoiceoverService = Depends(get_voiceover_service),
) -> RenderService:
    return RenderService(settings, project_service, voiceover_service)


@router.post(
    "/{project_id}/render",
    response_class=FileResponse,
)
def render_video(
    project_id: str,
    service: RenderService = Depends(get_render_service),
) -> FileResponse:
    try:
        result = service.render(project_id)
        return FileResponse(
            path=result.video_path,
            media_type="video/mp4",
            filename=f"{project_id}.mp4",
        )
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project or asset not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except InvalidRender as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    except RenderError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error
