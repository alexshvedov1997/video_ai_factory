from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

from app.models.project import Project, ProjectStatus
from app.services.project_service import InvalidProjectState, ProjectService

MAX_STYLE_BYTES = 20 * 1024 * 1024
MAX_MUSIC_BYTES = 200 * 1024 * 1024


class InvalidAsset(ValueError):
    pass


class AssetService:
    def __init__(self, project_service: ProjectService) -> None:
        self.projects = project_service
        self.data_dir = project_service.projects_dir.parent

    def save_style(
        self,
        project_id: str,
        content: bytes,
        original_filename: str | None,
        content_type: str | None,
    ) -> Project:
        project = self.projects.get(project_id)
        if project.status != ProjectStatus.AWAITING_STYLE:
            raise InvalidProjectState(
                f"Expected status AWAITING_STYLE, got {project.status}"
            )
        if not content or len(content) > MAX_STYLE_BYTES:
            raise InvalidAsset("Style image must be non-empty and at most 20 MB.")

        try:
            with Image.open(BytesIO(content)) as image:
                image.verify()
            with Image.open(BytesIO(content)) as image:
                image_format = image.format
                width, height = image.size
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
            raise InvalidAsset("Uploaded file is not a valid image.") from error

        if not image_format:
            raise InvalidAsset("Unable to determine image format.")

        extension = ".jpg" if image_format == "JPEG" else f".{image_format.lower()}"
        asset_id = f"style_{uuid4().hex}"
        asset_dir = self.data_dir / "library" / "styles" / asset_id
        asset_dir.mkdir(parents=True, exist_ok=False)
        stored_path = asset_dir / f"original{extension}"
        stored_path.write_bytes(content)
        self._write_metadata(
            asset_dir,
            {
                "asset_id": asset_id,
                "kind": "style",
                "original_filename": Path(original_filename or "image").name,
                "content_type": content_type,
                "size_bytes": len(content),
                "width": width,
                "height": height,
                "format": image_format,
            },
        )

        project.style_asset_id = asset_id
        project.status = ProjectStatus.AWAITING_MUSIC
        return self.projects.save(project)

    def save_music(
        self,
        project_id: str,
        content: bytes,
        original_filename: str | None,
        content_type: str | None,
    ) -> Project:
        project = self.projects.get(project_id)
        if project.status != ProjectStatus.AWAITING_MUSIC:
            raise InvalidProjectState(
                f"Expected status AWAITING_MUSIC, got {project.status}"
            )
        if not content or len(content) > MAX_MUSIC_BYTES:
            raise InvalidAsset("Music file must be non-empty and at most 200 MB.")

        extension = self._safe_extension(original_filename)
        temporary_dir = self.data_dir / "tmp" / f"upload_{uuid4().hex}"
        temporary_dir.mkdir(parents=True, exist_ok=False)
        temporary_path = temporary_dir / f"upload{extension}"
        try:
            temporary_path.write_bytes(content)
            probe = self._probe_audio(temporary_path)
        finally:
            temporary_path.unlink(missing_ok=True)
            temporary_dir.rmdir()

        asset_id = f"music_{uuid4().hex}"
        asset_dir = self.data_dir / "library" / "music" / asset_id
        asset_dir.mkdir(parents=True, exist_ok=False)
        (asset_dir / f"original{extension}").write_bytes(content)
        self._write_metadata(
            asset_dir,
            {
                "asset_id": asset_id,
                "kind": "music",
                "original_filename": Path(original_filename or "audio").name,
                "content_type": content_type,
                "size_bytes": len(content),
                "duration_seconds": probe["duration_seconds"],
                "format_name": probe["format_name"],
                "audio_codecs": probe["audio_codecs"],
            },
        )

        project.music_asset_id = asset_id
        return self.projects.save(project)

    @staticmethod
    def _probe_audio(path: Path) -> dict:
        try:
            result = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration,format_name:stream=codec_type,codec_name",
                    "-of",
                    "json",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise InvalidAsset("Unable to inspect audio with ffprobe.") from error

        if result.returncode != 0:
            raise InvalidAsset("Uploaded file is not a readable audio file.")

        data = json.loads(result.stdout)
        streams = data.get("streams", [])
        audio_codecs = [
            stream.get("codec_name")
            for stream in streams
            if stream.get("codec_type") == "audio"
        ]
        if not audio_codecs:
            raise InvalidAsset("Uploaded file contains no audio stream.")

        try:
            duration = float(data.get("format", {}).get("duration", 0))
        except (TypeError, ValueError) as error:
            raise InvalidAsset("Unable to determine audio duration.") from error
        if duration <= 0:
            raise InvalidAsset("Audio duration must be greater than zero.")

        return {
            "duration_seconds": duration,
            "format_name": data.get("format", {}).get("format_name"),
            "audio_codecs": audio_codecs,
        }

    @staticmethod
    def _safe_extension(original_filename: str | None) -> str:
        extension = Path(original_filename or "").suffix.lower()
        if re.fullmatch(r"\.[a-z0-9]{1,10}", extension):
            return extension
        return ".audio"

    @staticmethod
    def _write_metadata(asset_dir: Path, metadata: dict) -> None:
        metadata["created_at"] = datetime.now(timezone.utc).isoformat()
        (asset_dir / "metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
