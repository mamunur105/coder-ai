"""Download one consented model through the local Ollama API."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from coder_ai.core.ollama_client import OllamaClient

DOWNLOAD_OK = "success"
DOWNLOAD_FAILED = "failed"
DOWNLOAD_INTERRUPTED = "interrupted"

ProgressCallback = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class DownloadResult:
    """The outcome of one download attempt."""

    model: str
    status: str
    error: str | None = None

    @property
    def ok(self) -> bool:
        """Return True only if Ollama reported success."""
        return self.status == DOWNLOAD_OK


def explain_pull_error(message: str) -> str:
    """Turn an Ollama pull error into advice for the user."""
    lowered = message.lower()
    if "no space" in lowered or "disk" in lowered:
        return f"Not enough disk space: {message}"
    if "file does not exist" in lowered or "not found" in lowered or "invalid" in lowered:
        return f"Ollama could not find this model name: {message}"
    if "connect" in lowered or "network" in lowered or "dial" in lowered or "timeout" in lowered:
        return f"Network problem while downloading: {message}"
    return message


def _response_error(error: httpx.HTTPStatusError) -> str:
    """Return Ollama's error message from a failed HTTP response."""
    try:
        detail = error.response.json().get("error")
    except (ValueError, AttributeError):
        detail = None
    return str(detail or f"HTTP {error.response.status_code}")


def download_model(client: OllamaClient, name: str, on_progress: ProgressCallback) -> DownloadResult:
    """Pull exactly one consented model; never retries, falls back or deletes anything.

    The consented download is a critical audit event: it is recorded before anything is
    pulled (AuditUnavailable is raised, and nothing downloaded, if it cannot be), and its
    outcome afterwards.
    """
    from coder_ai import audit
    from coder_ai.audit import (
        Approval,
        AuditEvent,
        Channel,
        Decision,
        ErrorSummary,
        Outcome,
        ProviderIdentity,
        Resource,
        ResourceKind,
    )

    model = audit.identifier(name)
    intent = AuditEvent("model.download", Outcome.REQUESTED, audit.USER,
                        resource=Resource(ResourceKind.MODEL, model),
                        provider=ProviderIdentity("ollama", model),
                        approval=Approval(Decision.APPROVED, channel=Channel.CLI))
    with audit.get_journal().critical(intent) as action:
        result = _pull(client, name, on_progress)
        if not result.ok:
            action.set_outcome(Outcome.FAILED, ErrorSummary(f"download_{result.status}",
                                                            result.error))
    return result


def _pull(client: OllamaClient, name: str, on_progress: ProgressCallback) -> DownloadResult:
    """Pull the model through Ollama and return what happened."""
    succeeded = False
    try:
        for event in client.pull(name):
            if "error" in event:
                return DownloadResult(name, DOWNLOAD_FAILED, explain_pull_error(str(event["error"])))
            on_progress(event)
            if event.get("status") == "success":
                succeeded = True
    except httpx.HTTPStatusError as error:
        return DownloadResult(name, DOWNLOAD_FAILED, explain_pull_error(_response_error(error)))
    except httpx.ConnectError as error:
        return DownloadResult(name, DOWNLOAD_FAILED, f"Cannot reach Ollama: {error}")
    except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ReadError) as error:
        return DownloadResult(name, DOWNLOAD_INTERRUPTED,
                              f"The download stopped before finishing: {error or type(error).__name__}")
    except (httpx.HTTPError, ValueError) as error:
        return DownloadResult(name, DOWNLOAD_FAILED, f"Unexpected reply from Ollama: {error}")

    if not succeeded:
        return DownloadResult(name, DOWNLOAD_INTERRUPTED,
                              "Ollama ended the download without reporting success.")
    return DownloadResult(name, DOWNLOAD_OK)
