from fastapi import APIRouter, Depends, HTTPException, status

from app.config import Settings, get_settings
from app.models.project import (
    DurationUpdate,
    Project,
    ProjectCreate,
    TopicUpdate,
)
from app.services.project_service import (
    InvalidDuration,
    InvalidProjectState,
    ProjectService,
)

router = APIRouter(prefix="/projects", tags=["projects"])


def get_project_service(
    settings: Settings = Depends(get_settings),
) -> ProjectService:
    return ProjectService(settings.data_dir)


@router.post("", response_model=Project, status_code=status.HTTP_201_CREATED)
def create_project(
    payload: ProjectCreate,
    service: ProjectService = Depends(get_project_service),
) -> Project:
    return service.create(payload)


@router.get("/telegram/{chat_id}/active", response_model=Project)
def get_active_telegram_project(
    chat_id: int,
    service: ProjectService = Depends(get_project_service),
) -> Project:
    try:
        return service.get_active_for_telegram(chat_id)
    except FileNotFoundError as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active project. Send /new first.",
        ) from error


@router.patch("/{project_id}/topic", response_model=Project)
def update_topic(
    project_id: str,
    payload: TopicUpdate,
    service: ProjectService = Depends(get_project_service),
) -> Project:
    try:
        return service.update_topic(project_id, payload.topic)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error


@router.patch("/{project_id}/duration", response_model=Project)
def update_duration(
    project_id: str,
    payload: DurationUpdate,
    service: ProjectService = Depends(get_project_service),
) -> Project:
    try:
        return service.update_duration(project_id, payload.duration_text)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except InvalidDuration as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error


@router.get("/{project_id}", response_model=Project)
def get_project(
    project_id: str,
    service: ProjectService = Depends(get_project_service),
) -> Project:
    try:
        return service.get(project_id)
    except FileNotFoundError as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        ) from error
