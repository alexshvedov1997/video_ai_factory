from datetime import datetime, timezone
import json

import httpx

from app.config import Settings
from app.models.image import ImagePromptResult, ImageStatus
from app.models.project import Project, ProjectStatus
from app.models.script import GeneratedScript, ScriptShot
from app.services.project_service import InvalidProjectState, ProjectService

CINEMATIC_COMPOSITION_PROMPT = (
    "One main subject with essential props and one static, readable action. "
    "Prefer a medium or wide cinematic shot with a clear silhouette and the "
    "full character design when a person is present. Keep the composition "
    "readable while retaining meaningful environmental detail, fine ink "
    "linework and watercolor texture from the art reference. Avoid crowds, "
    "duplicate people, unnecessary simultaneous actions and legible text."
)
COMPOSITION_PROFILE = "single_pass_cinematic_composition_v4"
IMAGE_PROMPT_PROFILE = "selective_reference_scene_prompt_v6"

PROMPT_SYSTEM = """
You are an image-prompt director. Create one English prompt of 80–140 words for
a single video frame. Preserve broad character identity cues, clothing colors,
essential props, location and timeline from the supplied scene context. Treat the
character reference as inspiration rather than an exact template: natural variation
in face shape, facial features, body proportions and clothing details is allowed.
Describe the visible main subject, one static action, environment, composition,
scene-essential illumination and meaningful environmental details. The frame must
be landscape 16:9.
Use one main person when the scene requires a person, with no more than one or two
essential vehicles or large props. Prefer a medium or wide cinematic shot with a
clear silhouette and the full character visible when appropriate. Avoid several
interacting characters, simultaneous secondary actions, intricate finger gestures
and unnecessarily complex machinery. Do not hide hands unless the composition
naturally excludes them.
Do not mention an artistic medium, rendering style, color palette, photorealism
or visual treatment: the supplied art reference exclusively controls those
properties. Do not suppress environmental detail, ink linework or texture.
Do not introduce extra characters, duplicate people or objects, captions, logos,
watermarks or legible text. For driving scenes, explicitly require exactly one
driver, no passengers and only one visible face.
Set requires_character_reference to true only when the current shot visibly contains
the main human character represented by the user's uploaded character reference.
Set it to false for landscapes, objects, empty interiors and shots containing only
other people. When false, do not describe or introduce the reference character.
Also create a short scene-specific negative_prompt in English: comma-separated
defects and unwanted elements, at most 35 words. Include relevant anatomy,
duplication, geometry, noise, text and watermark exclusions. Keep image_prompt
below 140 words.
Return only valid JSON without Markdown:
{"image_prompt": "...", "negative_prompt": "...", "requires_character_reference": true}.
""".strip()


class InvalidShot(ValueError):
    pass


class ImagePromptGenerationError(RuntimeError):
    pass


