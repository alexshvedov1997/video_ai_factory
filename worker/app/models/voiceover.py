from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class VoiceoverStatus(StrEnum):
    SUBMITTING = "SUBMITTING"
    GENERATING = "GENERATING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class GeneratedVoiceoverResult(BaseModel):
    project_id: str
    script_version: int
    shot_number: int
    status: VoiceoverStatus
    source_text: str = Field(min_length=1)
    voice: str = Field(min_length=1)
    provider: str = "zvukogram"
    provider_request_id: str = Field(min_length=1)
    audio_file: str = Field(min_length=1)
    duration_seconds: float = Field(gt=0)
    format: str = "mp3"
    cost: float | None = Field(default=None, ge=0)
    created_at: datetime
    updated_at: datetime
