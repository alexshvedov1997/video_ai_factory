from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image


def _png_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (32, 24), color=(20, 40, 60)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_upload_style(client: TestClient, tmp_path) -> None:
    project = client.post(
        "/api/v1/projects",
        json={"topic": "Тест", "target_duration_seconds": 600},
    ).json()

    response = client.post(
        f"/api/v1/projects/{project['project_id']}/assets/style",
        files={"file": ("style.png", _png_bytes(), "image/png")},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "AWAITING_MUSIC"
    assert result["style_asset_id"].startswith("style_")
    asset_dir = tmp_path / "library" / "styles" / result["style_asset_id"]
    assert (asset_dir / "original.png").is_file()
    assert (asset_dir / "metadata.json").is_file()


def test_invalid_style_returns_422(client: TestClient) -> None:
    project = client.post(
        "/api/v1/projects",
        json={"topic": "Тест", "target_duration_seconds": 600},
    ).json()

    response = client.post(
        f"/api/v1/projects/{project['project_id']}/assets/style",
        files={"file": ("style.png", b"not an image", "image/png")},
    )

    assert response.status_code == 422
