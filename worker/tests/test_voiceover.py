from datetime import datetime, timezone
import json
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app
from app.models.project import ProjectCreate, ProjectStatus
from app.models.script import DialogueLine, GeneratedScript, ScriptShot
from app.routes.voiceover import get_voiceover_service
from app.services.project_service import ProjectService
from app.services.voiceover_service import VoiceoverService

SOURCE_TEXT = "Над морем зажёгся маяк.\n\nМы должны успеть до рассвета."
AUDIO_BYTES = b"fake-mp3-audio"


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        zvukogram_token="test-token",
        zvukogram_email="test@example.com",
        zvukogram_voice="Мартын",
        zvukogram_base_url="https://zvukogram.test/index.php?r=api",
        zvukogram_poll_interval_seconds=0,
    )


def _approved_project(tmp_path) -> tuple[ProjectService, object]:
    projects = ProjectService(tmp_path)
    project = projects.create(
        ProjectCreate(topic="История о ночном маяке", target_duration_seconds=15)
    )
    project.duration_text = "15 секунд"
    project.latest_script_version = 1
    project.approved_script_version = 1
    project.status = ProjectStatus.GENERATING_IMAGES
    project = projects.save(project)

    script = GeneratedScript(
        project_id=project.project_id,
        status=ProjectStatus.AWAITING_SCRIPT_APPROVAL,
        script_version=1,
        target_duration_seconds=15,
        model="test-model",
        created_at=datetime.now(timezone.utc),
        title="Ночной маяк",
        synopsis="Смотритель маяка замечает таинственный свет.",
        shots=[
            ScriptShot(
                shot_number=1,
                duration_seconds=15,
                visual_description="Одинокий маяк над ночным морем.",
                voiceover="Над морем зажёгся маяк.",
                dialogue=[
                    DialogueLine(
                        speaker="Смотритель",
                        text="Мы должны успеть до рассвета.",
                    )
                ],
            )
        ],
    )
    scripts_dir = tmp_path / "projects" / project.project_id / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "script_v001.json").write_text(
        script.model_dump_json(indent=2), encoding="utf-8"
    )
    return projects, project


def _zvukogram_client(counter: dict) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        api_method = request.url.params.get("r")
        if api_method == "api/longtext":
            counter["create"] = counter.get("create", 0) + 1
            counter["create_data"] = parse_qs(request.content.decode())
            return httpx.Response(200, json={"id": "job-1", "status": 0})
        if api_method == "api/result":
            counter["result"] = counter.get("result", 0) + 1
            data = parse_qs(request.content.decode())
            job_id = data["id"][0]
            return httpx.Response(
                200,
                json={
                    "id": job_id,
                    "status": 1,
                    "file": f"https://zvukogram.test/audio/{job_id}.mp3",
                    "duration": 4.5,
                    "format": "mp3",
                    "cost": 0.25,
                },
            )
        if request.url.path.startswith("/audio/"):
            counter["download"] = counter.get("download", 0) + 1
            return httpx.Response(200, content=AUDIO_BYTES)
        return httpx.Response(404, text="Unknown test endpoint")

    return httpx.Client(transport=httpx.MockTransport(handler))


def _patch_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        VoiceoverService,
        "_probe_duration",
        staticmethod(lambda path: 4.25),
    )


def test_generate_voiceover_saves_audio_and_reuses_it(tmp_path, monkeypatch) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    _patch_probe(monkeypatch)

    with _zvukogram_client(counter) as http_client:
        service = VoiceoverService(_settings(), projects, http_client)
        first = service.generate_voiceover(project.project_id, 1)
        second = service.generate_voiceover(project.project_id, 1)

    assert first.status == "COMPLETED"
    assert second.audio_file == first.audio_file
    assert first.provider_request_id == "job-1"
    assert first.source_text == SOURCE_TEXT
    assert first.duration_seconds == 4.25
    assert first.cost == 0.25
    assert counter["create"] == 1
    assert counter["result"] == 1
    assert counter["download"] == 1
    assert counter["create_data"]["voice"] == ["Мартын"]
    assert counter["create_data"]["speed"] == ["0.75"]
    assert counter["create_data"]["text"] == [SOURCE_TEXT]
    assert "music" not in counter["create_data"]

    audio_path = tmp_path / "projects" / project.project_id / first.audio_file
    assert audio_path.read_bytes() == AUDIO_BYTES
    metadata = json.loads(audio_path.with_suffix(".json").read_text(encoding="utf-8"))
    assert metadata["status"] == "COMPLETED"
    assert metadata["provider_request_id"] == "job-1"
    assert metadata["provider_duration_seconds"] == 4.5
    assert metadata["speed"] == 0.75
    assert projects.get(project.project_id).status == ProjectStatus.GENERATING_VOICE


def test_changed_speed_regenerates_completed_voiceover(tmp_path, monkeypatch) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    _patch_probe(monkeypatch)

    with _zvukogram_client(counter) as http_client:
        original_settings = _settings().model_copy(update={"zvukogram_speed": 1.0})
        original_service = VoiceoverService(original_settings, projects, http_client)
        original_service.generate_voiceover(project.project_id, 1)

        slower_service = VoiceoverService(_settings(), projects, http_client)
        result = slower_service.generate_voiceover(project.project_id, 1)

    assert result.status == "COMPLETED"
    assert counter["create"] == 2
    assert counter["result"] == 2
    assert counter["download"] == 2
    assert counter["create_data"]["speed"] == ["0.75"]


def test_saved_job_resumes_without_new_paid_submission(tmp_path, monkeypatch) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    _patch_probe(monkeypatch)
    audio_dir = (
        tmp_path
        / "projects"
        / project.project_id
        / "audio"
        / "script_v001"
    )
    audio_dir.mkdir(parents=True)
    now = datetime.now(timezone.utc).isoformat()
    (audio_dir / "shot_001.json").write_text(
        json.dumps(
            {
                "project_id": project.project_id,
                "script_version": 1,
                "shot_number": 1,
                "status": "GENERATING",
                "source_text": SOURCE_TEXT,
                "voice": "Мартын",
                "speed": 0.75,
                "provider": "zvukogram",
                "provider_request_id": "saved-job",
                "format": "mp3",
                "created_at": now,
                "updated_at": now,
            }
        ),
        encoding="utf-8",
    )

    with _zvukogram_client(counter) as http_client:
        service = VoiceoverService(_settings(), projects, http_client)
        result = service.generate_voiceover(project.project_id, 1)

    assert result.status == "COMPLETED"
    assert result.provider_request_id == "saved-job"
    assert counter.get("create", 0) == 0
    assert counter["result"] == 1
    assert counter["download"] == 1


def test_voiceover_endpoint_returns_saved_result(
    client: TestClient,
    tmp_path,
    monkeypatch,
) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    _patch_probe(monkeypatch)

    with _zvukogram_client(counter) as http_client:
        service = VoiceoverService(_settings(), projects, http_client)
        app.dependency_overrides[get_voiceover_service] = lambda: service
        try:
            response = client.post(
                f"/api/v1/projects/{project.project_id}/shots/1/voiceover"
            )
        finally:
            app.dependency_overrides.pop(get_voiceover_service, None)

    assert response.status_code == 200
    result = response.json()
    assert result["shot_number"] == 1
    assert result["status"] == "COMPLETED"
    assert result["audio_file"] == "audio/script_v001/shot_001.mp3"
    assert result["duration_seconds"] == 4.25
