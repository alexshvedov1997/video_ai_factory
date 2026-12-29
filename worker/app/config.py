from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    app_name: str = "AI Content Factory Worker"
    app_version: str = "0.1.0"
    app_env: str = "development"
    data_dir: Path = ROOT_DIR / "data"
    openrouter_api_key: SecretStr | None = None
    openrouter_model: str = "deepseek/deepseek-v4-pro"
    openrouter_image_prompt_model: str = "anthropic/claude-sonnet-5.5"
    openrouter_image_prompt_max_tokens: int = 2_000
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_timeout_seconds: float = 180
    openrouter_max_tokens: int = 32_000
    openrouter_aux_max_tokens: int = 16_000
    openrouter_reasoning_effort: str = "low"
    openrouter_vision_model: str = "anthropic/claude-sonnet-5.5"
    image_qc_enabled: bool = True
    image_qc_max_retries: int = 3
    image_qc_max_tokens: int = 1_200
    comfyui_base_url: str = "http://127.0.0.1:8188"
    comfyui_output_dir: Path = Path.home() / "ComfyUI-Shared" / "output"
    comfyui_model: str = "flux-2-klein-4b-fp8.safetensors"
    comfyui_clip_model: str = "qwen_3_4b.safetensors"
    comfyui_vae_model: str = "full_encoder_small_decoder.safetensors"
    comfyui_steps: int = 4
    comfyui_cfg: float = 1.0
    comfyui_width: int = 1_360
    comfyui_height: int = 768
    comfyui_reference_megapixels: float = 1.0
    comfyui_character_reference_mode: Literal["strict", "loose"] = "loose"
    comfyui_character_reference_megapixels: float = 0.5
    comfyui_style_reference_path: Path = (
        Path(__file__).resolve().parent / "assets" / "watercolor_ink_style.png"
    )
    comfyui_generation_timeout_seconds: float = 1_800
    comfyui_poll_interval_seconds: float = 2
    zvukogram_token: SecretStr | None = None
    zvukogram_email: str | None = None
    zvukogram_voice: str = "Мартын"
    zvukogram_base_url: str = "https://zvukogram.com/index.php?r=api"
    zvukogram_speed: float = 0.75
    zvukogram_request_timeout_seconds: float = 60
    zvukogram_generation_timeout_seconds: float = 900
    zvukogram_poll_interval_seconds: float = 2
    render_width: int = 1_920
    render_height: int = 1_080
    render_fps: int = 30
    render_music_volume: float = 0.18
    render_shot_padding_seconds: float = 0.35
    render_ffmpeg_timeout_seconds: float = 900

    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
