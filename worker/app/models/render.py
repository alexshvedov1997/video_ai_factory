from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field


class RenderedVideoResult(BaseModel):
    project_id: str
    script_version: int
    status: str = "COMPLETED"
    video_file: str = Field(min_length=1)
    subtitles_file: str = Field(min_length=1)
    duration_seconds: float = Field(gt=0)
    video_path: Path
    subtitles_path: Path
    created_at: datetime
    updated_at: datetime