class ImagePromptService:
    def __init__(
        self,
        settings: Settings,
        project_service: ProjectService,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.projects = project_service
        self.client = client

    def generate_prompt(self, project_id: str, shot_number: int) -> ImagePromptResult:
        project = self.projects.get(project_id)
        allowed_statuses = {ProjectStatus.APPROVED, ProjectStatus.GENERATING_IMAGES}
        if project.status not in allowed_statuses:
            raise InvalidProjectState(
                f"Expected status APPROVED or GENERATING_IMAGES, got {project.status}"
            )
        script = self._load_approved_script(project)
        shot = next((item for item in script.shots if item.shot_number == shot_number), None)
        if shot is None:
            raise InvalidShot(f"Shot {shot_number} does not exist in the approved script.")

        prompt, negative_prompt, requires_character = self._request_prompt(
            project, script, shot
        )
        now = datetime.now(timezone.utc)
        result = ImagePromptResult(
            project_id=project.project_id,
            script_version=script.script_version,
            shot_number=shot_number,
            status=ImageStatus.PROMPT_READY,
            image_prompt=prompt,
            negative_prompt=negative_prompt,
            requires_character_reference=requires_character,
            created_at=now,
        )
        self._save_metadata(result, project, shot)

        project.status = ProjectStatus.GENERATING_IMAGES
        self.projects.save(project)
        return result

    def _request_prompt(
        self,
        project: Project,
        script: GeneratedScript,
        shot: ScriptShot,
    ) -> tuple[str, str, bool]:
        api_key = (
            self.settings.openrouter_api_key.get_secret_value().strip()
            if self.settings.openrouter_api_key is not None
            else ""
        )
        if not api_key:
            raise ImagePromptGenerationError("OPENROUTER_API_KEY is not configured.")

        scene_context = {
            "title": script.title,
            "synopsis": script.synopsis,
            "all_shots": [
                {
                    "shot_number": item.shot_number,
                    "visual_description": item.visual_description,
                }
                for item in script.shots
            ],
            "current_shot": shot.model_dump(exclude={"image_prompt"}),
        }
        user_prompt = (
            "Create an image prompt for current_shot. Use all_shots only as continuity "
            "context. Return one JSON object.\n"
            + json.dumps(scene_context, ensure_ascii=False)
        )

        if self.client is not None:
            return self._call_openrouter(self.client, api_key, user_prompt)
        with httpx.Client(timeout=self.settings.openrouter_timeout_seconds) as client:
            return self._call_openrouter(client, api_key, user_prompt)

    def _call_openrouter(
        self,
        client: httpx.Client,
        api_key: str,
        user_prompt: str,
    ) -> tuple[str, str, bool]:
        try:
            response = client.post(
                f"{self.settings.openrouter_base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.settings.openrouter_image_prompt_model,
                    "messages": [
                        {"role": "system", "content": PROMPT_SYSTEM},
                        {"role": "user", "content": user_prompt},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.5,
                    "max_tokens": min(
                        self.settings.openrouter_image_prompt_max_tokens,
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
            raise ImagePromptGenerationError(
                f"OpenRouter returned HTTP {error.response.status_code}: "
                f"{error.response.text[:500]}"
            ) from error
        except httpx.HTTPError as error:
            raise ImagePromptGenerationError(
                f"Unable to call OpenRouter: {error}"
            ) from error

        content: object = ""
        finish_reason = "unknown"
        try:
            choice = response.json()["choices"][0]
            finish_reason = choice.get("finish_reason") or "unknown"
            content = choice["message"]["content"]
            if finish_reason == "length":
                raise ImagePromptGenerationError(
                    "OpenRouter exhausted the "
                    f"{self.settings.openrouter_image_prompt_max_tokens}-token "
                    "image-prompt budget. Retry this shot; completed shots will be reused."
                )
            if not isinstance(content, str):
                raise TypeError("Model content is not a string.")
            payload = json.loads(self._strip_code_fence(content))
            prompt = payload["image_prompt"].strip()
            negative_prompt = payload["negative_prompt"].strip()
            requires_character = payload["requires_character_reference"]
            if not isinstance(requires_character, bool):
                raise TypeError("requires_character_reference must be a boolean.")
            if not prompt or not negative_prompt:
                raise ValueError("Image prompt or negative prompt is empty.")
            if len(prompt) > 2_200 or len(negative_prompt) > 700:
                raise ValueError("Image prompt or negative prompt exceeds its length limit.")
            return prompt, negative_prompt, requires_character
        except (KeyError, TypeError, ValueError, IndexError) as error:
            preview = (
                content.strip()[:700]
                if isinstance(content, str)
                else repr(content)[:700]
            )
            raise ImagePromptGenerationError(
                "OpenRouter returned an invalid image prompt "
                f"(finish_reason={finish_reason}): {str(error)[:300]}. "
                f"Content preview: {preview}"
            ) from error

    def _load_approved_script(self, project: Project) -> GeneratedScript:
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

    def _save_metadata(
        self,
        result: ImagePromptResult,
        project: Project,
        shot: ScriptShot,
    ) -> None:
        images_dir = (
            self.projects.projects_dir
            / project.project_id
            / "images"
            / f"script_v{result.script_version:03d}"
        )
        images_dir.mkdir(parents=True, exist_ok=True)
        metadata = result.model_dump(mode="json")
        metadata.update(
            {
                "visual_description": shot.visual_description,
                "style_asset_id": project.style_asset_id,
                "image_prompt_model": self.settings.openrouter_image_prompt_model,
                "image_prompt_profile": IMAGE_PROMPT_PROFILE,
                "image_file": None,
            }
        )
        path = images_dir / f"shot_{result.shot_number:03d}.json"
        temporary_path = path.with_name(f"{path.name}.tmp")
        temporary_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary_path.replace(path)

    @staticmethod
    def _strip_code_fence(content: str) -> str:
        text = content.strip()
        if not text.startswith("```"):
            return text
        lines = text.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
