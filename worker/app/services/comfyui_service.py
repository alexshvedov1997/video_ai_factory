from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import time

import httpx
from PIL import Image

from app.config import Settings
from app.models.image import GeneratedImageResult, ImageStatus
from app.models.project import Project, ProjectStatus
from app.services.image_service import (
    CINEMATIC_COMPOSITION_PROMPT,
    COMPOSITION_PROFILE,
    IMAGE_PROMPT_PROFILE,
    ImagePromptService,
)
from app.services.image_quality_service import (
    QUALITY_CONTROL_VERSION,
    STYLE_ANALYSIS_VERSION,
    ImageQualityService,
)
from app.services.project_service import InvalidProjectState, ProjectService


STYLE_PIPELINE = "klein_distilled_selective_reference_v3"
PRODUCTION_STYLE_PROMPT = (
    "hand-drawn storybook comic illustration, expressive watercolor and fine "
    "black ink outlines, subtle textured paper, muted earthy palette with warm "
    "light accents, rich environmental detail, cinematic composition"
)
CHARACTER_REFERENCE_PROMPTS = {
    "strict": {
        "reference": (
            "Image 1: the exact character design, face, body proportions and "
            "clothes; ignore the plain background."
        ),
        "rule": (
            "Preserve the character's exact design, face, body proportions and "
            "clothes from Image 1."
        ),
    },
    "loose": {
        "reference": (
            "Image 1: a loose character reference. Keep the broad identity cues, "
            "general silhouette and clothing color palette, but create a natural "
            "new interpretation rather than an exact copy. Face shape, facial "
            "features, body proportions, pose and clothing details may differ."
        ),
        "rule": (
            "Use Image 1 as inspiration, not a pixel-exact character template. "
            "Keep the same broad identity across the video while allowing natural "
            "variation from the supplied reference."
        ),
    },
}
PRODUCTION_RULES_PROMPT = (
    "Use Image 2 only for the art medium and rendering technique, not its subject "
    "or composition. No duplicate people, no readable text, no letters, no numbers, "
    "no logos, no watermarks."
)


class ImageGenerationError(RuntimeError):
    pass


