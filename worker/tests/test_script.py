import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app
from app.models.project import ProjectCreate, ProjectStatus
from app.routes.scripts import get_script_service
from app.services.project_service import ProjectService
from app.services.script_service import ScriptGenerationError, ScriptService

SCRIPT_DRAFT = {
    "title": "Ночной маяк",
    "synopsis": "Смотритель маяка замечает таинственный свет в море.",
    "shots": [
        {
            "shot_number": 1,
            "duration_seconds": 15,
            "visual_description": "Одинокий маяк стоит над ночным морем.",
            "voiceover": "На самом краю берега стоял старый маяк.",
            "dialogue": [],
        },
        {
            "shot_number": 2,
            "duration_seconds": 15,
            "visual_description": "Смотритель замечает свет на горизонте.",
            "voiceover": "",
            "dialogue": [{"speaker": "Смотритель", "text": "Кто там, в море?"}],
        },
    ],
}


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        openrouter_api_key="test-key",
        openrouter_model="deepseek/deepseek-v4-pro",
    )


def _ready_project(tmp_path) -> tuple[ProjectService, dict]:
    projects = ProjectService(tmp_path)
    project = projects.create(
        ProjectCreate(topic="История о ночном маяке", target_duration_seconds=30)
    )
    project.duration_text = "30 секунд"
    project.style_asset_id = "style_test"
    project.music_asset_id = "music_test"
    project.status = ProjectStatus.AWAITING_MUSIC
    project = projects.save(project)
    return projects, project


def _openrouter_response(content: dict | str) -> httpx.Response:
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False)
    return httpx.Response(
        200,
        json={"choices": [{"message": {"role": "assistant", "content": content}}]},
    )


def test_length_finish_returns_clear_error_without_saving(tmp_path) -> None:
    projects, project = _ready_project(tmp_path)
    response = httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {"role": "assistant", "content": None},
                    "finish_reason": "length",
                }
            ]
        },
    )

    with httpx.Client(
        transport=httpx.MockTransport(lambda request: response)
    ) as http_client:
        service = ScriptService(_settings(), projects, http_client)
        with pytest.raises(
            ScriptGenerationError,
            match="exhausted its output token budget",
        ):
            service.generate(project.project_id)

    unchanged = projects.get(project.project_id)
    assert unchanged.status == ProjectStatus.AWAITING_MUSIC
    assert unchanged.latest_script_version is None


def test_generate_script_saves_version(tmp_path) -> None:
    projects, project = _ready_project(tmp_path)
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["authorization"] = request.headers["Authorization"]
        captured["payload"] = json.loads(request.content)
        return _openrouter_response(SCRIPT_DRAFT)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        service = ScriptService(_settings(), projects, http_client)
        script = service.generate(project.project_id)

    assert script.status == ProjectStatus.AWAITING_SCRIPT_APPROVAL
    assert script.script_version == 1
    assert len(script.shots) == 2
    assert captured["authorization"] == "Bearer test-key"
    assert captured["payload"]["model"] == "deepseek/deepseek-v4-pro"
    assert captured["payload"]["reasoning"] == {"effort": "low", "exclude": True}
    user_prompt = captured["payload"]["messages"][1]["content"]
    assert "Желаемая длительность видео: примерно 30 секунд" in user_prompt
    assert "Ориентир для каждого кадра: около 15 секунд" in user_prompt
    assert "количество кадров: 2" in user_prompt
    system_prompt = captured["payload"]["messages"][0]["content"]
    assert "ровно 3 полных" in system_prompt
    assert "ровно 2 полных" not in system_prompt
    assert (
        tmp_path
        / "projects"
        / project.project_id
        / "scripts"
        / "script_v001.json"
    ).is_file()
    updated = projects.get(project.project_id)
    assert updated.status == ProjectStatus.AWAITING_SCRIPT_APPROVAL
    assert updated.latest_script_version == 1


def test_generate_script_endpoint(client: TestClient, tmp_path) -> None:
    projects, project = _ready_project(tmp_path)

    with httpx.Client(
        transport=httpx.MockTransport(lambda request: _openrouter_response(SCRIPT_DRAFT))
    ) as http_client:
        service = ScriptService(_settings(), projects, http_client)
        app.dependency_overrides[get_script_service] = lambda: service
        try:
            response = client.post(
                f"/api/v1/projects/{project.project_id}/script/generate"
            )
        finally:
            app.dependency_overrides.pop(get_script_service, None)

    assert response.status_code == 200
    result = response.json()
    assert result["title"] == "Ночной маяк"
    assert result["status"] == "AWAITING_SCRIPT_APPROVAL"
    assert result["script_version"] == 1


def test_invalid_model_json_does_not_change_project(tmp_path) -> None:
    projects, project = _ready_project(tmp_path)

    with httpx.Client(
        transport=httpx.MockTransport(
            lambda request: _openrouter_response("not valid JSON")
        )
    ) as http_client:
        service = ScriptService(_settings(), projects, http_client)
        with pytest.raises(ScriptGenerationError):
            service.generate(project.project_id)

    unchanged = projects.get(project.project_id)
    assert unchanged.status == ProjectStatus.AWAITING_MUSIC
    assert unchanged.latest_script_version is None


def test_speech_driven_duration_can_differ_from_target(tmp_path) -> None:
    projects, project = _ready_project(tmp_path)
    longer_draft = json.loads(json.dumps(SCRIPT_DRAFT))
    longer_draft["shots"][1]["duration_seconds"] = 60

    with httpx.Client(
        transport=httpx.MockTransport(
            lambda request: _openrouter_response(longer_draft)
        )
    ) as http_client:
        service = ScriptService(_settings(), projects, http_client)
        script = service.generate(project.project_id)

    assert script.target_duration_seconds == 30
    assert sum(shot.duration_seconds for shot in script.shots) == 75
    updated = projects.get(project.project_id)
    assert updated.status == ProjectStatus.AWAITING_SCRIPT_APPROVAL
    assert updated.latest_script_version == 1



def test_revise_creates_new_version_and_approve(tmp_path) -> None:
    projects, project = _ready_project(tmp_path)
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return _openrouter_response(SCRIPT_DRAFT)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        service = ScriptService(_settings(), projects, http_client)
        service.generate(project.project_id)
        revised = service.revise(
            project.project_id,
            "Сделай концовку светлее и сократи диалоги",
        )

        assert revised.script_version == 2
        assert revised.status == ProjectStatus.AWAITING_SCRIPT_APPROVAL
        assert "Сделай концовку светлее" in captured[1]["messages"][1]["content"]
        assert "Текущая версия сценария" in captured[1]["messages"][1]["content"]
        assert (
            tmp_path
            / "projects"
            / project.project_id
            / "scripts"
            / "script_v002.json"
        ).is_file()

        approved = service.approve(project.project_id)

    assert approved.status == ProjectStatus.APPROVED
    assert approved.latest_script_version == 2
    assert approved.approved_script_version == 2
