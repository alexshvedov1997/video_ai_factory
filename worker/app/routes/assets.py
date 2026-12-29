from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status

from app.models.project import Project
from app.routes.projects import get_project_service
from app.services.asset_service import AssetService, InvalidAsset
from app.services.project_service import InvalidProjectState, ProjectService

router = APIRouter(prefix="/projects", tags=["assets"])


def get_asset_service(
    project_service: ProjectService = Depends(get_project_service),
) -> AssetService:
    return AssetService(project_service)


@router.post("/{project_id}/assets/style", response_model=Project)
async def upload_style(
    project_id: str,
    file: UploadFile = File(...),
    service: AssetService = Depends(get_asset_service),
) -> Project:
    try:
        content = await file.read()
        return service.save_style(project_id, content, file.filename, file.content_type)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except InvalidAsset as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error


@router.post("/{project_id}/assets/music", response_model=Project)
async def upload_music(
    project_id: str,
    file: UploadFile = File(...),
    service: AssetService = Depends(get_asset_service),
) -> Project:
    try:
        content = await file.read()
        return service.save_music(project_id, content, file.filename, file.content_type)
    except FileNotFoundError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found") from error
    except InvalidProjectState as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except InvalidAsset as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