class ComfyUIImageService:
    def __init__(
        self,
        settings: Settings,
        project_service: ProjectService,
        prompt_service: ImagePromptService,
        client: httpx.Client | None = None,
        quality_service: ImageQualityService | None = None,
    ) -> None:
        self.settings = settings
        self.projects = project_service
        self.prompt_service = prompt_service
        self.client = client
        self.quality = quality_service
        if self.quality is None and settings.image_qc_enabled:
            self.quality = ImageQualityService(settings)

    def generate_image(self, project_id: str, shot_number: int) -> GeneratedImageResult:
        project = self.projects.get(project_id)
        allowed_statuses = {ProjectStatus.APPROVED, ProjectStatus.GENERATING_IMAGES}
        if project.status not in allowed_statuses:
            raise InvalidProjectState(
                f"Expected status APPROVED or GENERATING_IMAGES, got {project.status}"
            )
        if project.approved_script_version is None:
            raise InvalidProjectState("There is no approved script version.")

        images_dir = self._images_dir(project, project.approved_script_version)
        images_dir.mkdir(parents=True, exist_ok=True)
        metadata_path = images_dir / f"shot_{shot_number:03d}.json"
        metadata = self._read_metadata(metadata_path)
        reference_sha256 = self._reference_sha256(project)

        completed = self._completed_result(project, metadata, reference_sha256)
        if completed is not None:
            return completed

        if (
            not metadata
            or not metadata.get("image_prompt")
            or metadata.get("image_prompt_model")
            != self.settings.openrouter_image_prompt_model
            or metadata.get("image_prompt_profile") != IMAGE_PROMPT_PROFILE
        ):
            self.prompt_service.generate_prompt(project_id, shot_number)
            metadata = self._read_metadata(metadata_path)
        if not metadata or not metadata.get("image_prompt"):
            raise ImageGenerationError("Image prompt was not saved.")

        metadata.update(
            {
                "status": ImageStatus.GENERATING.value,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        metadata.pop("error", None)
        self._write_metadata(metadata_path, metadata)

        warnings: list[str] = []
        quality_history: list[dict] = []
        candidates: list[dict] = []
        corrections: list[str] = []
        generated_attempts = 0
        max_attempts = 1 + (
            max(0, self.settings.image_qc_max_retries) if self.quality is not None else 0
        )
        reference_style_prompt = ""
        try:
            reference_style_prompt = self._reference_style_prompt(
                project, images_dir, reference_sha256, warnings
            )
            for attempt in range(max_attempts):
                attempt_metadata = dict(metadata)
                attempt_metadata["generation_attempt"] = attempt + 1
                attempt_metadata["reference_style_prompt"] = reference_style_prompt
                if corrections:
                    correction_text = "\n".join(
                        f"{index}. {correction}"
                        for index, correction in enumerate(corrections, start=1)
                    )
                    attempt_metadata["generation_correction"] = corrections[-1]
                    attempt_metadata["image_prompt"] += (
                        "\n\nRequired corrections after previous visual quality control:\n"
                        f"{correction_text}"
                    )
                try:
                    generated_path = self._generate_with_comfy(
                        project, attempt_metadata, images_dir
                    )
                    candidate_path, width, height = self._store_image(
                        generated_path,
                        images_dir / f"shot_{shot_number:03d}.attempt_{attempt + 1:02d}.png",
                    )
                except Exception as error:
                    if not candidates:
                        raise
                    warnings.append(
                        f"Image retry failed; keeping the best evaluated candidate: {error}"[:700]
                    )
                    break

                generated_attempts = attempt + 1
                candidate = {
                    "attempt": generated_attempts,
                    "path": candidate_path,
                    "width": width,
                    "height": height,
                    "verdict": None,
                }
                if self.quality is None:
                    candidates.append(candidate)
                    break
                try:
                    verdict = self.quality.inspect(
                        candidate_path,
                        self._art_style_path(),
                        metadata["visual_description"],
                    )
                except Exception as error:
                    if not candidates:
                        candidates.append(candidate)
                    warnings.append(
                        f"Image QC unavailable; keeping the generated frame: {error}"[:700]
                    )
                    break
                candidate["verdict"] = verdict
                candidates.append(candidate)
                quality_history.append(
                    {"attempt": generated_attempts, **verdict.model_dump()}
                )
                if verdict.passed:
                    break
                correction = verdict.correction.strip()
                if correction and correction not in corrections:
                    corrections.append(correction)

            if not candidates:
                raise ImageGenerationError("ComfyUI did not produce an image candidate.")
            evaluated_candidates = [
                candidate for candidate in candidates if candidate["verdict"] is not None
            ]
            selected = max(
                evaluated_candidates or candidates,
                key=self._candidate_rank,
            )
            selected_attempt = selected["attempt"]
            for history_item in quality_history:
                history_item["selected"] = history_item["attempt"] == selected_attempt
            image_path, width, height = self._store_image(
                selected["path"],
                images_dir / f"shot_{shot_number:03d}.png",
            )
        except Exception as error:
            metadata.update(
                {
                    "status": ImageStatus.FAILED.value,
                    "error": str(error)[:1_000],
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            self._write_metadata(metadata_path, metadata)
            if isinstance(error, ImageGenerationError):
                raise
            raise ImageGenerationError(f"ComfyUI image generation failed: {error}") from error

        metadata.update(
            {
                "status": ImageStatus.COMPLETED.value,
                "image_file": str(image_path.relative_to(self._project_dir(project))),
                "candidate_files": [
                    str(candidate["path"].relative_to(self._project_dir(project)))
                    for candidate in candidates
                ],
                "width": width,
                "height": height,
                "requested_width": self.settings.comfyui_width,
                "requested_height": self.settings.comfyui_height,
                "content_steps": self.settings.comfyui_steps,
                "cfg": self.settings.comfyui_cfg,
                "generation_model": self.settings.comfyui_model,
                "clip_model": self.settings.comfyui_clip_model,
                "vae_model": self.settings.comfyui_vae_model,
                "reference_megapixels": self.settings.comfyui_reference_megapixels,
                "character_reference_mode": self.settings.comfyui_character_reference_mode,
                "character_reference_megapixels": (
                    self.settings.comfyui_character_reference_megapixels
                ),
                "character_reference_used": metadata.get(
                    "requires_character_reference", True
                ),
                "reference_sha256": reference_sha256,
                "composition_profile": COMPOSITION_PROFILE,
                "style_pipeline": STYLE_PIPELINE,
                "generation_attempts": generated_attempts,
                "selected_attempt": selected_attempt,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        if reference_style_prompt:
            metadata["reference_style_prompt"] = reference_style_prompt
        if self.quality is not None:
            selected_verdict = selected["verdict"]
            quality_status = "UNAVAILABLE"
            if selected_verdict is not None:
                quality_status = (
                    "PASSED" if selected_verdict.passed else "REVIEW_REQUIRED"
                )
            metadata["quality_control_profile"] = QUALITY_CONTROL_VERSION
            metadata["quality_control_model"] = self.settings.openrouter_vision_model
            metadata["quality_control"] = {
                "status": quality_status,
                "attempts": generated_attempts,
                "evaluated_attempts": len(quality_history),
                "max_retries": max_attempts - 1,
                "selected_attempt": selected_attempt,
                "selection": (
                    "unreviewed_candidate"
                    if not quality_history
                    else "first_passed"
                    if selected_verdict is not None and selected_verdict.passed
                    else "highest_quality_score"
                ),
                "history": quality_history,
            }
        if warnings:
            metadata["warnings"] = warnings
        else:
            metadata.pop("warnings", None)
        metadata.pop("error", None)
        self._write_metadata(metadata_path, metadata)
        return GeneratedImageResult.model_validate(metadata)

    @staticmethod
    def _candidate_rank(candidate: dict) -> tuple:
        verdict = candidate["verdict"]
        if verdict is None:
            return (-1, 0, 0, 0, 0, -candidate["attempt"])
        return (
            int(verdict.passed),
            verdict.quality_score,
            int(verdict.style_match),
            -len(verdict.severe_defects),
            -len(verdict.style_issues),
            -candidate["attempt"],
        )

    def _generate_with_comfy(
        self,
        project: Project,
        metadata: dict,
        images_dir: Path,
    ) -> Path:
        if self.client is not None:
            return self._call_comfyui(self.client, project, metadata, images_dir)
        with httpx.Client(timeout=60) as client:
            return self._call_comfyui(client, project, metadata, images_dir)

    def _call_comfyui(
        self,
        client: httpx.Client,
        project: Project,
        metadata: dict,
        images_dir: Path,
    ) -> Path:
        use_character_reference = metadata.get("requires_character_reference", True)
        reference_images = []
        if use_character_reference:
            character_image = self._upload_image(client, self._style_path(project))
            reference_images.append(
                {
                    "name": character_image,
                    "megapixels": self.settings.comfyui_character_reference_megapixels,
                }
            )
        art_style_image = self._upload_image(client, self._art_style_path())
        reference_images.append(
            {
                "name": art_style_image,
                "megapixels": self.settings.comfyui_reference_megapixels,
            }
        )
        workflow = self._build_workflow(
            prompt=metadata["image_prompt"],
            reference_images=reference_images,
            use_character_reference=use_character_reference,
            images_dir=images_dir,
            project=project,
            shot_number=metadata["shot_number"],
            generation_attempt=metadata.get("generation_attempt", 1),
        )
        if metadata.get("reference_style_prompt"):
            workflow["4"]["inputs"]["text"] += (
                "\n\nAnalyzed art reference style (mandatory rendering instructions): "
                f"{metadata['reference_style_prompt']}"
            )
        return self._submit_and_wait(client, workflow, images_dir)

    def _upload_image(self, client: httpx.Client, path: Path) -> str:
        with path.open("rb") as image_file:
            response = client.post(
                f"{self.settings.comfyui_base_url.rstrip('/')}/upload/image",
                files={"image": (path.name, image_file)},
                data={"overwrite": "true"},
            )
        response.raise_for_status()
        return response.json()["name"]

    def _submit_and_wait(
        self,
        client: httpx.Client,
        workflow: dict,
        images_dir: Path,
    ) -> Path:
        response = client.post(
            f"{self.settings.comfyui_base_url.rstrip('/')}/prompt",
            json={"prompt": workflow},
        )
        response.raise_for_status()
        prompt_id = response.json()["prompt_id"]

        deadline = time.monotonic() + self.settings.comfyui_generation_timeout_seconds
        while time.monotonic() < deadline:
            history_response = client.get(
                f"{self.settings.comfyui_base_url.rstrip('/')}/history/{prompt_id}"
            )
            history_response.raise_for_status()
            history = history_response.json()
            entry = history.get(prompt_id)
            if entry:
                status_info = entry.get("status", {})
                if status_info.get("status_str") == "error":
                    raise ImageGenerationError(
                        f"ComfyUI reported an error: {str(status_info)[:700]}"
                    )
                for output in entry.get("outputs", {}).values():
                    images = output.get("images", [])
                    if images:
                        return self._resolve_output_image(images[0], images_dir)
                if status_info.get("completed"):
                    raise ImageGenerationError("ComfyUI completed without an image.")
            time.sleep(self.settings.comfyui_poll_interval_seconds)
        raise ImageGenerationError("ComfyUI image generation timed out.")

    def _build_workflow(
        self,
        prompt: str,
        reference_images: list[dict],
        use_character_reference: bool,
        images_dir: Path,
        project: Project,
        shot_number: int,
        generation_attempt: int = 1,
    ) -> dict:
        # Every candidate gets a distinct seed, even when no QC correction is needed.
        seed_source = (
            f"{project.project_id}:{project.approved_script_version}:{shot_number}:"
            f"{generation_attempt}:{prompt}"
        ).encode("utf-8")
        seed = int.from_bytes(hashlib.sha256(seed_source).digest()[:8], "big")
        filename_prefix = (
            f"video_ai_factory/{project.project_id}/"
            f"script_v{project.approved_script_version:03d}/"
            f"shot_{shot_number:03d}"
        )
        if use_character_reference:
            character_prompt = CHARACTER_REFERENCE_PROMPTS[
                self.settings.comfyui_character_reference_mode
            ]
            reference_instructions = (
                "Use the attached reference images according to their distinct roles:\n"
                f"{character_prompt['reference']}\n"
                "Image 2: only the drawing style, fine ink linework, watercolor "
                "shading and detailed environment technique; do not copy its subject "
                "or composition."
            )
            reference_rules = f"{character_prompt['rule']} {PRODUCTION_RULES_PROMPT}"
        else:
            reference_instructions = (
                "Use the attached reference image only for its artistic technique:\n"
                "Image 1: only the drawing style, fine ink linework, watercolor "
                "shading and detailed environment technique. Do not copy its subject, "
                "composition, people or characters."
            )
            reference_rules = (
                "The reference is style-only and must not determine the scene content "
                "or introduce its characters. No duplicate people, no readable text, "
                "no letters, no numbers, no logos, no watermarks."
            )
        positive_text = (
            f"{reference_instructions}\n\n"
            f"Composition requirements: {CINEMATIC_COMPOSITION_PROMPT}\n\n"
            f"Scene content:\n{prompt}\n\n"
            f"Style: {PRODUCTION_STYLE_PROMPT}.\n\n"
            f"Rules: {reference_rules}"
        )
        workflow: dict = {}

        def add(node_id: int, class_type: str, inputs: dict) -> None:
            workflow[str(node_id)] = {"class_type": class_type, "inputs": inputs}

        add(1, "UNETLoader", {
            "unet_name": self.settings.comfyui_model,
            "weight_dtype": "default",
        })
        add(2, "CLIPLoader", {
            "clip_name": self.settings.comfyui_clip_model,
            "type": "flux2",
            "device": "default",
        })
        add(3, "VAELoader", {"vae_name": self.settings.comfyui_vae_model})
        add(4, "CLIPTextEncode", {"clip": ["2", 0], "text": positive_text})
        # The distilled Klein production profile intentionally uses an empty negative.
        add(5, "CLIPTextEncode", {"clip": ["2", 0], "text": ""})

        positive = ["4", 0]
        negative = ["5", 0]
        node_id = 100
        for reference_image in reference_images:
            load, scale, encode = node_id, node_id + 1, node_id + 2
            ref_positive, ref_negative = node_id + 3, node_id + 4
            node_id += 10
            add(load, "LoadImage", {"image": reference_image["name"]})
            add(scale, "ImageScaleToTotalPixels", {
                "image": [str(load), 0],
                "upscale_method": "nearest-exact",
                "megapixels": reference_image["megapixels"],
                "resolution_steps": 1,
            })
            add(encode, "VAEEncode", {
                "pixels": [str(scale), 0],
                "vae": ["3", 0],
            })
            add(ref_positive, "ReferenceLatent", {
                "conditioning": positive,
                "latent": [str(encode), 0],
            })
            add(ref_negative, "ReferenceLatent", {
                "conditioning": negative,
                "latent": [str(encode), 0],
            })
            positive = [str(ref_positive), 0]
            negative = [str(ref_negative), 0]

        add(11, "EmptyFlux2LatentImage", {
            "width": self.settings.comfyui_width,
            "height": self.settings.comfyui_height,
            "batch_size": 1,
        })
        add(12, "Flux2Scheduler", {
            "steps": self.settings.comfyui_steps,
            "width": self.settings.comfyui_width,
            "height": self.settings.comfyui_height,
        })
        add(13, "KSamplerSelect", {"sampler_name": "euler"})
        add(14, "RandomNoise", {"noise_seed": seed})
        add(15, "CFGGuider", {
            "model": ["1", 0],
            "positive": positive,
            "negative": negative,
            "cfg": self.settings.comfyui_cfg,
        })
        add(16, "SamplerCustomAdvanced", {
            "noise": ["14", 0],
            "guider": ["15", 0],
            "sampler": ["13", 0],
            "sigmas": ["12", 0],
            "latent_image": ["11", 0],
        })
        add(17, "VAEDecode", {"samples": ["16", 0], "vae": ["3", 0]})
        add(18, "SaveImage", {
            "images": ["17", 0],
            "filename_prefix": filename_prefix,
        })
        return workflow

    def _resolve_output_image(self, image: dict, images_dir: Path) -> Path:
        filename = image["filename"]
        subfolder = image.get("subfolder", "")
        candidates = []
        if subfolder:
            subfolder_path = Path(subfolder)
            if subfolder_path.is_absolute():
                candidates.append(subfolder_path / filename)
        candidates.extend(
            (
                images_dir / filename,
                self.settings.comfyui_output_dir / subfolder / filename,
            )
        )
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        raise ImageGenerationError(f"Generated image file was not found: {filename}")

    @staticmethod
    def _store_image(source: Path, destination: Path) -> tuple[Path, int, int]:
        with Image.open(source) as image:
            width, height = image.size
            image.verify()
        if source != destination:
            temporary_path = destination.with_name(f"{destination.name}.tmp")
            shutil.copyfile(source, temporary_path)
            temporary_path.replace(destination)
        with Image.open(destination) as image:
            image.verify()
        return destination, width, height

    def _reference_sha256(self, project: Project) -> str:
        digest = hashlib.sha256()
        for path in (self._style_path(project), self._art_style_path()):
            content = path.read_bytes()
            digest.update(len(content).to_bytes(8, "big"))
            digest.update(content)
        return digest.hexdigest()

    def _reference_style_prompt(
        self,
        project: Project,
        images_dir: Path,
        reference_sha256: str,
        warnings: list[str],
    ) -> str:
        if self.quality is None:
            return ""
        profile_path = images_dir / "style_profile.json"
        try:
            profile = self._read_metadata(profile_path)
        except (OSError, ValueError):
            profile = None
        if (
            profile
            and profile.get("style_asset_id") == project.style_asset_id
            and profile.get("reference_sha256") == reference_sha256
            and profile.get("model") == self.settings.openrouter_vision_model
            and profile.get("profile") == STYLE_ANALYSIS_VERSION
            and profile.get("style_prompt")
        ):
            return profile["style_prompt"]
        try:
            style_prompt = self.quality.describe_style(self._art_style_path())
        except Exception as error:
            warnings.append(
                f"Reference style analysis unavailable; using the image reference only: "
                f"{error}"[:700]
            )
            return ""
        self._write_metadata(
            profile_path,
            {
                "profile": STYLE_ANALYSIS_VERSION,
                "style_asset_id": project.style_asset_id,
                "reference_sha256": reference_sha256,
                "model": self.settings.openrouter_vision_model,
                "style_prompt": style_prompt,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        return style_prompt

    def _completed_result(
        self,
        project: Project,
        metadata: dict | None,
        reference_sha256: str,
    ) -> GeneratedImageResult | None:
        if (
            not metadata
            or metadata.get("status") != ImageStatus.COMPLETED.value
            or metadata.get("requested_width") != self.settings.comfyui_width
            or metadata.get("requested_height") != self.settings.comfyui_height
            or metadata.get("content_steps") != self.settings.comfyui_steps
            or metadata.get("cfg") != self.settings.comfyui_cfg
            or metadata.get("generation_model") != self.settings.comfyui_model
            or metadata.get("clip_model") != self.settings.comfyui_clip_model
            or metadata.get("vae_model") != self.settings.comfyui_vae_model
            or metadata.get("reference_megapixels")
            != self.settings.comfyui_reference_megapixels
            or metadata.get("character_reference_mode")
            != self.settings.comfyui_character_reference_mode
            or metadata.get("character_reference_megapixels")
            != self.settings.comfyui_character_reference_megapixels
            or metadata.get("reference_sha256") != reference_sha256
            or metadata.get("style_asset_id") != project.style_asset_id
            or metadata.get("image_prompt_model")
            != self.settings.openrouter_image_prompt_model
            or metadata.get("image_prompt_profile") != IMAGE_PROMPT_PROFILE
            or metadata.get("composition_profile") != COMPOSITION_PROFILE
            or metadata.get("style_pipeline") != STYLE_PIPELINE
            or metadata.get("character_reference_used", True)
            != metadata.get("requires_character_reference", True)
            or (
                self.quality is not None
                and (
                    metadata.get("quality_control_profile") != QUALITY_CONTROL_VERSION
                    or metadata.get("quality_control_model")
                    != self.settings.openrouter_vision_model
                    or metadata.get("quality_control", {}).get("max_retries")
                    != self.settings.image_qc_max_retries
                )
            )
        ):
            return None
        image_file = metadata.get("image_file")
        if not image_file:
            return None
        if not (self._project_dir(project) / image_file).is_file():
            return None
        return GeneratedImageResult.model_validate(metadata)

    def _style_path(self, project: Project) -> Path:
        if not project.style_asset_id:
            raise InvalidProjectState("Style asset is not set.")
        style_dir = (
            self.projects.projects_dir.parent
            / "library"
            / "styles"
            / project.style_asset_id
        )
        files = sorted(style_dir.glob("original.*"))
        if not files:
            raise FileNotFoundError(str(style_dir))
        return files[0]

    def _art_style_path(self) -> Path:
        path = self.settings.comfyui_style_reference_path
        if not path.is_file():
            raise FileNotFoundError(
                f"ComfyUI art-style reference was not found: {path}"
            )
        return path

    def _images_dir(self, project: Project, script_version: int) -> Path:
        return (
            self._project_dir(project)
            / "images"
            / f"script_v{script_version:03d}"
        )

    def _project_dir(self, project: Project) -> Path:
        return self.projects.projects_dir / project.project_id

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
