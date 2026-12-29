from io import BytesIO
import wave

from fastapi.testclient import TestClient
from PIL import Image


def _png_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (16, 16)).save(buffer, format="PNG")
    return buffer.getvalue()


def _wav_bytes() -> bytes:
    buffer = BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8_000)
        audio.writeframes(b"\x00\x00" * 800)
    return buffer.getvalue()


def _project_awaiting_music(client: TestClient) -> dict:
    project = client.post(
        "/api/v1/projects",
        json={"topic": "Тест", "target_duration_seconds": 600},
    ).json()
    return client.post(
        f"/api/v1/projects/{project['project_id']}/assets/style",
        files={"file": ("style.png", _png_bytes(), "image/png")},
    ).json()


def test_upload_music(client: TestClient, tmp_path) -> None:
    project = _project_awaiting_music(client)

    response = client.post(
        f"/api/v1/projects/{project['project_id']}/assets/music",
        files={"file": ("music.wav", _wav_bytes(), "audio/wav")},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["music_asset_id"].startswith("music_")
    asset_dir = tmp_path / "library" / "music" / result["music_asset_id"]
    assert (asset_dir / "original.wav").is_file()
    assert (asset_dir / "metadata.json").is_file()


def test_invalid_music_returns_422(client: TestClient) -> None:
    project = _project_awaiting_music(client)

    response = client.post(
        f"/api/v1/projects/{project['project_id']}/assets/music",
        files={"file": ("music.mp3", b"not audio", "audio/mpeg")},
    )

    assert response.status_code == 422
