from datetime import datetime, timezone
import json

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.models.project import ProjectStatus
from app.models.script import GeneratedScript
from app.models.youtube import YouTubeMetadata, YouTubeMetadataDraft
from app.services.project_service import InvalidProjectState, ProjectService

SYSTEM_PROMPT = """
Ты — редактор YouTube. По утверждённому сценарию создай привлекательные, но
честные метаданные для публикации видео. Не выдумывай факты, которых нет в
сценарии, и не используй вводящий в заблуждение кликбейт. Название, описание и
основные теги пиши на русском языке; английские теги добавляй только если они
действительно соответствуют теме.

Верни только валидный JSON без Markdown и пояснений со структурой:
{
  "title": "Название длиной не более 100 символов",
  "description": "Описание видео: 2–4 связных абзаца, без выдуманных ссылок",
  "tags": ["10–15 конкретных поисковых тегов без символа #"]
}
Не повторяй один и тот же тег в разных вариантах написания.
""".strip()


class YouTubeMetadataGenerationError(RuntimeError):
    pass


class YouTubeMetadataService:
    def __init__(
        self,
        settings: Settings,
        project_service: ProjectService,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.projects = project_service
        self.client = client

    def generate(self, project_id: str) -> YouTubeMetadata:
        project = self.projects.get(project_id)
        if project.status != ProjectStatus.COMPLETED:
            raise InvalidProjectState(
                f"Expected status COMPLETED, got {project.status}"
            )
        script = self._load_approved_script(project_id, project.approved_script_version)
        output_dir = (
            self.projects.projects_dir
            / project_id
            / "youtube"
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / f"script_v{script.script_version:03d}.json"
        if path.is_file():
            return YouTubeMetadata.model_validate_json(path.read_text(encoding="utf-8"))

        draft = self._request_draft(script)
        result = YouTubeMetadata(
            **draft.model_dump(),
            project_id=project_id,
            script_version=script.script_version,
            model=self.settings.openrouter_model,
            created_at=datetime.now(timezone.utc),
        )
        temporary_path = path.with_name(f"{path.name}.tmp")
        temporary_path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        temporary_path.replace(path)
        return result

    def _load_approved_script(
        self,
        project_id: str,
        approved_version: int | None,
    ) -> GeneratedScript:
        if approved_version is None:
            raise InvalidProjectState("There is no approved script version.")
        path = (
            self.projects.projects_dir
            / project_id
            / "scripts"
            / f"script_v{approved_version:03d}.json"
        )
        if not path.is_file():
            raise FileNotFoundError(str(path))
        return GeneratedScript.model_validate_json(path.read_text(encoding="utf-8"))

    def _request_draft(self, script: GeneratedScript) -> YouTubeMetadataDraft:
        if self.client is not None:
            return self._call_openrouter(self.client, script)
        with httpx.Client(timeout=self.settings.openrouter_timeout_seconds) as client:
            return self._call_openrouter(client, script)

    def _call_openrouter(
        self,
        client: httpx.Client,
        script: GeneratedScript,
    ) -> YouTubeMetadataDraft:
        if self.settings.openrouter_api_key is None:
            raise YouTubeMetadataGenerationError("OPENROUTER_API_KEY is not configured.")
        api_key = self.settings.openrouter_api_key.get_secret_value().strip()
        if not api_key:
            raise YouTubeMetadataGenerationError("OPENROUTER_API_KEY is not configured.")

        script_context = script.model_dump(
            include={"title", "synopsis", "shots"}
        )
        user_prompt = (
            "Создай метаданные YouTube для этого утверждённого сценария:\n"
            + json.dumps(script_context, ensure_ascii=False)
        )
        try:
            response = client.post(
                f"{self.settings.openrouter_base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.settings.openrouter_model,
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.7,
                    "max_tokens": min(
                        self.settings.openrouter_aux_max_tokens,
                        self.settings.openrouter_max_tokens,
                    ),
                    "reasoning": {
                        "effort": self.settings.openrouter_reasoning_effort,
                        "exclude": True,
                    },
                },
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            details = error.response.text[:500]
            raise YouTubeMetadataGenerationError(
                f"OpenRouter returned HTTP {error.response.status_code}: {details}"
            ) from error
        except httpx.HTTPError as error:
            raise YouTubeMetadataGenerationError(
                f"Unable to call OpenRouter: {error}"
            ) from error

        content: object = ""
        finish_reason = "unknown"
        try:
            choice = response.json()["choices"][0]
            finish_reason = choice.get("finish_reason") or "unknown"
            content = choice["message"]["content"]
            if finish_reason == "length":
                raise YouTubeMetadataGenerationError(
                    "OpenRouter exhausted its output token budget before returning "
                    "complete YouTube metadata. Retry the metadata request."
                )
            if not isinstance(content, str):
                raise TypeError("Model content is not a string.")
            return YouTubeMetadataDraft.model_validate(
                json.loads(self._strip_code_fence(content))
            )
        except (KeyError, IndexError, TypeError, ValueError, ValidationError) as error:
            preview = (
                content.strip()[:700]
                if isinstance(content, str)
                else repr(content)[:700]
            )
            raise YouTubeMetadataGenerationError(
                "OpenRouter returned invalid YouTube metadata "
                f"(finish_reason={finish_reason}): {str(error)[:500]}. "
                f"Content preview: {preview}"
            ) from error

    @staticmethod
    def _strip_code_fence(content: str) -> str:
        text = content.strip()
        if not text.startswith("```"):
            return text
        lines = text.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
