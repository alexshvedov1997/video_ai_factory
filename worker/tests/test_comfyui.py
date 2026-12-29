from datetime import datetime, timezone
import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from app.config import Settings
from app.models.project import ProjectCreate, ProjectStatus
from app.models.script import GeneratedScript, ScriptShot
from app.services.comfyui_service import ComfyUIImageService, ImageGenerationError
from app.services.image_quality_service import ImageQualityVerdict
from app.services.image_service import ImagePromptService
from app.services.project_service import ProjectService


def _settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        openrouter_api_key="test-key",
        image_qc_enabled=False,
        comfyui_output_dir=tmp_path / "comfy-output",
        comfyui_poll_interval_seconds=0,
    )


def _approved_project(tmp_path) -> tuple[ProjectService, object]:
    projects = ProjectService(tmp_path)
    project = projects.create(
        ProjectCreate(topic="История о ночном маяке", target_duration_seconds=15)
    )
    project.duration_text = "15 секунд"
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
            )
        ],
    )
    scripts_dir = tmp_path / "projects" / project.project_id / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "script_v001.json").write_text(
        script.model_dump_json(indent=2), encoding="utf-8"
    )
    style_dir = tmp_path / "library" / "styles" / "style_test"
    style_dir.mkdir(parents=True)
    Image.new("RGB", (32, 32), "navy").save(style_dir / "original.png")
    return projects, project


