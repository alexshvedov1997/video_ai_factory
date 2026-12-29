import json

import httpx
from PIL import Image

from app.config import Settings
from app.services.image_quality_service import ImageQualityService


def test_vision_qc_sends_image_inputs_and_validates_verdict(tmp_path) -> None:
    reference = tmp_path / "reference.png"
    candidate = tmp_path / "candidate.png"
    Image.new("RGB", (64, 64), "navy").save(reference)
    Image.new("RGB", (64, 64), "maroon").save(candidate)
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            content = {"style_prompt": "Hand-drawn ink lines and watercolor shading."}
        else:
            content = {
                "passed": True,
                "quality_score": 42,
                "severe_defects": ["extra fingers"],
                "style_match": True,
                "style_issues": [],
                "correction": "Draw five anatomically correct fingers.",
            }
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(content)},
                    }
                ]
            },
        )

    settings = Settings(_env_file=None, openrouter_api_key="test-key")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        service = ImageQualityService(settings, client)
        style = service.describe_style(reference)
        verdict = service.inspect(candidate, reference, "A lighthouse at night.")

    assert style == "Hand-drawn ink lines and watercolor shading."
    assert verdict.passed is False
    assert verdict.quality_score == 42
    assert verdict.correction == "Draw five anatomically correct fingers."
    assert all(
        request["model"] == settings.openrouter_vision_model for request in requests
    )
    first_content = requests[0]["messages"][0]["content"]
    second_content = requests[1]["messages"][0]["content"]
    assert "quality_score" in second_content[0]["text"]
    assert sum(part["type"] == "image_url" for part in first_content) == 1
    assert sum(part["type"] == "image_url" for part in second_content) == 2
    assert all(
        part["image_url"]["url"].startswith("data:image/jpeg;base64,")
        for part in first_content + second_content
        if part["type"] == "image_url"
    )
