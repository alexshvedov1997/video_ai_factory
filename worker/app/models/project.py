from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class ProjectStatus(StrEnum):
    NEW = "NEW"
    AWAITING_TOPIC = "AWAITING_TOPIC"
    AWAITING_DURATION = "AWAITING_DURATION"
    AWAITING_STYLE = "AWAITING_STYLE"
    AWAITING_MUSIC = "AWAITING_MUSIC"
    GENERATING_SCRIPT = "GENERATING_SCRIPT"
    AWAITING_SCRIPT_APPROVAL = "AWAITING_SCRIPT_APPROVAL"
    EDITING_SCRIPT = "EDITING_SCRIPT"
    APPROVED = "APPROVED"
    GENERATING_IMAGES = "GENERATING_IMAGES"
    IMAGE_QC = "IMAGE_QC"
    REGENERATING_IMAGE = "REGENERATING_IMAGE"
    AWAITING_IMAGE_DECISION = "AWAITING_IMAGE_DECISION"
    IMAGES_READY = "IMAGES_READY"
    GENERATING_VOICE = "GENERATING_VOICE"
    RENDERING = "RENDERING"
    FINAL_QC = "FINAL_QC"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class ProjectCreate(BaseModel):
    telegram_chat_id: int | None = None
    telegram_user_id: int | None = None
    topic: str | None = Field(default=None, max_length=10_000)
    target_duration_seconds: int | None = Field(default=None, gt=0)


class TopicUpdate(BaseModel):
    topic: str = Field(min_length=1, max_length=10_000)


class DurationUpdate(BaseModel):
    duration_text: str = Field(min_length=1, max_length=50)


class Project(BaseModel):
    project_id: str
    status: ProjectStatus = ProjectStatus.NEW
    telegram_chat_id: int | None = None
    telegram_user_id: int | None = None
    topic: str | None = None
    duration_text: str | None = None
    target_duration_seconds: int | None = None
    style_asset_id: str | None = None
    music_asset_id: str | None = None
    latest_script_version: int | None = None
    approved_script_version: int | None = None
    created_at: datetime
    updated_at: datetime