def _openrouter_client(counter: dict) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        counter["openrouter"] = counter.get("openrouter", 0) + 1
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "image_prompt": "Cinematic lighthouse at night, 16:9",
                                    "negative_prompt": "close-up of hands, duplicate lighthouse",
                                    "requires_character_reference": counter.get(
                                        "requires_character_reference", True
                                    ),
                                }
                            )
                        }
                    }
                ]
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def _comfyui_client(counter: dict, failure: dict, tmp_path) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/upload/image":
            counter["upload"] = counter.get("upload", 0) + 1
            if counter.get("art_only"):
                name = "art-style.png"
            else:
                name = "character.png" if counter["upload"] % 2 else "art-style.png"
            return httpx.Response(200, json={"name": name})
        if request.url.path == "/prompt":
            counter["prompt"] = counter.get("prompt", 0) + 1
            if failure.get("enabled"):
                return httpx.Response(500, text="Test ComfyUI failure")
            workflow = request.content and json.loads(request.content)["prompt"]
            text = workflow["4"]["inputs"]["text"]
            if counter.get("art_only"):
                assert "Image 1: only the drawing style" in text
                assert "Do not copy its subject, composition, people or characters" in text
                assert "loose character reference" not in text
            else:
                assert "reference images according to their distinct roles" in text
                assert "Image 1: a loose character reference" in text
                assert "rather than an exact copy" in text
                assert "Image 2: only the drawing style" in text
            assert "One main subject" in text
            assert "one static, readable action" in text
            assert "full character design" in text
            assert "rich environmental detail" in text
            assert workflow["5"]["inputs"]["text"] == ""
            assert workflow["101"]["class_type"] == "ImageScaleToTotalPixels"
            assert workflow["103"]["inputs"] == {
                "conditioning": ["4", 0],
                "latent": ["102", 0],
            }
            assert workflow["104"]["inputs"] == {
                "conditioning": ["5", 0],
                "latent": ["102", 0],
            }
            if counter.get("art_only"):
                assert workflow["100"]["inputs"]["image"] == "art-style.png"
                assert "110" not in workflow
                assert workflow["101"]["inputs"]["megapixels"] == 1.0
                assert workflow["15"]["inputs"]["positive"] == ["103", 0]
                assert workflow["15"]["inputs"]["negative"] == ["104", 0]
            else:
                assert workflow["100"]["inputs"]["image"] == "character.png"
                assert workflow["110"]["inputs"]["image"] == "art-style.png"
                assert workflow["101"]["inputs"]["megapixels"] == 0.5
                assert workflow["111"]["class_type"] == "ImageScaleToTotalPixels"
                assert workflow["111"]["inputs"]["megapixels"] == 1.0
                assert workflow["113"]["inputs"] == {
                    "conditioning": ["103", 0],
                    "latent": ["112", 0],
                }
                assert workflow["114"]["inputs"] == {
                    "conditioning": ["104", 0],
                    "latent": ["112", 0],
                }
                assert workflow["15"]["inputs"]["positive"] == ["113", 0]
                assert workflow["15"]["inputs"]["negative"] == ["114", 0]
            assert workflow["15"]["inputs"]["cfg"] == 1.0
            assert workflow["12"]["class_type"] == "Flux2Scheduler"
            assert workflow["16"]["class_type"] == "SamplerCustomAdvanced"
            assert workflow["17"]["class_type"] == "VAEDecode"
            assert workflow["18"]["class_type"] == "SaveImage"
            assert "19" not in workflow
            counter.setdefault("steps", []).append(workflow["12"]["inputs"]["steps"])
            counter.setdefault("noise_seeds", []).append(
                workflow["14"]["inputs"]["noise_seed"]
            )
            counter.setdefault("prompt_texts", []).append(text)
            counter.setdefault("sizes", []).append(
                (workflow["11"]["inputs"]["width"], workflow["11"]["inputs"]["height"])
            )
            prefix = Path(workflow["18"]["inputs"]["filename_prefix"])
            output_path = (
                tmp_path / "comfy-output" / prefix.parent / f"{prefix.name}_00001_.png"
            )
            output_path.parent.mkdir(parents=True, exist_ok=True)
            color = ("blue", "green", "red")[(counter["prompt"] - 1) % 3]
            Image.new("RGB", (64, 36), color).save(output_path)
            counter["output_path"] = output_path
            counter["subfolder"] = str(prefix.parent)
            return httpx.Response(200, json={"prompt_id": "test-prompt"})
        if request.url.path == "/history/test-prompt":
            output_path = counter["output_path"]
            return httpx.Response(
                200,
                json={
                    "test-prompt": {
                        "status": {"status_str": "success", "completed": True},
                        "outputs": {
                            "18": {
                                "images": [
                                    {
                                        "filename": output_path.name,
                                        "subfolder": counter["subfolder"],
                                        "type": "output",
                                    }
                                ]
                            }
                        },
                    }
                },
            )
        return httpx.Response(404, text="Unknown test endpoint")

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_generate_shot_image_and_skip_completed(tmp_path) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    failure = {"enabled": False}

    with _openrouter_client(counter) as openrouter, _comfyui_client(
        counter, failure, tmp_path
    ) as comfyui:
        prompt_service = ImagePromptService(_settings(tmp_path), projects, openrouter)
        service = ComfyUIImageService(
            _settings(tmp_path), projects, prompt_service, comfyui
        )
        first = service.generate_image(project.project_id, 1)
        second = service.generate_image(project.project_id, 1)

    assert first.status == "COMPLETED"
    assert second.image_file == first.image_file
    assert counter == {
        "openrouter": 1,
        "upload": 2,
        "prompt": 1,
        "steps": [4],
        "noise_seeds": counter["noise_seeds"],
        "prompt_texts": counter["prompt_texts"],
        "sizes": [(1360, 768)],
        "output_path": counter["output_path"],
        "subfolder": counter["subfolder"],
    }
    image_path = tmp_path / "projects" / project.project_id / first.image_file
    assert image_path.is_file()
    metadata = json.loads(
        (image_path.parent / "shot_001.json").read_text(encoding="utf-8")
    )
    assert metadata["status"] == "COMPLETED"
    assert metadata["image_prompt"] == "Cinematic lighthouse at night, 16:9"
    assert metadata["negative_prompt"] == "close-up of hands, duplicate lighthouse"
    assert metadata["requested_width"] == 1360
    assert metadata["requested_height"] == 768
    assert metadata["content_steps"] == 4
    assert metadata["cfg"] == 1.0
    assert metadata["generation_model"] == "flux-2-klein-4b-fp8.safetensors"
    assert metadata["vae_model"] == "full_encoder_small_decoder.safetensors"
    assert metadata["reference_megapixels"] == 1.0
    assert metadata["character_reference_mode"] == "loose"
    assert metadata["character_reference_megapixels"] == 0.5
    assert metadata["character_reference_used"] is True
    assert metadata["composition_profile"] == "single_pass_cinematic_composition_v4"
    assert metadata["style_pipeline"] == "klein_distilled_selective_reference_v3"
    assert metadata["image_prompt_model"] == "anthropic/claude-sonnet-5.5"
    assert metadata["image_prompt_profile"] == "selective_reference_scene_prompt_v6"


