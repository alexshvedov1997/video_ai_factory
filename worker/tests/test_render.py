from array import array
from datetime import datetime, timezone
import json
import math
from types import SimpleNamespace
import wave

from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import app
from app.models.project import ProjectCreate, ProjectStatus
from app.models.script import GeneratedScript, ScriptShot
from app.routes.render import get_render_service
from app.services.project_service import ProjectService
from app.services.render_service import RenderService


def _write_wav(path, frequency: int, duration_seconds: float = 0.3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sample_rate = 24_000
    samples = array(
        "h",
        (
            int(8_000 * math.sin(2 * math.pi * frequency * index / sample_rate))
            for index in range(round(sample_rate * duration_seconds))
        ),
    )
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(sample_rate)
        audio.writeframes(samples.tobytes())


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        render_width=320,
        render_height=180,
        render_fps=10,
        render_music_volume=0.1,
        render_shot_padding_seconds=0.1,
        render_ffmpeg_timeout_seconds=60,
    )


def _ready_project(tmp_path) -> tuple[ProjectService, object]:
    projects = ProjectService(tmp_path)
    project = projects.create(
        ProjectCreate(topic="Проверка монтажа", target_duration_seconds=1)
    )
    project.latest_script_version = 1
    project.approved_script_version = 1
    project.music_asset_id = "music_test"
    project.status = ProjectStatus.GENERATING_IMAGES
    project = projects.save(project)
    project_dir = tmp_path / "projects" / project.project_id

    script = GeneratedScript(
        project_id=project.project_id,
        status=ProjectStatus.AWAITING_SCRIPT_APPROVAL,
        script_version=1,
        target_duration_seconds=1,
        model="test-model",
        created_at=datetime.now(timezone.utc),
        title="Короткий тест",
        synopsis="Проверка локального монтажа.",
        shots=[
            ScriptShot(
                shot_number=1,
                duration_seconds=1,
                visual_description="Синий кадр.",
                voiceover="Первый кадр.",
            ),
            ScriptShot(
                shot_number=2,
                duration_seconds=1,
                visual_description="Красный кадр.",
                voiceover="Второй кадр.",
            ),
        ],
    )
    scripts_dir = project_dir / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "script_v001.json").write_text(
        script.model_dump_json(indent=2), encoding="utf-8"
    )

    for shot_number, color in ((1, "navy"), (2, "maroon")):
        relative_image = f"images/script_v001/shot_{shot_number:03d}.png"
        image_path = project_dir / relative_image
        image_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (96, 54), color).save(image_path)
        (image_path.parent / f"shot_{shot_number:03d}.json").write_text(
            json.dumps({"status": "COMPLETED", "image_file": relative_image}),
            encoding="utf-8",
        )
        _write_wav(
            project_dir / "audio" / "script_v001" / f"shot_{shot_number:03d}.wav",
            frequency=300 + shot_number * 100,
        )

    _write_wav(
        tmp_path / "library" / "music" / "music_test" / "original.wav",
        frequency=120,
        duration_seconds=0.2,
    )
    return projects, project


class _FakeVoiceoverService:
    def __init__(self):
        self.calls = []

    def generate_voiceover(self, project_id: str, shot_number: int):
        self.calls.append((project_id, shot_number))
        return SimpleNamespace(
            audio_file=f"audio/script_v001/shot_{shot_number:03d}.wav",
            duration_seconds=0.3,
            source_text=f"Кадр {shot_number}.",
        )


def test_render_video_with_real_ffmpeg_and_cached_binary_response(
    client: TestClient,
    tmp_path,
) -> None:
    projects, project = _ready_project(tmp_path)
    voiceovers = _FakeVoiceoverService()
    service = RenderService(_settings(), projects, voiceovers)

    first = service.render(project.project_id)
    second = service.render(project.project_id)

    assert first.video_path.is_file()
    assert first.subtitles_path.is_file()
    assert first.duration_seconds >= 0.75
    assert second.video_path == first.video_path
    assert len(voiceovers.calls) == 2
    assert "Кадр 1." in first.subtitles_path.read_text(encoding="utf-8")
    assert "Кадр 2." in first.subtitles_path.read_text(encoding="utf-8")
    assert projects.get(project.project_id).status == ProjectStatus.COMPLETED

    app.dependency_overrides[get_render_service] = lambda: service
    try:
        response = client.post(f"/api/v1/projects/{project.project_id}/render")
    finally:
        app.dependency_overrides.pop(get_render_service, None)

    assert response.status_code == 200
    assert response.headers["content-type"] == "video/mp4"
    assert response.content == first.video_path.read_bytes()
    assert len(voiceovers.calls) == 2



def test_music_filter_removes_source_leading_silence(tmp_path) -> None:
    projects, _ = _ready_project(tmp_path)
    service = RenderService(_settings(), projects, _FakeVoiceoverService())

    audio_filter = service._audio_filter(10.0)

    assert "silenceremove=start_periods=1:start_threshold=-45dB" in audio_filter
    assert "afade=t=in:st=0:d=0.1" in audio_filter
    assert "afade=t=in:st=0:d=1," not in audio_filter


def test_old_audio_mix_cache_is_regenerated(tmp_path) -> None:
    projects, project = _ready_project(tmp_path)
    voiceovers = _FakeVoiceoverService()
    service = RenderService(_settings(), projects, voiceovers)
    service.render(project.project_id)
    metadata_path = (
        tmp_path
        / "projects"
        / project.project_id
        / "output"
        / "script_v001"
        / "render.json"
    )
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert metadata["audio_mix_profile"] == "music_from_start_v1"
    metadata.pop("audio_mix_profile")
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    service.render(project.project_id)

    regenerated = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert regenerated["audio_mix_profile"] == "music_from_start_v1"
    assert len(voiceovers.calls) == 4
