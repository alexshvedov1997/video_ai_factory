from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routes.projects import get_project_service
from app.services.project_service import ProjectService


@pytest.fixture
def client(tmp_path) -> Iterator[TestClient]:
    app.dependency_overrides[get_project_service] = lambda: ProjectService(tmp_path)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