def test_scene_without_character_uses_only_art_reference(tmp_path) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {"requires_character_reference": False, "art_only": True}

    with _openrouter_client(counter) as openrouter, _comfyui_client(
        counter, {}, tmp_path
    ) as comfyui:
        settings = _settings(tmp_path)
        prompt_service = ImagePromptService(settings, projects, openrouter)
        service = ComfyUIImageService(settings, projects, prompt_service, comfyui)
        result = service.generate_image(project.project_id, 1)
        cached = service.generate_image(project.project_id, 1)

    assert cached.image_file == result.image_file
    assert counter["upload"] == 1
    assert counter["prompt"] == 1
    metadata = _shot_metadata(tmp_path, project.project_id)
    assert metadata["requires_character_reference"] is False
    assert metadata["character_reference_used"] is False
    assert metadata["candidate_files"] == [
        "images/script_v001/shot_001.attempt_01.png"
    ]


def test_changed_image_settings_regenerate_completed_image(tmp_path) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    failure = {"enabled": False}

    with _openrouter_client(counter) as openrouter, _comfyui_client(
        counter, failure, tmp_path
    ) as comfyui:
        settings = _settings(tmp_path)
        prompt_service = ImagePromptService(settings, projects, openrouter)
        service = ComfyUIImageService(settings, projects, prompt_service, comfyui)
        service.generate_image(project.project_id, 1)

        faster_settings = settings.model_copy(
            update={
                "comfyui_width": 640,
                "comfyui_height": 360,
                "comfyui_steps": 2,
            }
        )
        faster_service = ComfyUIImageService(
            faster_settings, projects, prompt_service, comfyui
        )
        result = faster_service.generate_image(project.project_id, 1)

    assert result.status == "COMPLETED"
    assert counter["openrouter"] == 1
    assert counter["upload"] == 4
    assert counter["prompt"] == 2
    assert counter["steps"] == [4, 2]
    assert counter["sizes"] == [
        (1360, 768),
        (640, 360),
    ]


def test_failed_comfyui_retry_reuses_saved_prompt(tmp_path) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    failure = {"enabled": True}

    with _openrouter_client(counter) as openrouter, _comfyui_client(
        counter, failure, tmp_path
    ) as comfyui:
        prompt_service = ImagePromptService(_settings(tmp_path), projects, openrouter)
        service = ComfyUIImageService(
            _settings(tmp_path), projects, prompt_service, comfyui
        )
        with pytest.raises(ImageGenerationError):
            service.generate_image(project.project_id, 1)

        metadata_path = (
            tmp_path
            / "projects"
            / project.project_id
            / "images"
            / "script_v001"
            / "shot_001.json"
        )
        failed = json.loads(metadata_path.read_text(encoding="utf-8"))
        assert failed["status"] == "FAILED"
        assert failed["image_prompt"]

        failure["enabled"] = False
        result = service.generate_image(project.project_id, 1)

    assert result.status == "COMPLETED"
    assert counter["openrouter"] == 1
    assert counter["prompt"] == 2



class _FakeQualityService:
    def __init__(self, verdicts=None, error: Exception | None = None) -> None:
        self.verdicts = list(verdicts or [])
        self.error = error
        self.describe_calls = 0
        self.inspect_calls = 0

    def describe_style(self, reference_path) -> str:
        self.describe_calls += 1
        return "Hand-drawn ink illustration with visible contours and watercolor shading."

    def inspect(self, image_path, reference_path, scene_description: str):
        index = self.inspect_calls
        self.inspect_calls += 1
        if self.error is not None:
            raise self.error
        return self.verdicts[min(index, len(self.verdicts) - 1)]


