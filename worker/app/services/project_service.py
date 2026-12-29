from datetime import datetime, timezone
import re
from pathlib import Path
from uuid import uuid4

from app.models.project import Project, ProjectCreate, ProjectStatus

PROJECT_ID_PATTERN = re.compile(r"^project_[a-f0-9]{32}$")
DURATION_PATTERN = re.compile(
    r"(?P<value>\d+(?:[.,]\d+)?)\s*(?P<unit>[a-zа-яё]*)",
    re.IGNORECASE,
)
INACTIVE_STATUSES = {ProjectStatus.COMPLETED, ProjectStatus.CANCELLED}


class InvalidProjectState(ValueError):
    pass


class InvalidDuration(ValueError):
    pass


class ProjectService:
    def __init__(self, data_dir: Path) -> None:
        self.projects_dir = data_dir / "projects"
        self.projects_dir.mkdir(parents=True, exist_ok=True)

    def create(self, payload: ProjectCreate) -> Project:
        now = datetime.now(timezone.utc)
        if payload.topic is None:
            initial_status = ProjectStatus.AWAITING_TOPIC
        elif payload.target_duration_seconds is None:
            initial_status = ProjectStatus.AWAITING_DURATION
        else:
            initial_status = ProjectStatus.AWAITING_STYLE

        project = Project(
            project_id=f"project_{uuid4().hex}",
            status=initial_status,
            telegram_chat_id=payload.telegram_chat_id,
            telegram_user_id=payload.telegram_user_id,
            topic=payload.topic,
            target_duration_seconds=payload.target_duration_seconds,
            created_at=now,
            updated_at=now,
        )
        self.save(project)
        return project

    def get(self, project_id: str) -> Project:
        if not PROJECT_ID_PATTERN.fullmatch(project_id):
            raise FileNotFoundError(project_id)

        path = self._project_file(project_id)
        if not path.is_file():
            raise FileNotFoundError(project_id)
        return Project.model_validate_json(path.read_text(encoding="utf-8"))

    def get_active_for_telegram(self, chat_id: int) -> Project:
        projects = []
        for path in self.projects_dir.glob("project_*/project.json"):
            project = Project.model_validate_json(path.read_text(encoding="utf-8"))
            if (
                project.telegram_chat_id == chat_id
                and project.status not in INACTIVE_STATUSES
            ):
                projects.append(project)

        if not projects:
            raise FileNotFoundError(f"No active project for chat {chat_id}")
        return max(projects, key=lambda project: project.updated_at)

    def update_topic(self, project_id: str, topic: str) -> Project:
        project = self.get(project_id)
        self._require_status(project, ProjectStatus.AWAITING_TOPIC)
        project.topic = topic
        project.status = ProjectStatus.AWAITING_DURATION
        return self.save(project)

    def update_duration(self, project_id: str, duration_text: str) -> Project:
        project = self.get(project_id)
        self._require_status(project, ProjectStatus.AWAITING_DURATION)
        project.duration_text = duration_text.strip()
        project.target_duration_seconds = self._parse_duration(duration_text)
        project.status = ProjectStatus.AWAITING_STYLE
        return self.save(project)

    def save(self, project: Project) -> Project:
        project.updated_at = datetime.now(timezone.utc)
        project_dir = self.projects_dir / project.project_id
        project_dir.mkdir(parents=True, exist_ok=True)
        path = self._project_file(project.project_id)
        temporary_path = path.with_name(f"{path.name}.tmp")
        temporary_path.write_text(
            project.model_dump_json(indent=2),
            encoding="utf-8",
        )
        temporary_path.replace(path)
        return project

    @staticmethod
    def _parse_duration(duration_text: str) -> int:
        match = DURATION_PATTERN.search(duration_text.strip().lower())
        if match is None:
            raise InvalidDuration("Enter a duration such as '10 минут'.")

        value = float(match.group("value").replace(",", "."))
        unit = match.group("unit")
        if unit.startswith("ч"):
            multiplier = 3600
        elif unit.startswith("с"):
            multiplier = 1
        else:
            multiplier = 60

        seconds = round(value * multiplier)
        if seconds <= 0:
            raise InvalidDuration("Duration must be greater than zero.")
        return seconds

    @staticmethod
    def _require_status(project: Project, expected: ProjectStatus) -> None:
        if project.status != expected:
            raise InvalidProjectState(
                f"Expected status {expected}, got {project.status}"
            )

    def _project_file(self, project_id: str) -> Path:
        return self.projects_dir / project_id / "project.json"
