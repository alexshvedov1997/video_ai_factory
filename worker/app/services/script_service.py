from datetime import datetime, timezone
import json

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.models.project import Project, ProjectStatus
from app.models.script import GeneratedScript, ScriptDraft
from app.services.project_service import InvalidProjectState, ProjectService

SYSTEM_PROMPT = """
Ты — сценарист и режиссёр. Создай цельную, кинематографичную историю по теме
пользователя и разбей её на отдельные кадры. Все текстовые поля, закадровый
текст и реплики пиши на русском языке. Сохраняй внешность персонажей и детали
мира неизменными между кадрами. Не выдумывай факты о реальных людях и не
представляй вымысел как документальную хронику.

На этом этапе нужен только сценарий для проверки пользователем. Не создавай
технические промпты для генерации изображений или видео — они будут созданы
отдельно после утверждения сценария.

Верни только валидный JSON без Markdown и пояснений со структурой:
{
  "title": "Название",
  "synopsis": "Краткий сюжет",
  "shots": [
    {
      "shot_number": 1,
      "duration_seconds": 15,
      "visual_description": "Кратко и точно: что видно и происходит в кадре",
      "voiceover": "Закадровый текст или пустая строка",
      "dialogue": [{"speaker": "Персонаж", "text": "Реплика"}]
    }
  ]
}
Если реплик нет, dialogue должен быть пустым массивом. Номера кадров начинаются
с 1 и идут последовательно. Для каждого кадра напиши ровно 3 полных, естественно
звучащих предложения в сумме между voiceover и dialogue. Это должен быть связный
и компактный текст для озвучки, а не набор раздробленных реплик.
Запрошенная общая длительность является ориентиром: фактическая длительность
видео определяется длительностью озвучки и может быть больше. Указывай в
duration_seconds реалистичную оценку времени чтения текста кадра в медленном
темпе, не сокращай текст ради точного попадания в исходную длительность.
""".strip()


class ScriptGenerationError(RuntimeError):
    pass