def _qc_settings(tmp_path) -> Settings:
    return _settings(tmp_path).model_copy(update={"image_qc_enabled": True})


def _shot_metadata(tmp_path, project_id: str) -> dict:
    path = (
        tmp_path
        / "projects"
        / project_id
        / "images"
        / "script_v001"
        / "shot_001.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))


def test_image_qc_stops_on_first_passed_candidate(tmp_path) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    quality = _FakeQualityService(
        [
            ImageQualityVerdict(passed=True, quality_score=80, style_match=True),
            ImageQualityVerdict(passed=True, quality_score=95, style_match=True),
            ImageQualityVerdict(passed=True, quality_score=88, style_match=True),
        ]
    )
    settings = _qc_settings(tmp_path)

    with _openrouter_client(counter) as openrouter, _comfyui_client(
        counter, {}, tmp_path
    ) as comfyui:
        prompt_service = ImagePromptService(settings, projects, openrouter)
        service = ComfyUIImageService(
            settings, projects, prompt_service, comfyui, quality_service=quality
        )
        service.generate_image(project.project_id, 1)
        service.generate_image(project.project_id, 1)

    metadata = _shot_metadata(tmp_path, project.project_id)
    assert counter["prompt"] == 1
    assert quality.describe_calls == 1
    assert quality.inspect_calls == 1
    assert len(counter["noise_seeds"]) == 1
    assert all("Hand-drawn ink illustration" in text for text in counter["prompt_texts"])
    assert metadata["quality_control"]["status"] == "PASSED"
    assert metadata["quality_control"]["selection"] == "first_passed"
    assert metadata["generation_attempts"] == 1
    assert metadata["selected_attempt"] == 1
    assert len(metadata["candidate_files"]) == 1
    assert [item["selected"] for item in metadata["quality_control"]["history"]] == [True]
    image_path = tmp_path / "projects" / project.project_id / metadata["image_file"]
    with Image.open(image_path) as selected_image:
        assert selected_image.getpixel((0, 0)) == (0, 0, 255)


def test_image_qc_applies_correction_and_stops_after_successful_retry(tmp_path) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    quality = _FakeQualityService(
        [
            ImageQualityVerdict(
                passed=False,
                quality_score=30,
                severe_defects=["extra fingers"],
                style_match=True,
                correction="Draw one anatomically correct hand with five fingers.",
            ),
            ImageQualityVerdict(passed=True, quality_score=92, style_match=True),
        ]
    )
    settings = _qc_settings(tmp_path)

    with _openrouter_client(counter) as openrouter, _comfyui_client(
        counter, {}, tmp_path
    ) as comfyui:
        prompt_service = ImagePromptService(settings, projects, openrouter)
        service = ComfyUIImageService(
            settings, projects, prompt_service, comfyui, quality_service=quality
        )
        result = service.generate_image(project.project_id, 1)

    metadata = _shot_metadata(tmp_path, project.project_id)
    assert result.status == "COMPLETED"
    assert counter["prompt"] == 2
    assert quality.inspect_calls == 2
    assert len(counter["noise_seeds"]) == 2
    assert len(set(counter["noise_seeds"])) == 2
    assert "anatomically correct hand" not in counter["prompt_texts"][0]
    assert "anatomically correct hand" in counter["prompt_texts"][1]
    assert metadata["quality_control"]["status"] == "PASSED"
    assert metadata["quality_control"]["selection"] == "first_passed"
    assert metadata["selected_attempt"] == 2
    assert len(metadata["quality_control"]["history"]) == 2


def test_image_qc_selects_best_failed_candidate_and_caches_result(tmp_path) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    failed_verdict = ImageQualityVerdict(
        passed=False,
        severe_defects=[],
        style_match=False,
        style_issues=["Photorealistic instead of hand-drawn."],
        correction="Use hand-drawn contours and flat watercolor shading.",
    )
    quality = _FakeQualityService(
        [
            failed_verdict.model_copy(update={"quality_score": 25}),
            failed_verdict.model_copy(update={"quality_score": 70}),
            failed_verdict.model_copy(update={"quality_score": 45}),
            failed_verdict.model_copy(update={"quality_score": 60}),
        ]
    )
    settings = _qc_settings(tmp_path)

    with _openrouter_client(counter) as openrouter, _comfyui_client(
        counter, {}, tmp_path
    ) as comfyui:
        prompt_service = ImagePromptService(settings, projects, openrouter)
        service = ComfyUIImageService(
            settings, projects, prompt_service, comfyui, quality_service=quality
        )
        first = service.generate_image(project.project_id, 1)
        second = service.generate_image(project.project_id, 1)

    metadata = _shot_metadata(tmp_path, project.project_id)
    assert first.image_file == second.image_file
    assert counter["prompt"] == 4
    assert quality.inspect_calls == 4
    assert metadata["quality_control"]["status"] == "REVIEW_REQUIRED"
    assert metadata["quality_control"]["attempts"] == 4
    assert metadata["quality_control"]["max_retries"] == 3
    assert metadata["selected_attempt"] == 2
    image_path = tmp_path / "projects" / project.project_id / metadata["image_file"]
    with Image.open(image_path) as selected_image:
        assert selected_image.getpixel((0, 0)) == (0, 128, 0)


def test_image_qc_outage_keeps_generated_frame(tmp_path) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    quality = _FakeQualityService(error=RuntimeError("Vision service unavailable"))
    settings = _qc_settings(tmp_path)

    with _openrouter_client(counter) as openrouter, _comfyui_client(
        counter, {}, tmp_path
    ) as comfyui:
        prompt_service = ImagePromptService(settings, projects, openrouter)
        service = ComfyUIImageService(
            settings, projects, prompt_service, comfyui, quality_service=quality
        )
        result = service.generate_image(project.project_id, 1)
        cached = service.generate_image(project.project_id, 1)

    metadata = _shot_metadata(tmp_path, project.project_id)
    assert result.status == "COMPLETED"
    assert cached.image_file == result.image_file
    assert counter["prompt"] == 1
    assert metadata["quality_control"]["status"] == "UNAVAILABLE"
    assert "keeping the generated frame" in metadata["warnings"][0]
    assert (tmp_path / "projects" / project.project_id / result.image_file).is_file()


def test_changed_vision_model_regenerates_and_rechecks_completed_image(tmp_path) -> None:
    projects, project = _approved_project(tmp_path)
    counter = {}
    quality = _FakeQualityService(
        [ImageQualityVerdict(passed=True, style_match=True)]
    )
    settings = _qc_settings(tmp_path)

    with _openrouter_client(counter) as openrouter, _comfyui_client(
        counter, {}, tmp_path
    ) as comfyui:
        prompt_service = ImagePromptService(settings, projects, openrouter)
        service = ComfyUIImageService(
            settings, projects, prompt_service, comfyui, quality_service=quality
        )
        service.generate_image(project.project_id, 1)

        changed_settings = settings.model_copy(
            update={"openrouter_vision_model": "test/new-vision-model"}
        )
        changed_service = ComfyUIImageService(
            changed_settings,
            projects,
            prompt_service,
            comfyui,
            quality_service=quality,
        )
        changed_service.generate_image(project.project_id, 1)

    metadata = _shot_metadata(tmp_path, project.project_id)
    assert counter["openrouter"] == 1
    assert counter["prompt"] == 2
    assert quality.describe_calls == 2
    assert quality.inspect_calls == 2
    assert metadata["quality_control_model"] == "test/new-vision-model"
    assert metadata["quality_control_profile"] == "openrouter_vision_qc_v3"
    assert metadata["quality_control"]["status"] == "PASSED"
    assert metadata["quality_control"]["selection"] == "first_passed"
    assert metadata["generation_attempts"] == 1
