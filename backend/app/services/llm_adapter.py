import json
import logging
import time
from typing import Generator, Optional

import requests

from app.config import settings

logger = logging.getLogger(__name__)


class LLMAdapter:
    def generate(self, prompt: str, max_tokens: int = 1000) -> Generator[str, None, None]:
        raise NotImplementedError


class GeminiAdapter(LLMAdapter):
    def __init__(self):
        if not settings.GEMINI_API_KEY:
            raise ValueError("GEMINI_API_KEY is required for Gemini LLM")
        self.api_key = settings.GEMINI_API_KEY
        self.base_url = settings.GEMINI_API_BASE.rstrip("/")
        self.model = settings.GEMINI_LLM_MODEL
        self.fallback_model = settings.GEMINI_FALLBACK_MODEL
        self.retry_max = max(0, settings.GEMINI_RETRY_MAX)
        self.retry_backoff = max(0.1, settings.GEMINI_RETRY_BACKOFF_SECONDS)
        self.use_streaming = not self.model.lower().startswith("gemma-")

    def generate(self, prompt: str, max_tokens: int = 1000) -> Generator[str, None, None]:
        payload = {
            "contents": [
                {"role": "user", "parts": [{"text": prompt}]}
            ],
            "generationConfig": {
                "maxOutputTokens": max_tokens,
                "temperature": 0.3,
                "topP": 0.95,
                "topK": 40
            }
        }

        if not self.use_streaming:
            yield from self._generate_non_stream(payload, self.model)
            return

        url = f"{self.base_url}/models/{self.model}:streamGenerateContent?key={self.api_key}"
        yielded = False

        try:
            response = self._post_with_retry(url, payload, stream=True)
            if response.status_code != 200:
                error_detail = response.text[:200] if response.text else "no response body"
                error_msg = f"Gemini API error: HTTP {response.status_code} ({error_detail})"
                logger.error(error_msg)
                yield f"ERROR: {error_msg}\n"
                return

            for line in response.iter_lines():
                if not line:
                    continue
                try:
                    text_line = line.decode("utf-8", errors="ignore")
                except Exception:
                    continue
                if text_line.startswith("data: "):
                    text_line = text_line[6:]
                if text_line.strip() == "[DONE]":
                    break
                try:
                    data = json.loads(text_line)
                except json.JSONDecodeError:
                    continue

                candidates = data.get("candidates", [])
                if not candidates:
                    continue
                parts = candidates[0].get("content", {}).get("parts", [])
                for part in parts:
                    chunk = part.get("text", "")
                    if chunk:
                        yielded = True
                        yield chunk
        except requests.exceptions.Timeout:
            yield "ERROR: LLM request timed out.\n"
        except requests.exceptions.ConnectionError:
            yield "ERROR: Cannot connect to Gemini API.\n"
        except Exception as exc:
            logger.error(f"Gemini generation error: {exc}", exc_info=True)
            yield f"ERROR: {str(exc)}\n"
        if not yielded:
            yield from self._generate_non_stream(payload, self.model)

    def _post_with_retry(self, url: str, payload: dict, stream: bool) -> requests.Response:
        last_response: Optional[requests.Response] = None
        for attempt in range(self.retry_max + 1):
            response = requests.post(url, json=payload, stream=stream, timeout=600)
            last_response = response
            if response.status_code != 503:
                return response
            if attempt < self.retry_max:
                sleep_for = self.retry_backoff * (2 ** attempt)
                time.sleep(sleep_for)
        return last_response

    def _generate_non_stream(self, payload: dict, model: str) -> Generator[str, None, None]:
        url = f"{self.base_url}/models/{model}:generateContent?key={self.api_key}"
        try:
            response = self._post_with_retry(url, payload, stream=False)
            if response.status_code != 200:
                if response.status_code == 503 and self._should_try_fallback(model):
                    yield from self._generate_non_stream(payload, self.fallback_model)
                    return
                error_detail = response.text[:200] if response.text else "no response body"
                error_msg = f"Gemini API error: HTTP {response.status_code} ({error_detail})"
                logger.error(error_msg)
                yield f"ERROR: {error_msg}\n"
                return

            data = response.json()
            candidates = data.get("candidates", [])
            if not candidates:
                feedback = data.get("promptFeedback", {}).get("blockReason", "no candidates")
                yield f"ERROR: LLM returned no candidates ({feedback}).\n"
                return

            parts = candidates[0].get("content", {}).get("parts", [])
            text = "".join(part.get("text", "") for part in parts)
            if text:
                yield text
            else:
                yield "ERROR: LLM returned an empty response.\n"
        except requests.exceptions.Timeout:
            yield "ERROR: LLM request timed out.\n"
        except requests.exceptions.ConnectionError:
            yield "ERROR: Cannot connect to Gemini API.\n"
        except Exception as exc:
            logger.error(f"Gemini generation error: {exc}", exc_info=True)
            yield f"ERROR: {str(exc)}\n"

    def _should_try_fallback(self, model: str) -> bool:
        return bool(self.fallback_model) and self.fallback_model != model


def get_llm_adapter() -> LLMAdapter:
    if settings.LLM_PROVIDER.lower() != "gemini":
        raise ValueError("Only Gemini is supported for LLM_PROVIDER in this deployment")
    return GeminiAdapter()
