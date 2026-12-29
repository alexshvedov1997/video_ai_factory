from fastapi import APIRouter, Depends, HTTPException, status

from app.config import Settings, get_settings
from app.models.project import Project
from app.models.script import GeneratedScript, ScriptRevisionRequest
from app.routes.projects import get_project_service
from app.services.project_service import InvalidProjectState, ProjectService
from app.services.script_service import ScriptGenerationError, ScriptService

router = APIRouter(prefix="/projects", tags=["scripts"])


def get_script_service(
    settings: Settings = Depends(get_settings),
    project_service: ProjectService = Depends(get_project_service),
) -> ScriptService:
    return ScriptService(settings, project_service)


@router.post("/{project_id}/script/generate", response_model=GeneratedScript)
def generate_script(
    project_id: str,
    service: ScriptService = Depends(get_script_service),
) -> GeneratedScript:
    try:
        return service.generate(project_id)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except ScriptGenerationError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error


@router.post("/{project_id}/script/revise", response_model=GeneratedScript)
def revise_script(
    project_id: str,
    payload: ScriptRevisionRequest,
    service: ScriptService = Depends(get_script_service),
) -> GeneratedScript:
    try:
        return service.revise(project_id, payload.feedback)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except ScriptGenerationError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error


@router.post("/{project_id}/script/approve", response_model=Project)
def approve_script(
    project_id: str,
    service: ScriptService = Depends(get_script_service),
) -> Project:
    try:
        return service.approve(project_id)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error


@router.get("/{project_id}/script/approved", response_model=GeneratedScript)
def get_approved_script(
    project_id: str,
    service: ScriptService = Depends(get_script_service),
) -> GeneratedScript:
    try:
        return service.get_approved(project_id)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project or script not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
