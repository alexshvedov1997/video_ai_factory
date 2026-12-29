from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import tempfile
import threading

from app.config import Settings
from app.models.project import Project, ProjectStatus
from app.models.render import RenderedVideoResult
from app.models.script import GeneratedScript
from app.services.project_service import InvalidProjectState, ProjectService
from app.services.voiceover_service import VoiceoverService


class InvalidRender(ValueError):
    pass


class RenderError(RuntimeError):
    pass


@dataclass(frozen=True)
class _ShotAsset:
    shot_number: int
    image_path: Path
    audio_path: Path
    voiceover_duration_seconds: float
    duration_seconds: float
    source_text: str


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(project_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(project_id, threading.Lock())


class RenderService:
    def __init__(
        self,
        settings: Settings,
        project_service: ProjectService,
        voiceover_service: VoiceoverService,
    ) -> None:
        self.settings = settings
        self.projects = project_service
        self.voiceovers = voiceover_service

    def render(self, project_id: str) -> RenderedVideoResult:
        with _lock_for(project_id):
            return self._render(project_id)

    def _render(self, project_id: str) -> RenderedVideoResult:
        project = self.projects.get(project_id)
        allowed_statuses = {
            ProjectStatus.GENERATING_IMAGES,
            ProjectStatus.IMAGES_READY,
            ProjectStatus.GENERATING_VOICE,
            ProjectStatus.RENDERING,
            ProjectStatus.FAILED,
            ProjectStatus.COMPLETED,
        }
        if project.status not in allowed_statuses:
            raise InvalidProjectState(f"Project cannot be rendered from {project.status}")
        script = self._load_approved_script(project)
        output_dir = self._project_dir(project) / "output" / f"script_v{script.script_version:03d}"
        output_dir.mkdir(parents=True, exist_ok=True)
        metadata_path = output_dir / "render.json"

        cached = self._completed_result(project, metadata_path, script.script_version)
        if cached is not None:
            return cached

        try:
            music_path = self._music_path(project)
            images = {
                shot.shot_number: self._completed_image(project, script.script_version, shot.shot_number)
                for shot in script.shots
            }

            # VoiceoverService accepts this state and reuses every completed MP3.
            project.status = ProjectStatus.GENERATING_VOICE
            self.projects.save(project)
            assets = []
            for shot in script.shots:
                voiceover = self.voiceovers.generate_voiceover(
                    project.project_id,
                    shot.shot_number,
                )
                audio_path = self._project_dir(project) / voiceover.audio_file
                if not audio_path.is_file():
                    raise RenderError(f"Voiceover audio is missing for shot {shot.shot_number}.")
                assets.append(
                    _ShotAsset(
                        shot_number=shot.shot_number,
                        image_path=images[shot.shot_number],
                        audio_path=audio_path,
                        voiceover_duration_seconds=voiceover.duration_seconds,
                        duration_seconds=(
                            voiceover.duration_seconds
                            + self.settings.render_shot_padding_seconds
                        ),
                        source_text=voiceover.source_text,
                    )
                )

            project.status = ProjectStatus.RENDERING
            self.projects.save(project)
            video_path = output_dir / "final.mp4"
            self._render_video(assets, music_path, output_dir, video_path)
            duration_seconds = self._probe_video(video_path)

            subtitles_path = output_dir / "subtitles.srt"
            self._write_srt(subtitles_path, assets)
            now = datetime.now(timezone.utc).isoformat()
            metadata = {
                "project_id": project.project_id,
                "script_version": script.script_version,
                "status": "COMPLETED",
                "title": script.title,
                "synopsis": script.synopsis,
                "video_file": str(video_path.relative_to(self._project_dir(project))),
                "subtitles_file": str(subtitles_path.relative_to(self._project_dir(project))),
                "duration_seconds": duration_seconds,
                "music_asset_id": project.music_asset_id,
                "music_volume": self.settings.render_music_volume,
                "audio_mix_profile": "music_from_start_v1",
                "resolution": [self.settings.render_width, self.settings.render_height],
                "fps": self.settings.render_fps,
                "shots": [
                    {
                        "shot_number": asset.shot_number,
                        "duration_seconds": asset.duration_seconds,
                        "voiceover_duration_seconds": asset.voiceover_duration_seconds,
                    }
                    for asset in assets
                ],
                "created_at": now,
                "updated_at": now,
            }
            self._write_metadata(metadata_path, metadata)
            project.status = ProjectStatus.COMPLETED
            self.projects.save(project)
            return self._result(project, metadata)
        except Exception as error:
            project.status = ProjectStatus.FAILED
            self.projects.save(project)
            if isinstance(error, (InvalidProjectState, InvalidRender, RenderError)):
                raise
            raise RenderError(f"Video rendering failed: {error}") from error

    def _render_video(
        self,
        assets: list[_ShotAsset],
        music_path: Path,
        output_dir: Path,
        video_path: Path,
    ) -> None:
        total_duration = sum(asset.duration_seconds for asset in assets)
        temporary_output = output_dir / "final.tmp.mp4"
        temporary_output.unlink(missing_ok=True)
        try:
            with tempfile.TemporaryDirectory(prefix="render_", dir=output_dir) as temp_dir:
                work_dir = Path(temp_dir)
                segments = []
                for asset in assets:
                    segment_path = work_dir / f"shot_{asset.shot_number:03d}.mp4"
                    self._render_segment(asset, segment_path)
                    segments.append(segment_path)

                concat_path = work_dir / "segments.txt"
                concat_path.write_text(
                    "".join(f"file '{segment.as_posix()}'\n" for segment in segments),
                    encoding="utf-8",
                )
                joined_path = work_dir / "joined.mp4"
                self._run_ffmpeg(
                    [
                        "ffmpeg", "-y", "-loglevel", "error",
                        "-f", "concat", "-safe", "0", "-i", str(concat_path),
                        "-c", "copy", str(joined_path),
                    ]
                )

                audio_filter = self._audio_filter(total_duration)
                self._run_ffmpeg(
                    [
                        "ffmpeg", "-y", "-loglevel", "error",
                        "-i", str(joined_path),
                        "-stream_loop", "-1", "-i", str(music_path),
                        "-filter_complex", audio_filter,
                        "-map", "0:v:0", "-map", "[audio]",
                        "-t", f"{total_duration:.3f}",
                        "-c:v", "copy",
                        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                        "-movflags", "+faststart",
                        str(temporary_output),
                    ]
                )
            temporary_output.replace(video_path)
        finally:
            temporary_output.unlink(missing_ok=True)

    def _audio_filter(self, total_duration: float) -> str:
        fade_out_start = max(0.0, total_duration - 2.0)
        return (
            "[0:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            "asplit=2[voice][sidechain];"
            "[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            "silenceremove=start_periods=1:start_threshold=-45dB:"
            "start_silence=0.02,"
            f"volume={self.settings.render_music_volume},"
            "afade=t=in:st=0:d=0.1,"
            f"afade=t=out:st={fade_out_start:.3f}:d=2[music];"
            "[music][sidechain]sidechaincompress="
            "threshold=0.02:ratio=8:attack=20:release=400[ducked];"
            "[voice][ducked]amix=inputs=2:duration=first:"
            "dropout_transition=0:normalize=0,"
            "loudnorm=I=-16:TP=-1.5:LRA=11[audio]"
        )

    def _render_segment(self, asset: _ShotAsset, output_path: Path) -> None:
        width = self.settings.render_width
        height = self.settings.render_height
        fps = self.settings.render_fps
        video_filter = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"zoompan=z='min(zoom+0.0003,1.04)':d=1:s={width}x{height}:fps={fps},"
            "format=yuv420p"
        )
        self._run_ffmpeg(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-loop", "1", "-framerate", str(fps), "-i", str(asset.image_path),
                "-i", str(asset.audio_path),
                "-filter_complex", f"[0:v]{video_filter}[video];[1:a]apad[audio]",
                "-map", "[video]", "-map", "[audio]",
                "-t", f"{asset.duration_seconds:.3f}",
                "-r", str(fps),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                str(output_path),
            ]
        )

    def _run_ffmpeg(self, command: list[str]) -> None:
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.settings.render_ffmpeg_timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RenderError(f"Unable to execute FFmpeg: {error}") from error
        if result.returncode != 0:
            raise RenderError(f"FFmpeg failed: {result.stderr[-2_000:]}")

    @staticmethod
    def _probe_video(path: Path) -> float:
        try:
            result = subprocess.run(
                [
                    "ffprobe", "-v", "error",
                    "-show_entries", "format=duration:stream=codec_type",
                    "-of", "json", str(path),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            payload = json.loads(result.stdout) if result.returncode == 0 else {}
            stream_types = {stream.get("codec_type") for stream in payload.get("streams", [])}
            duration = float(payload.get("format", {}).get("duration", 0))
            if not {"video", "audio"}.issubset(stream_types) or duration <= 0:
                raise ValueError("Missing video/audio stream or duration.")
            return duration
        except (OSError, subprocess.TimeoutExpired, ValueError, TypeError) as error:
            raise RenderError("Unable to validate rendered MP4 with ffprobe.") from error

    def _completed_image(self, project: Project, script_version: int, shot_number: int) -> Path:
        image_dir = self._project_dir(project) / "images" / f"script_v{script_version:03d}"
        metadata_path = image_dir / f"shot_{shot_number:03d}.json"
        if not metadata_path.is_file():
            raise InvalidRender(f"Image metadata is missing for shot {shot_number}.")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        image_file = metadata.get("image_file")
        image_path = self._project_dir(project) / image_file if image_file else None
        if metadata.get("status") != "COMPLETED" or not image_path or not image_path.is_file():
            raise InvalidRender(f"Image is not ready for shot {shot_number}.")
        return image_path

    def _music_path(self, project: Project) -> Path:
        if not project.music_asset_id:
            raise InvalidRender("Background music is not set.")
        music_dir = self.projects.projects_dir.parent / "library" / "music" / project.music_asset_id
        files = sorted(music_dir.glob("original.*"))
        if not files:
            raise FileNotFoundError(str(music_dir))
        return files[0]

    def _completed_result(
        self,
        project: Project,
        metadata_path: Path,
        script_version: int,
    ) -> RenderedVideoResult | None:
        if not metadata_path.is_file():
            return None
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if (
            metadata.get("status") != "COMPLETED"
            or metadata.get("script_version") != script_version
            or metadata.get("music_asset_id") != project.music_asset_id
            or metadata.get("music_volume") != self.settings.render_music_volume
            or metadata.get("audio_mix_profile") != "music_from_start_v1"
        ):
            return None
        video_file = metadata.get("video_file")
        subtitles_file = metadata.get("subtitles_file")
        if not video_file or not subtitles_file:
            return None
        if not (self._project_dir(project) / video_file).is_file():
            return None
        if not (self._project_dir(project) / subtitles_file).is_file():
            return None
        return self._result(project, metadata)

    def _result(self, project: Project, metadata: dict) -> RenderedVideoResult:
        return RenderedVideoResult(
            **metadata,
            video_path=self._project_dir(project) / metadata["video_file"],
            subtitles_path=self._project_dir(project) / metadata["subtitles_file"],
        )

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

    def _project_dir(self, project: Project) -> Path:
        return self.projects.projects_dir / project.project_id

    @staticmethod
    def _write_srt(path: Path, assets: list[_ShotAsset]) -> None:
        blocks = []
        start = 0.0
        for index, asset in enumerate(assets, start=1):
            end = start + asset.duration_seconds
            blocks.append(
                f"{index}\n{RenderService._srt_timestamp(start)} --> "
                f"{RenderService._srt_timestamp(end)}\n{asset.source_text}\n"
            )
            start = end
        path.write_text("\n".join(blocks), encoding="utf-8")

    @staticmethod
    def _srt_timestamp(seconds: float) -> str:
        total_ms = round(seconds * 1_000)
        hours, remainder = divmod(total_ms, 3_600_000)
        minutes, remainder = divmod(remainder, 60_000)
        secs, milliseconds = divmod(remainder, 1_000)
        return f"{hours:02d}:{minutes:02d}:{secs:02d},{milliseconds:03d}"

    @staticmethod
    def _write_metadata(path: Path, metadata: dict) -> None:
        temporary_path = path.with_name(f"{path.name}.tmp")
        temporary_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        temporary_path.replace(path)
