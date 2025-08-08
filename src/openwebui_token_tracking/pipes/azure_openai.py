import os
import requests
import json
from pydantic import BaseModel, Field
from typing import Generator, Any, Tuple
from openwebui_token_tracking.pipes.base_tracked_pipe import (
    BaseTrackedPipe,
    RequestError,
    TokenCount,
)

import logging


class AzureOpenaiTrackedPipe(BaseTrackedPipe):
    """
    Azure OpenAI-specific implementation of the BaseTrackedPipe for handling API requests
    to Azure OpenAI endpoints with token tracking.
    """

    class Valves(BaseModel):
        AZURE_API_KEY: str = Field(
            default="",
            description="API key for authenticating requests to Azure OpenAI API.",
        )
        AZURE_API_BASE_URL: str = Field(
            default="",
            description="Base URL for Azure OpenAI endpoint (e.g. https://<resource>.openai.azure.com)",
        )
        API_VERSION: str = Field(
            default="2023-05-15",
            description="API version for Azure OpenAI.",
        )
        DEBUG: bool = Field(default=False)

    def __init__(self):
        self.logger = logging.getLogger(__name__)
        self.valves = self.Valves(
            **{
                "AZURE_API_KEY": os.getenv("AZURE_OPENAI_API_KEY", ""),
                "AZURE_API_BASE_URL": os.getenv("AZURE_OPENAI_API_BASE_URL", ""),
                "API_VERSION": os.getenv("AZURE_OPENAI_API_VERSION", "2023-05-15"),
            }
        )
        super().__init__(provider="azure", url="")

    def _headers(self) -> dict:
        return {
            "api-key": self.valves.AZURE_API_KEY,
            "Content-Type": "application/json",
        }

    def _payload(self, model_id: str, body: dict) -> dict:
        # Azure expects OpenAI-compatible payload, but model is set by deployment name
        payload = {**body, "model": model_id}
        return payload
    
    def _get_url(self, deployment_name: str) -> str:
        base = self.valves.AZURE_API_BASE_URL.rstrip("/")
        version = self.valves.API_VERSION
        url = f"{base}/openai/deployments/{deployment_name}/chat/completions?api-version={version}"

        self.logger.debug(f"Built URL: {url}")

        return url

    def _make_stream_request(
        self, headers: dict, payload: dict
    ) -> Tuple[TokenCount, Generator[Any, None, None]]:
        tokens = TokenCount()

        def generate_stream():
            deployment_name = payload["model"]
            url = self._get_url(deployment_name)
            stream_payload = {**payload, "stream": True}
            with requests.post(
                url,
                headers=headers,
                json=stream_payload,
                stream=True,
                timeout=(3.05, 60),
            ) as response:
                if response.status_code != 200:
                    raise RequestError(
                        f"HTTP Error {response.status_code}: {response.text}"
                    )
                for line in response.iter_lines():
                    if line:
                        line = line.decode("utf-8")
                        if line.startswith("data: "):
                            try:
                                data = json.loads(line[6:])
                                if data.get("usage"):
                                    tokens.prompt_tokens = data["usage"].get(
                                        "prompt_tokens"
                                    )
                                    tokens.response_tokens = data["usage"].get(
                                        "completion_tokens"
                                    )
                                if "choices" in data and data["choices"]:
                                    delta = data["choices"][0].get("delta", {})
                                    if "content" in delta:
                                        yield delta["content"]
                            except Exception:
                                yield line

        return tokens, generate_stream()

    def _make_non_stream_request(
        self, headers: dict, payload: dict
    ) -> Tuple[TokenCount, Any]:
        deployment_name = payload["model"]
        url = self._get_url(deployment_name)
        response = requests.post(url, headers=headers, json=payload, timeout=(3.05, 60))
        if response.status_code != 200:
            raise RequestError(f"HTTP Error {response.status_code}: {response.text}")
        res = response.json()
        tokens = TokenCount()
        tokens.prompt_tokens = res["usage"].get("prompt_tokens")
        tokens.response_tokens = res["usage"].get("completion_tokens")
        return tokens, res["choices"][0]["message"]["content"]

    def pipe(self, body, __user__, __metadata__):
        model = __metadata__["model"]
        model_info = model.get("info", None)
        if model_info is None and "base_model_id" in model:
            model_info = model
        if model_info and model_info.get("base_model_id", None) is not None:
            model_id = model_info["base_model_id"].replace(
                self.provider + BaseTrackedPipe.MODEL_ID_PREFIX, "", 1
            )
        else:
            model_id = model["id"].replace(
                self.provider + BaseTrackedPipe.MODEL_ID_PREFIX, "", 1
            )

        self.logger.debug(
            f"Using model {model_id} with Azure OpenAI."
        )
        patched_body = dict(body)
        patched_body["model"] = model_id
        return super().pipe(patched_body, __user__, __metadata__)
