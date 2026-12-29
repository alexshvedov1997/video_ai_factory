import base64
from io import BytesIO
import json

import httpx
from PIL import Image
from pydantic import BaseModel, Field

from app.config import Settings


STYLE_ANALYSIS_VERSION = "reference_style_analysis_v2"
QUALITY_CONTROL_VERSION = "openrouter_vision_qc_v3"

STYLE_ANALYSIS_PROMPT = """
Analyze the supplied image only as a visual style reference. Ignore its subject,
location, props and story. Describe the art medium, line work, contours, shading,
color palette, textures, level of detail and overall rendering in precise English.
The description will be sent to an image generator together with the same reference.
Explicitly distinguish hand-drawn illustration from photography, photorealism and 3D.
Return 60–110 words as valid JSON without Markdown:
{"style_prompt": "..."}
""".strip()

QUALITY_CONTROL_PROMPT = """
Image 1 is a newly generated video frame. Image 2 is the mandatory visual style
reference. Inspect both carefully. Report only serious, visible problems:
malformed anatomy, extra or fused limbs/fingers, duplicate subjects, melted or
broken objects, warped architecture, heavy noise, unintended text or watermarks.
Do not reject minor imperfections. Separately compare the rendering style with
Image 2: art medium, contours, shading, palette, textures and detail. Different
subjects and compositions are expected and are not defects. Set passed=true only
when there are no serious defects AND the frame clearly follows the reference's
visual style. Also assign quality_score from 0 to 100 for ranking candidates:
90–100 means clean and excellent, 70–89 good with minor issues, 40–69 visible
problems, and 0–39 severe defects or a poor style match. The score must agree
with the listed defects and style issues. If passed=false, give one short,
concrete English correction for a new generation. Return only valid JSON without
Markdown:
{
  "passed": true,
  "quality_score": 95,
  "severe_defects": [],
  "style_match": true,
  "style_issues": [],
  "correction": ""
}
""".strip()


class ImageQualityError(RuntimeError):
    pass


class ImageQualityVerdict(BaseModel):
    passed: bool
    quality_score: int = Field(default=0, ge=0, le=100)
    severe_defects: list[str] = Field(default_factory=list)
    style_match: bool
    style_issues: list[str] = Field(default_factory=list)
    correction: str = ""


class ImageQualityService:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.client = client

    def describe_style(self, reference_path) -> str:
        content = self._request(
            [
                {"type": "text", "text": STYLE_ANALYSIS_PROMPT},
                self._image_part(reference_path),
            ]
        )
        try:
            style_prompt = json.loads(self._strip_code_fence(content))["style_prompt"].strip()
        except (KeyError, TypeError, ValueError) as error:
            raise ImageQualityError(
                f"Vision model returned invalid style analysis: {content[:500]}"
            ) from error
        if not style_prompt:
            raise ImageQualityError("Vision model returned an empty style analysis.")
        return style_prompt

    def inspect(
        self,
        image_path,
        reference_path,
        scene_description: str,
    ) -> ImageQualityVerdict:
        content = self._request(
            [
                {
                    "type": "text",
                    "text": (
                        f"{QUALITY_CONTROL_PROMPT}\n\n"
                        f"Expected scene content: {scene_description}"
                    ),
                },
                {"type": "text", "text": "Image 1 — generated frame:"},
                self._image_part(image_path),
                {"type": "text", "text": "Image 2 — style reference:"},
                self._image_part(reference_path),
            ]
        )
        try:
            payload = json.loads(self._strip_code_fence(content))
            verdict = ImageQualityVerdict.model_validate(payload)
        except (TypeError, ValueError) as error:
            raise ImageQualityError(
                f"Vision model returned invalid quality control JSON: {content[:500]}"
            ) from error
        if verdict.severe_defects or not verdict.style_match:
            verdict.passed = False
        if not verdict.passed and not verdict.correction.strip():
            issues = verdict.severe_defects + verdict.style_issues
            verdict.correction = (
                "Correct these visible problems: " + "; ".join(issues)
                if issues
                else "Regenerate with clean anatomy and faithful reference styling."
            )
        return verdict

    def _request(self, content: list[dict]) -> str:
        api_key = (
            self.settings.openrouter_api_key.get_secret_value().strip()
            if self.settings.openrouter_api_key is not None
            else ""
        )
        if not api_key:
            raise ImageQualityError("OPENROUTER_API_KEY is not configured for image QC.")
        if self.client is not None:
            return self._call_openrouter(self.client, api_key, content)
        with httpx.Client(timeout=self.settings.openrouter_timeout_seconds) as client:
            return self._call_openrouter(client, api_key, content)

    def _call_openrouter(
        self,
        client: httpx.Client,
        api_key: str,
        content: list[dict],
    ) -> str:
        try:
            response = client.post(
                f"{self.settings.openrouter_base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.settings.openrouter_vision_model,
                    "messages": [{"role": "user", "content": content}],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.1,
                    "max_tokens": self.settings.image_qc_max_tokens,
                },
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise ImageQualityError(
                f"Vision QC returned HTTP {error.response.status_code}: "
                f"{error.response.text[:500]}"
            ) from error
        except httpx.HTTPError as error:
            raise ImageQualityError(f"Unable to call vision QC: {error}") from error

        try:
            choice = response.json()["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ImageQualityError("Vision QC exhausted its output token budget.")
            message_content = choice["message"]["content"]
            if not isinstance(message_content, str):
                raise TypeError("Model content is not a string.")
            return message_content
        except ImageQualityError:
            raise
        except (KeyError, TypeError, IndexError) as error:
            raise ImageQualityError("Vision QC returned an invalid API response.") from error

    @staticmethod
    def _image_part(path) -> dict:
        with Image.open(path) as source:
            image = source.convert("RGB")
            image.thumbnail((1024, 1024))
            buffer = BytesIO()
            image.save(buffer, format="JPEG", quality=88)
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        return {
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
        }

    @staticmethod
    def _strip_code_fence(content: str) -> str:
        text = content.strip()
        if not text.startswith("```"):
            return text
        lines = text.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
