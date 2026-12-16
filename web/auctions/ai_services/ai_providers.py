import requests
from django.conf import settings

class DeepSeekLocalProvider:
    def generate_reply(
        self,
        system_prompt,
        history,
        num_predict=512,
        *,
        think=None,
    ):
        payload = {
            "model": settings.OLLAMA_MODEL,
            "messages": [{"role": "system", "content": system_prompt}] + history,
            "stream": False,
            "options": {
                "num_predict": num_predict,
                "temperature": 0.7,
            },
        }

        if think is not None:
            payload["think"] = think

        response = requests.post(
            settings.OLLAMA_URL,
            json=payload,
            timeout=300,
        )

        response.raise_for_status()
        data = response.json()

        return data["message"]["content"]

    def generate_translation(
        self,
        prompt,
        num_predict=500,
        validator=None,
        max_seconds=20,
    ):
        """Translate locally with a bounded secondary model fallback."""

        import time

        primary = settings.OLLAMA_MODEL

        secondary = getattr(
            settings,
            "FANZ_DM_FALLBACK_MODEL",
            "gemma3:latest",
        )

        models = list(dict.fromkeys(
            model for model in (primary, secondary)
            if model
        ))

        deadline = time.monotonic() + min(20, max_seconds)

        for model in models:
            remaining = deadline - time.monotonic()

            if remaining <= 0:
                break

            payload = {
                "model": model,
                "messages": [
                    {"role": "user", "content": prompt},
                ],
                "stream": False,
                "options": {
                    "num_predict": num_predict,
                    "temperature": 0.1,
                },
            }

            # Gemma 4 supports explicit reasoning control.
            if model.lower().startswith("gemma4"):
                payload["think"] = False

            try:
                response = requests.post(
                    settings.OLLAMA_URL,
                    json=payload,
                    timeout=min(10, remaining),
                )

                response.raise_for_status()

                data = response.json()
                content = data["message"]["content"].strip()

                if not content:
                    raise ValueError("Empty translation")

                if data.get("done_reason") == "length":
                    raise ValueError("Truncated translation")

                if validator is not None:
                    content = validator(content)

                return content

            except (
                requests.RequestException,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
            ) as exc:
                print(
                    "DM_TRANSLATION_ATTEMPT_FAILED",
                    f"| model={model}",
                    f"| error_type={type(exc).__name__}",
                )

        raise ValueError(
            "All configured DM translation models failed"
        )

    def stream_reply(self, system_prompt, history):
        import json

        payload = {
            "model": settings.OLLAMA_MODEL,
            "messages": [{"role": "system", "content": system_prompt}] + history,
            "stream": True,
            "options": {
                "num_predict": 512,
                "temperature": 0.7,
            },
        }

        response = requests.post(
            settings.OLLAMA_URL,
            json=payload,
            stream=True,
            timeout=300,
        )

        response.raise_for_status()

        for line in response.iter_lines():
            if not line:
                continue

            chunk = json.loads(line.decode("utf-8"))

            if "message" in chunk and "content" in chunk["message"]:
                yield chunk["message"]["content"]

class OpenAIProvider:
    def generate_reply(self, system_prompt, history):
        from openai import OpenAI

        client = OpenAI(api_key=settings.OPENAI_API_KEY)

        response = client.chat.completions.create(
            model=settings.OPENAI_COMPANION_MODEL,
            messages=[{"role": "system", "content": system_prompt}] + history,
            temperature=0.8,
        )

        return response.choices[0].message.content


def get_ai_provider(provider_name):
    if provider_name in {"local_ollama", "local_deepseek"}:
        return DeepSeekLocalProvider()

    if provider_name == "openai":
        return OpenAIProvider()

    raise ValueError(f"Unknown provider: {provider_name}")

