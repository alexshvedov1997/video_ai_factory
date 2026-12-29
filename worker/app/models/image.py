from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class ImageStatus(StrEnum):
    PROMPT_READY = "PROMPT_READY"
    GENERATING = "GENERATING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ImagePromptResult(BaseModel):
    project_id: str
    script_version: int
    shot_number: int
    status: ImageStatus
    image_prompt: str = Field(min_length=1, max_length=2_200)
    negative_prompt: str = Field(default="", max_length=700)
    # Kept for API compatibility; character references are no longer used.
    requires_character_reference: bool = False
    created_at: datetime


class GeneratedImageResult(BaseModel):
    project_id: str
    script_version: int
    shot_number: int
    status: ImageStatus
    image_prompt: str = Field(min_length=1)
    image_file: str = Field(min_length=1)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    created_at: datetime
