import httpx

from app.config import Settings


class ZvukogramError(RuntimeError):
    pass


class ZvukogramAdapter:
    """Small replaceable adapter for the Zvukogram long-text API."""

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self.client = client

    def create_job(self, text: str) -> dict:
        payload = self._auth_payload()
        payload.update(
            {
                "voice": self.settings.zvukogram_voice.strip(),
                "text": text,
                "format": "mp3",
                "speed": self.settings.zvukogram_speed,
                "sample_rate": 48_000,
                "bitrate": 192,
                "channels": 1,
            }
        )
        result = self._post("longtext", payload)
        if str(result.get("status")) == "-1":
            raise ZvukogramError(self._api_error(result))
        job_id = str(result.get("id") or "").strip()
        if not job_id:
            raise ZvukogramError("Zvukogram did not return a job ID.")
        return result

    def get_result(self, job_id: str) -> dict:
        payload = self._auth_payload()
        payload["id"] = job_id
        return self._post("result", payload)

    def download(self, url: str) -> bytes:
        try:
            if self.client is not None:
                response = self.client.get(url)
            else:
                with httpx.Client(
                    timeout=self.settings.zvukogram_request_timeout_seconds
                ) as client:
                    response = client.get(url)
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise ZvukogramError(
                f"Zvukogram audio download returned HTTP {error.response.status_code}."
            ) from error
        except httpx.HTTPError as error:
            raise ZvukogramError(f"Unable to download Zvukogram audio: {error}") from error
        if not response.content:
            raise ZvukogramError("Zvukogram returned an empty audio file.")
        return response.content

    def _post(self, method: str, payload: dict) -> dict:
        url = f"{self.settings.zvukogram_base_url.rstrip('/')}/{method}"
        try:
            if self.client is not None:
                response = self.client.post(url, data=payload)
            else:
                with httpx.Client(
                    timeout=self.settings.zvukogram_request_timeout_seconds
                ) as client:
                    response = client.post(url, data=payload)
            response.raise_for_status()
            result = response.json()
        except httpx.HTTPStatusError as error:
            raise ZvukogramError(
                f"Zvukogram returned HTTP {error.response.status_code}: "
                f"{error.response.text[:500]}"
            ) from error
        except httpx.HTTPError as error:
            raise ZvukogramError(f"Unable to call Zvukogram: {error}") from error
        except ValueError as error:
            raise ZvukogramError("Zvukogram returned a non-JSON response.") from error
        if not isinstance(result, dict):
            raise ZvukogramError("Zvukogram returned an unexpected response structure.")
        return result

    def _auth_payload(self) -> dict:
        token = (
            self.settings.zvukogram_token.get_secret_value().strip()
            if self.settings.zvukogram_token is not None
            else ""
        )
        email = (self.settings.zvukogram_email or "").strip()
        voice = self.settings.zvukogram_voice.strip()
        if not token or not email:
            raise ZvukogramError("ZVUKOGRAM_TOKEN and ZVUKOGRAM_EMAIL must be configured.")
        if not voice:
            raise ZvukogramError("ZVUKOGRAM_VOICE must not be empty.")
        return {"token": token, "email": email}

    @staticmethod
    def _api_error(result: dict) -> str:
        message = str(result.get("error") or "Unknown Zvukogram error.")
        return f"Zvukogram job failed: {message[:500]}"
