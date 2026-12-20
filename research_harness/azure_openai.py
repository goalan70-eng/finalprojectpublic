"""Azure OpenAI v1 Responses, with a deployment chosen by this workspace."""
import os
import re
from urllib import request

from . import model_clients

# An API key may be sent only to a resource in Microsoft's public Azure cloud.
_ENDPOINT = re.compile(
    r"https://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.(?:openai\.azure\.com|services\.ai\.azure\.com))"
    r"(?:/openai(?:/v1(?:/responses)?)?)?/?", re.ASCII | re.IGNORECASE)
_DEPLOYMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
FIELDS = {"endpoint", "deployment", "profile"}


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _post(url, headers, body):
    return model_clients.post(url, headers, body, opener=request.build_opener(_NoRedirect()).open,
                              report_detail=False)


class AzureOpenAI(model_clients.OpenAI):
    def __init__(self, endpoint, deployment, key, profile="default", effort="low", *, send=None):
        match = _ENDPOINT.fullmatch(endpoint) if isinstance(endpoint, str) else None
        if not match:
            raise ValueError("azure_endpoint")
        if not isinstance(deployment, str) or not _DEPLOYMENT.fullmatch(deployment):
            raise ValueError("azure_deployment")
        if profile not in ("default", "gpt-6-luna"):
            raise ValueError("azure_profile")
        if not isinstance(key, str) or not re.fullmatch(r"[\x21-\x7e]{20,400}", key):
            raise ValueError("invalid_connection")
        provider = model_clients.Provider("azure", "AZURE_OPENAI_API_KEY", deployment,
                                         f"https://{match[1].lower()}/openai/v1/responses")
        super().__init__(provider, key, deployment, effort, send or _post)
        self.profile = profile

    @property
    def luna_assist(self):
        return self.profile == "gpt-6-luna"

    local_lookup = compact_evidence = luna_assist

    def _responses(self, body):
        # Azure routes by deployment name. Never guess capabilities from an arbitrary alias.
        if not self.luna_assist:
            body.pop("reasoning", None)
        response = self._send(self.provider.url, {"api-key": self._key}, body)
        if not isinstance(response, dict) or response.get("error") or response.get("status") in (
                "failed", "cancelled", "queued", "in_progress") or not isinstance(response.get("output"), list):
            raise model_clients.ModelError("invalid_response")
        return response


def from_environment(deployment=None, effort="low", environ=None, *, send=None):
    env = os.environ if environ is None else environ
    return AzureOpenAI(env.get("AZURE_OPENAI_ENDPOINT"), deployment or env.get("AZURE_OPENAI_DEPLOYMENT"),
                       env.get("AZURE_OPENAI_API_KEY"), env.get("AZURE_OPENAI_PROFILE", "default"), effort, send=send)
