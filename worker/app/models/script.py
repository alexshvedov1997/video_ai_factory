from datetime import datetime

from pydantic import BaseModel, Field, model_validator

from app.models.project import ProjectStatus


class DialogueLine(BaseModel):
    speaker: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=5_000)


class ScriptShot(BaseModel):
    shot_number: int = Field(ge=1)
    duration_seconds: int = Field(gt=0)
    visual_description: str = Field(min_length=1, max_length=10_000)
    image_prompt: str = Field(default="", max_length=10_000)
    voiceover: str = Field(default="", max_length=10_000)
    dialogue: list[DialogueLine] = Field(default_factory=list)


class ScriptDraft(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    synopsis: str = Field(min_length=1, max_length=10_000)
    shots: list[ScriptShot] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_shot_numbers(self) -> "ScriptDraft":
        numbers = [shot.shot_number for shot in self.shots]
        if numbers != list(range(1, len(self.shots) + 1)):
            raise ValueError("Shot numbers must be sequential and start at 1.")
        return self


class GeneratedScript(ScriptDraft):
    project_id: str
    status: ProjectStatus
    script_version: int = Field(ge=1)
    target_duration_seconds: int = Field(gt=0)
    model: str
    created_at: datetime


class ScriptRevisionRequest(BaseModel):
    feedback: str = Field(min_length=1, max_length=10_000)
