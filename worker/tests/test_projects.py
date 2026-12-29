from fastapi.testclient import TestClient


def test_create_and_get_project(client: TestClient, tmp_path) -> None:
    create_response = client.post(
        "/api/v1/projects",
        json={"topic": "Тестовая история", "target_duration_seconds": 600},
    )

    assert create_response.status_code == 201
    project = create_response.json()
    assert project["status"] == "AWAITING_STYLE"
    assert project["topic"] == "Тестовая история"
    assert project["target_duration_seconds"] == 600
    assert (tmp_path / "projects" / project["project_id"] / "project.json").is_file()

    get_response = client.get(f"/api/v1/projects/{project['project_id']}")
    assert get_response.status_code == 200
    assert get_response.json()["project_id"] == project["project_id"]


def test_telegram_intake_flow(client: TestClient) -> None:
    create_response = client.post(
        "/api/v1/projects",
        json={"telegram_chat_id": 12345, "telegram_user_id": 67890},
    )
    project = create_response.json()
    assert create_response.status_code == 201
    assert project["status"] == "AWAITING_TOPIC"

    active_response = client.get("/api/v1/projects/telegram/12345/active")
    assert active_response.status_code == 200
    assert active_response.json()["project_id"] == project["project_id"]

    topic_response = client.patch(
        f"/api/v1/projects/{project['project_id']}/topic",
        json={"topic": "История о ночном маяке"},
    )
    assert topic_response.status_code == 200
    assert topic_response.json()["status"] == "AWAITING_DURATION"

    duration_response = client.patch(
        f"/api/v1/projects/{project['project_id']}/duration",
        json={"duration_text": "10 минут"},
    )
    assert duration_response.status_code == 200
    assert duration_response.json()["status"] == "AWAITING_STYLE"
    assert duration_response.json()["duration_text"] == "10 минут"
    assert duration_response.json()["target_duration_seconds"] == 600

    repeated_topic = client.patch(
        f"/api/v1/projects/{project['project_id']}/topic",
        json={"topic": "Повтор не должен быть принят"},
    )
    assert repeated_topic.status_code == 409


def test_invalid_duration_text_returns_422(client: TestClient) -> None:
    project = client.post(
        "/api/v1/projects",
        json={"telegram_chat_id": 12345},
    ).json()
    client.patch(
        f"/api/v1/projects/{project['project_id']}/topic",
        json={"topic": "Тест"},
    )

    response = client.patch(
        f"/api/v1/projects/{project['project_id']}/duration",
        json={"duration_text": "долго"},
    )

    assert response.status_code == 422
    assert client.get(
        f"/api/v1/projects/{project['project_id']}"
    ).json()["status"] == "AWAITING_DURATION"


def test_active_project_requires_existing_chat(client: TestClient) -> None:
    response = client.get("/api/v1/projects/telegram/999/active")

    assert response.status_code == 404
    assert response.json() == {"detail": "No active project. Send /new first."}


def test_missing_project_returns_404(client: TestClient) -> None:
    response = client.get("/api/v1/projects/project_00000000000000000000000000000000")

    assert response.status_code == 404
    assert response.json() == {"detail": "Project not found"}


def test_invalid_duration_returns_422(client: TestClient) -> None:
    response = client.post(
        "/api/v1/projects",
        json={"target_duration_seconds": 0},
    )

    assert response.status_code == 422
