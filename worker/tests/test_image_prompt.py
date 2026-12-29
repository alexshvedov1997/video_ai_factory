from datetime import datetime, timezone
import json

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app
from app.models.project import ProjectCreate, ProjectStatus
from app.models.script import GeneratedScript, ScriptShot
from app.routes.images import get_image_prompt_service
from app.services.image_service import ImagePromptService
from app.services.project_service import ProjectService


def _settings() -> Settings:
    return Settings(_env_file=None, openrouter_api_key="test-key")


def _approved_project(tmp_path) -> tuple[ProjectService, object]:
    projects = ProjectService(tmp_path)
    project = projects.create(
        ProjectCreate(topic="История о ночном маяке", target_duration_seconds=30)
    )
    project.duration_text = "30 секунд"
    project.style_asset_id = "style_test"
    project.music_asset_id = "music_test"
    project.latest_script_version = 1
    project.approved_script_version = 1
    project.status = ProjectStatus.APPROVED
    project = projects.save(project)

    script = GeneratedScript(
        project_id=project.project_id,
        status=ProjectStatus.AWAITING_SCRIPT_APPROVAL,
        script_version=1,
        target_duration_seconds=30,
        model="test-model",
        created_at=datetime.now(timezone.utc),
        title="Ночной маяк",
        synopsis="Смотритель маяка замечает таинственный свет.",
        shots=[
            ScriptShot(
                shot_number=1,
                duration_seconds=15,
                visual_description="Одинокий маяк над ночным морем.",
                voiceover="Начало истории.",
            ),
            ScriptShot(
                shot_number=2,
                duration_seconds=15,
                visual_description="Смотритель видит свет на горизонте.",
            ),
        ],
    )
    scripts_dir = tmp_path / "projects" / project.project_id / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "script_v001.json").write_text(
        script.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return projects, project


def _response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": json.dumps(
                            {
                                "image_prompt": "Cinematic 16:9 frame of a lonely lighthouse above a dark sea at night",
                                "negative_prompt": "text, watermark, extra fingers, duplicate lighthouse",
                                "requires_character_reference": False,
                            }
                        )
                    },
                }
            ]
        },
    )


def test_generate_image_prompt_saves_metadata(tmp_path) -> None:
    projects, project = _approved_project(tmp_path)
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return _response()

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        service = ImagePromptService(_settings(), projects, http_client)
        result = service.generate_prompt(project.project_id, 1)

    assert result.status == "PROMPT_READY"
    assert result.script_version == 1
    assert result.image_prompt.startswith("Cinematic 16:9")
    assert result.negative_prompt == "text, watermark, extra fingers, duplicate lighthouse"
    assert result.requires_character_reference is False
    assert captured["payload"]["max_tokens"] == 2_000
    assert captured["payload"]["model"] == "anthropic/claude-sonnet-5.5"
    assert captured["payload"]["reasoning"] == {"effort": "low", "exclude": True}
    assert "Одинокий маяк" in captured["payload"]["messages"][1]["content"]
    system_prompt = captured["payload"]["messages"][0]["content"]
    assert "one main person" in system_prompt
    assert "essential vehicles" in system_prompt
    assert "medium or wide cinematic shot" in system_prompt
    assert "meaningful environmental details" in system_prompt
    assert "exactly one" in system_prompt
    assert "no passengers" in system_prompt
    assert "only one visible face" in system_prompt
    assert "80–140" in system_prompt
    metadata_path = (
        tmp_path
        / "projects"
        / project.project_id
        / "images"
        / "script_v001"
        / "shot_001.json"
    )
    assert metadata_path.is_file()
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert metadata["style_asset_id"] == "style_test"
    assert metadata["negative_prompt"] == result.negative_prompt
    assert metadata["requires_character_reference"] is False
    assert metadata["image_prompt_profile"] == "selective_reference_scene_prompt_v6"
    assert "inspiration rather than an exact template" in system_prompt
    assert metadata["image_file"] is None
    assert projects.get(project.project_id).status == ProjectStatus.GENERATING_IMAGES


def test_generate_image_prompt_endpoint(client: TestClient, tmp_path) -> None:
    projects, project = _approved_project(tmp_path)

    with httpx.Client(
        transport=httpx.MockTransport(lambda request: _response())
    ) as http_client:
        service = ImagePromptService(_settings(), projects, http_client)
        app.dependency_overrides[get_image_prompt_service] = lambda: service
        try:
            response = client.post(
                f"/api/v1/projects/{project.project_id}/shots/1/image-prompt"
            )
        finally:
            app.dependency_overrides.pop(get_image_prompt_service, None)

    assert response.status_code == 200
    assert response.json()["shot_number"] == 1
    assert response.json()["status"] == "PROMPT_READY"
