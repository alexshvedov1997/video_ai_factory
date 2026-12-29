from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import threading
import time

import httpx

from app.config import Settings
from app.models.project import Project, ProjectStatus
from app.models.script import GeneratedScript, ScriptShot
from app.models.voiceover import GeneratedVoiceoverResult, VoiceoverStatus
from app.services.project_service import InvalidProjectState, ProjectService
from app.services.zvukogram_adapter import ZvukogramAdapter


class InvalidVoiceover(ValueError):
    pass


class VoiceoverGenerationError(RuntimeError):
    pass


class VoiceoverJobFailed(VoiceoverGenerationError):
    pass


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(project_id: str, shot_number: int) -> threading.Lock:
    key = f"{project_id}:{shot_number}"
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


class VoiceoverService:
    def __init__(
        self,
        settings: Settings,
        project_service: ProjectService,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.projects = project_service
        self.adapter = ZvukogramAdapter(settings, client)

    def generate_voiceover(
        self,
        project_id: str,
        shot_number: int,
    ) -> GeneratedVoiceoverResult:
        with _lock_for(project_id, shot_number):
            return self._generate_voiceover(project_id, shot_number)

    def _generate_voiceover(
        self,
        project_id: str,
        shot_number: int,
    ) -> GeneratedVoiceoverResult:
        project = self.projects.get(project_id)
        allowed_statuses = {
            ProjectStatus.GENERATING_IMAGES,
            ProjectStatus.IMAGES_READY,
            ProjectStatus.GENERATING_VOICE,
        }
        if project.status not in allowed_statuses:
            raise InvalidProjectState(
                "Expected status GENERATING_IMAGES, IMAGES_READY or GENERATING_VOICE, "
                f"got {project.status}"
            )
        script = self._load_approved_script(project)
        shot = next((item for item in script.shots if item.shot_number == shot_number), None)
        if shot is None:
            raise InvalidVoiceover(f"Shot {shot_number} does not exist in the approved script.")
        source_text = self._source_text(shot)
        voice = self.settings.zvukogram_voice.strip()
        speed = self.settings.zvukogram_speed

        audio_dir = self._project_dir(project) / "audio" / f"script_v{script.script_version:03d}"
        audio_dir.mkdir(parents=True, exist_ok=True)
        audio_path = audio_dir / f"shot_{shot_number:03d}.mp3"
        metadata_path = audio_dir / f"shot_{shot_number:03d}.json"
        metadata = self._read_metadata(metadata_path)

        completed = self._completed_result(metadata, source_text, voice, speed, project)
        if completed is not None:
            return completed

        now = datetime.now(timezone.utc).isoformat()
        can_resume = bool(
            metadata
            and metadata.get("provider_request_id")
            and metadata.get("source_text") == source_text
            and metadata.get("voice") == voice
            and metadata.get("speed") == speed
            and metadata.get("status")
            in {VoiceoverStatus.GENERATING.value, VoiceoverStatus.COMPLETED.value}
        )
        if can_resume:
            metadata["status"] = VoiceoverStatus.GENERATING.value
            metadata["updated_at"] = now
            metadata.pop("error", None)
        else:
            metadata = {
                "project_id": project.project_id,
                "script_version": script.script_version,
                "shot_number": shot_number,
                "status": VoiceoverStatus.SUBMITTING.value,
                "source_text": source_text,
                "voice": voice,
                "speed": speed,
                "provider": "zvukogram",
                "format": "mp3",
                "created_at": now,
                "updated_at": now,
            }
        self._write_metadata(metadata_path, metadata)

        project.status = ProjectStatus.GENERATING_VOICE
        self.projects.save(project)
        temporary_path = audio_dir / f"shot_{shot_number:03d}.tmp.mp3"
        try:
            if not can_resume:
                job = self.adapter.create_job(source_text)
                metadata["provider_request_id"] = str(job["id"])
                metadata["status"] = VoiceoverStatus.GENERATING.value
                metadata["updated_at"] = datetime.now(timezone.utc).isoformat()
                self._write_metadata(metadata_path, metadata)

            job_id = metadata["provider_request_id"]
            result = self._wait_for_result(job_id)
            download_url = str(result.get("file") or "").strip()
            if not download_url:
                raise VoiceoverGenerationError("Zvukogram completed without an audio URL.")
            temporary_path.write_bytes(self.adapter.download(download_url))
            duration_seconds = self._probe_duration(temporary_path)
            temporary_path.replace(audio_path)
        except Exception as error:
            temporary_path.unlink(missing_ok=True)
            if (
                isinstance(error, VoiceoverJobFailed)
                or not metadata.get("provider_request_id")
            ):
                metadata["status"] = VoiceoverStatus.FAILED.value
            else:
                # Keep the job resumable. A retry polls the same job instead of
                # submitting another paid request.
                metadata["status"] = VoiceoverStatus.GENERATING.value
            metadata["error"] = str(error)[:1_000]
            metadata["updated_at"] = datetime.now(timezone.utc).isoformat()
            self._write_metadata(metadata_path, metadata)
            if isinstance(error, VoiceoverGenerationError):
                raise
            raise VoiceoverGenerationError(f"Voiceover generation failed: {error}") from error

        now = datetime.now(timezone.utc).isoformat()
        metadata.update(
            {
                "status": VoiceoverStatus.COMPLETED.value,
                "audio_file": str(audio_path.relative_to(self._project_dir(project))),
                "duration_seconds": duration_seconds,
                "provider_duration_seconds": self._optional_float(result.get("duration")),
                "cost": self._optional_float(result.get("cost")),
                "updated_at": now,
            }
        )
        metadata.pop("error", None)
        self._write_metadata(metadata_path, metadata)
        return GeneratedVoiceoverResult.model_validate(metadata)

    def _wait_for_result(self, job_id: str) -> dict:
        deadline = time.monotonic() + self.settings.zvukogram_generation_timeout_seconds
        while time.monotonic() < deadline:
            result = self.adapter.get_result(job_id)
            status = str(result.get("status"))
            if status == "1":
                return result
            if status == "-1":
                message = str(result.get("error") or "Unknown Zvukogram error.")
                raise VoiceoverJobFailed(f"Zvukogram job failed: {message[:500]}")
            time.sleep(self.settings.zvukogram_poll_interval_seconds)
        raise VoiceoverGenerationError(
            "Zvukogram generation timed out; retry to resume the saved job."
        )

    def _completed_result(
        self,
        metadata: dict | None,
        source_text: str,
        voice: str,
        speed: float,
        project: Project,
    ) -> GeneratedVoiceoverResult | None:
        if (
            not metadata
            or metadata.get("status") != VoiceoverStatus.COMPLETED.value
            or metadata.get("source_text") != source_text
            or metadata.get("voice") != voice
            or metadata.get("speed") != speed
        ):
            return None
        audio_file = metadata.get("audio_file")
        if not audio_file or not (self._project_dir(project) / audio_file).is_file():
            return None
        return GeneratedVoiceoverResult.model_validate(metadata)

    def _load_approved_script(self, project: Project) -> GeneratedScript:
        if project.approved_script_version is None:
            raise InvalidProjectState("There is no approved script version.")
        path = (
            self._project_dir(project)
            / "scripts"
            / f"script_v{project.approved_script_version:03d}.json"
        )
        if not path.is_file():
            raise FileNotFoundError(str(path))
        return GeneratedScript.model_validate_json(path.read_text(encoding="utf-8"))

    @staticmethod
    def _source_text(shot: ScriptShot) -> str:
        parts = [shot.voiceover.strip()]
        parts.extend(line.text.strip() for line in shot.dialogue)
        text = "\n\n".join(part for part in parts if part)
        if not text:
            raise InvalidVoiceover(f"Shot {shot.shot_number} has no text to narrate.")
        return text

    @staticmethod
    def _probe_duration(path: Path) -> float:
        try:
            result = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration:stream=codec_type",
                    "-of",
                    "json",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            payload = json.loads(result.stdout) if result.returncode == 0 else {}
            has_audio = any(
                stream.get("codec_type") == "audio"
                for stream in payload.get("streams", [])
            )
            duration = float(payload.get("format", {}).get("duration", 0))
            if not has_audio or duration <= 0:
                raise ValueError("No readable audio stream or duration.")
            return duration
        except (OSError, subprocess.TimeoutExpired, ValueError, TypeError) as error:
            raise VoiceoverGenerationError(
                "Unable to validate generated audio with ffprobe."
            ) from error

    def _project_dir(self, project: Project) -> Path:
        return self.projects.projects_dir / project.project_id

    @staticmethod
    def _optional_float(value: object) -> float | None:
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _read_metadata(path: Path) -> dict | None:
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _write_metadata(path: Path, metadata: dict) -> None:
        temporary_path = path.with_name(f"{path.name}.tmp")
        temporary_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        temporary_path.replace(path)
