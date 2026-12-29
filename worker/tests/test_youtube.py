from datetime import datetime, timezone
import json

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app
from app.models.project import ProjectCreate, ProjectStatus
from app.models.script import GeneratedScript, ScriptShot
from app.routes.youtube import get_youtube_metadata_service
from app.services.project_service import ProjectService
from app.services.youtube_metadata_service import YouTubeMetadataService

METADATA_DRAFT = {
    "title": "Ночной маяк: таинственный свет над морем",
    "description": (
        "Смотритель старого маяка замечает таинственный свет над ночным морем. "
        "Ему нужно понять, кто подаёт сигнал, пока не наступил рассвет."
    ),
    "tags": ["ночной маяк", "море", "тайна", "короткометражка", "история"],
}


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        openrouter_api_key="test-key",
        openrouter_model="deepseek/deepseek-v4-pro",
    )


def _completed_project(tmp_path) -> tuple[ProjectService, object]:
    projects = ProjectService(tmp_path)
    project = projects.create(
        ProjectCreate(topic="История о ночном маяке", target_duration_seconds=45)
    )
    project.latest_script_version = 1
    project.approved_script_version = 1
    project.status = ProjectStatus.COMPLETED
    project = projects.save(project)
    script = GeneratedScript(
        project_id=project.project_id,
        status=ProjectStatus.AWAITING_SCRIPT_APPROVAL,
        script_version=1,
        target_duration_seconds=45,
        model="test-model",
        created_at=datetime.now(timezone.utc),
        title="Ночной маяк",
        synopsis="Смотритель маяка замечает таинственный свет.",
        shots=[
            ScriptShot(
                shot_number=1,
                duration_seconds=45,
                visual_description="Одинокий маяк над ночным морем.",
                voiceover="Над морем зажёгся маяк. Смотритель услышал далёкий сигнал.",
            )
        ],
    )
    scripts_dir = tmp_path / "projects" / project.project_id / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "script_v001.json").write_text(
        script.model_dump_json(indent=2), encoding="utf-8"
    )
    return projects, project


def _openrouter_client(counter: dict) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        counter["requests"] = counter.get("requests", 0) + 1
        counter["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(METADATA_DRAFT, ensure_ascii=False)
                        },
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_generate_youtube_metadata_and_reuse_saved_result(tmp_path) -> None:
    projects, project = _completed_project(tmp_path)
    counter = {}

    with _openrouter_client(counter) as http_client:
        service = YouTubeMetadataService(_settings(), projects, http_client)
        first = service.generate(project.project_id)
        second = service.generate(project.project_id)

    assert first.title == METADATA_DRAFT["title"]
    assert first.description == METADATA_DRAFT["description"]
    assert first.tags == METADATA_DRAFT["tags"]
    assert second.created_at == first.created_at
    assert counter["requests"] == 1
    assert counter["payload"]["max_tokens"] == 16_000
    assert counter["payload"]["reasoning"] == {"effort": "low", "exclude": True}
    user_prompt = counter["payload"]["messages"][1]["content"]
    assert "Ночной маяк" in user_prompt
    assert (
        tmp_path
        / "projects"
        / project.project_id
        / "youtube"
        / "script_v001.json"
    ).is_file()


def test_youtube_metadata_endpoint(client: TestClient, tmp_path) -> None:
    projects, project = _completed_project(tmp_path)
    counter = {}

    with _openrouter_client(counter) as http_client:
        service = YouTubeMetadataService(_settings(), projects, http_client)
        app.dependency_overrides[get_youtube_metadata_service] = lambda: service
        try:
            response = client.post(
                f"/api/v1/projects/{project.project_id}/youtube-metadata"
            )
        finally:
            app.dependency_overrides.pop(get_youtube_metadata_service, None)

    assert response.status_code == 200
    result = response.json()
    assert result["title"] == METADATA_DRAFT["title"]
    assert result["description"] == METADATA_DRAFT["description"]
    assert result["tags"] == METADATA_DRAFT["tags"]
    assert result["project_id"] == project.project_id
    assert result["script_version"] == 1