class ScriptService:
    def __init__(
        self,
        settings: Settings,
        project_service: ProjectService,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.projects = project_service
        self.client = client

    def generate(self, project_id: str) -> GeneratedScript:
        project = self.projects.get(project_id)
        if project.status != ProjectStatus.AWAITING_MUSIC:
            raise InvalidProjectState(
                f"Expected status AWAITING_MUSIC, got {project.status}"
            )
        if not all(
            (
                project.topic,
                project.target_duration_seconds,
                project.style_asset_id,
                project.music_asset_id,
            )
        ):
            raise InvalidProjectState(
                "Topic, duration, style and music must be set before generation."
            )

        draft = self._request_draft(project)
        return self._store_draft(project, draft)

    def revise(self, project_id: str, feedback: str) -> GeneratedScript:
        project = self.projects.get(project_id)
        if project.status != ProjectStatus.AWAITING_SCRIPT_APPROVAL:
            raise InvalidProjectState(
                f"Expected status AWAITING_SCRIPT_APPROVAL, got {project.status}"
            )
        current_script = self._load_latest_script(project)
        draft = self._request_draft(project, current_script, feedback.strip())
        return self._store_draft(project, draft)

    def approve(self, project_id: str) -> Project:
        project = self.projects.get(project_id)
        if project.status != ProjectStatus.AWAITING_SCRIPT_APPROVAL:
            raise InvalidProjectState(
                f"Expected status AWAITING_SCRIPT_APPROVAL, got {project.status}"
            )
        if project.latest_script_version is None:
            raise InvalidProjectState("There is no script version to approve.")
        self._load_latest_script(project)

        project.approved_script_version = project.latest_script_version
        project.status = ProjectStatus.APPROVED
        return self.projects.save(project)

    def get_approved(self, project_id: str) -> GeneratedScript:
        project = self.projects.get(project_id)
        if project.approved_script_version is None:
            raise InvalidProjectState("There is no approved script version.")
        path = (
            self.projects.projects_dir
            / project.project_id
            / "scripts"
            / f"script_v{project.approved_script_version:03d}.json"
        )
        if not path.is_file():
            raise FileNotFoundError(str(path))
        return GeneratedScript.model_validate_json(path.read_text(encoding="utf-8"))

    def _store_draft(
        self,
        project: Project,
        draft: ScriptDraft,
    ) -> GeneratedScript:
        version = (project.latest_script_version or 0) + 1
        script = GeneratedScript(
            **draft.model_dump(),
            project_id=project.project_id,
            status=ProjectStatus.AWAITING_SCRIPT_APPROVAL,
            script_version=version,
            target_duration_seconds=project.target_duration_seconds,
            model=self.settings.openrouter_model,
            created_at=datetime.now(timezone.utc),
        )
        self._save_script(script)

        project.latest_script_version = version
        project.status = ProjectStatus.AWAITING_SCRIPT_APPROVAL
        self.projects.save(project)
        return script

    def _load_latest_script(self, project: Project) -> GeneratedScript:
        if project.latest_script_version is None:
            raise InvalidProjectState("There is no generated script.")
        path = (
            self.projects.projects_dir
            / project.project_id
            / "scripts"
            / f"script_v{project.latest_script_version:03d}.json"
        )
        if not path.is_file():
            raise FileNotFoundError(str(path))
        return GeneratedScript.model_validate_json(path.read_text(encoding="utf-8"))

    def _request_draft(
        self,
        project: Project,
        current_script: GeneratedScript | None = None,
        feedback: str | None = None,
    ) -> ScriptDraft:
        if self.client is not None:
            return self._call_openrouter(self.client, project, current_script, feedback)
        with httpx.Client(timeout=self.settings.openrouter_timeout_seconds) as client:
            return self._call_openrouter(client, project, current_script, feedback)

    def _call_openrouter(
        self,
        client: httpx.Client,
        project: Project,
        current_script: GeneratedScript | None = None,
        feedback: str | None = None,
    ) -> ScriptDraft:
        if self.settings.openrouter_api_key is None:
            raise ScriptGenerationError("OPENROUTER_API_KEY is not configured.")
        api_key = self.settings.openrouter_api_key.get_secret_value().strip()
        if not api_key:
            raise ScriptGenerationError("OPENROUTER_API_KEY is not configured.")

        target_duration = project.target_duration_seconds
        if target_duration is None:
            raise InvalidProjectState("Target duration is not set.")
        shot_count = max(1, min(60, round(target_duration / 15)))
        prompt_parts = [
            f"Тема: {json.dumps(project.topic, ensure_ascii=False)}",
            f"Исходная длительность от пользователя: {project.duration_text or 'не указана'}",
            f"Желаемая длительность видео: примерно {target_duration} секунд.",
            f"Ориентир для каждого кадра: около 15 секунд; количество кадров: {shot_count}.",
            "Фактическая длительность определяется озвучкой и может отличаться "
            "от желаемой; не сокращай текст кадров ради точного попадания.",
        ]
        if current_script is None:
            prompt_parts.append(
                "Можно немного изменить число кадров, если это лучше для связности истории."
            )
        else:
            current_draft = current_script.model_dump(
                include={"title", "synopsis", "shots"}
            )
            prompt_parts.extend(
                (
                    "Текущая версия сценария:\n"
                    + json.dumps(current_draft, ensure_ascii=False),
                    "Правка пользователя: " + json.dumps(feedback, ensure_ascii=False),
                    "Примени правку и верни обновлённый сценарий целиком. "
                    "Сохрани остальные части без ненужных изменений. Количество "
                    "кадров можно изменить, если этого требует правка.",
                )
            )
        user_prompt = "\n".join(prompt_parts)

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
                    "temperature": 0.8,
                    "max_tokens": self.settings.openrouter_max_tokens,
                    "reasoning": {
                        "effort": self.settings.openrouter_reasoning_effort,
                        "exclude": True,
                    },
                },
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            details = error.response.text[:500]
            raise ScriptGenerationError(
                f"OpenRouter returned HTTP {error.response.status_code}: {details}"
            ) from error
        except httpx.HTTPError as error:
            raise ScriptGenerationError(
                f"Unable to call OpenRouter: {error}"
            ) from error

        content: object = ""
        finish_reason = "unknown"
        try:
            choice = response.json()["choices"][0]
            finish_reason = choice.get("finish_reason") or "unknown"
            content = choice["message"]["content"]
            if finish_reason == "length":
                raise ScriptGenerationError(
                    "OpenRouter exhausted its output token budget before returning "
                    "a complete script. Retry generation; if the error repeats, "
                    "reduce the number of shots or increase OPENROUTER_MAX_TOKENS."
                )
            if not isinstance(content, str):
                raise TypeError("Model content is not a string.")
            return ScriptDraft.model_validate(json.loads(self._strip_code_fence(content)))
        except (KeyError, IndexError, TypeError, ValueError, ValidationError) as error:
            preview = (
                content.strip()[:700]
                if isinstance(content, str)
                else repr(content)[:700]
            )
            reason = str(error)[:500]
            raise ScriptGenerationError(
                "OpenRouter returned an invalid script structure "
                f"(finish_reason={finish_reason}): {reason}. "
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

    def _save_script(self, script: GeneratedScript) -> None:
        scripts_dir = self.projects.projects_dir / script.project_id / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        path = scripts_dir / f"script_v{script.script_version:03d}.json"
        temporary_path = path.with_name(f"{path.name}.tmp")
        temporary_path.write_text(script.model_dump_json(indent=2), encoding="utf-8")
        temporary_path.replace(path)
