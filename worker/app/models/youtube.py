from datetime import datetime

from pydantic import BaseModel, Field


class YouTubeMetadataDraft(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=5_000)
    tags: list[str] = Field(min_length=3, max_length=20)


class YouTubeMetadata(YouTubeMetadataDraft):
    project_id: str
    script_version: int = Field(ge=1)
    model: str
    created_at: datetime
