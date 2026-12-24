"""Optional AI Assistant powered by local Ollama first.

Privacy guarantees:
- Completely optional; never required for ClipVault to run.
- Defaults strictly to local Ollama (http://127.0.0.1:11434).
- NEVER transmits clipboard content to any non-loopback host unless the user
  explicitly enables `ai_allow_external` AND passes `consent=True` on the call.
- Never logs clipboard text or AI prompt/response payloads.
- Supports request cancellation via threading.Event.
"""

from __future__ import annotations

import http.client
import json
import threading
import urllib.parse
from typing import Any, Optional

from .config import DEFAULT_OLLAMA_URL

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

AI_ACTIONS: dict[str, dict[str, str]] = {
    "summarize": {
        "label": "Summarize",
        "instruction": "Summarize the following content concisely in clear sentences.",
    },
    "explain": {
        "label": "Explain",
        "instruction": "Explain clearly what the following text or code means/does. Do not execute anything.",
    },
    "rewrite": {
        "label": "Rewrite",
        "instruction": "Rewrite the following text so it is clearer, more natural, and well-structured while keeping its meaning.",
    },
    "grammar": {
        "label": "Fix Grammar",
        "instruction": "Correct grammar, spelling, and punctuation in the following text. Return only the corrected text.",
    },
    "translate": {
        "label": "Translate",
        "instruction": "Translate the following text into {target_language}. Return only the translation.",
    },
    "bullets": {
        "label": "Bullet Points",
        "instruction": "Convert the following text into concise, well-organized bullet points.",
    },
    "extract": {
        "label": "Extract Info",
        "instruction": "Extract key entities, dates, action items, links, numbers, and important facts from the following content as a clean bulleted list.",
    },
}


def is_local_endpoint(endpoint_url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(endpoint_url.strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and (parsed.hostname or "").lower() in LOOPBACK_HOSTS


def _open_connection(endpoint_url: str, timeout: float) -> tuple[http.client.HTTPConnection, str]:
    parsed = urllib.parse.urlparse(endpoint_url.strip().rstrip("/"))
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Invalid Ollama endpoint URL.")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    base_path = parsed.path.rstrip("/")
    if parsed.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(parsed.hostname, port, timeout=timeout)
    else:
        conn = http.client.HTTPConnection(parsed.hostname, port, timeout=timeout)
    return conn, base_path


class AIRequestManager:
    """Tracks cancellable in-flight AI jobs cleanly."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: dict[str, threading.Event] = {}

    def register(self, request_id: str) -> threading.Event:
        ev = threading.Event()
        with self._lock:
            self._active[request_id] = ev
        return ev

    def cancel(self, request_id: str) -> bool:
        with self._lock:
            ev = self._active.get(request_id)
            if ev:
                ev.set()
                return True
            return False

    def finish(self, request_id: str) -> None:
        with self._lock:
            self._active.pop(request_id, None)


def check_ollama_status(endpoint_url: str = DEFAULT_OLLAMA_URL, timeout: float = 1.8) -> dict[str, Any]:
    """Check if local Ollama is reachable and list installed models."""
    endpoint = (endpoint_url or DEFAULT_OLLAMA_URL).strip().rstrip("/")
    is_local = is_local_endpoint(endpoint)
    conn = None
    try:
        conn, base_path = _open_connection(endpoint, timeout=timeout)
        conn.request("GET", f"{base_path}/api/tags")
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        if resp.status != 200:
            return {
                "available": False,
                "online": False,
                "is_local": is_local,
                "endpoint": endpoint,
                "models": [],
                "error": f"Ollama returned HTTP {resp.status}.",
                "actions": [{"id": k, "label": v["label"]} for k, v in AI_ACTIONS.items()],
            }
        data = json.loads(raw)
        models = [m.get("name") for m in data.get("models", []) if m.get("name")]
        return {
            "available": bool(models),
            "online": True,
            "is_local": is_local,
            "endpoint": endpoint,
            "models": models,
            "error": None if models else "Ollama is running, but no models are pulled yet (e.g., `ollama pull llama3.2`).",
            "actions": [{"id": k, "label": v["label"]} for k, v in AI_ACTIONS.items()],
        }
    except Exception:
        return {
            "available": False,
            "online": False,
            "is_local": is_local,
            "endpoint": endpoint,
            "models": [],
            "error": "Ollama is offline or not installed. Start Ollama locally (https://ollama.com) to enable optional AI actions.",
            "actions": [{"id": k, "label": v["label"]} for k, v in AI_ACTIONS.items()],
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def build_prompt(action: str, content: str, target_language: str = "English") -> str:
    spec = AI_ACTIONS.get(action)
    if not spec:
        raise ValueError(f"Unsupported AI action: {action}")
    instruction = spec["instruction"].format(target_language=(target_language or "English").strip()[:40])
    # Clip extreme payloads to keep local memory bounded
    clipped = content[:24000]
    return f"{instruction}\n\n---\n{clipped}\n---"


def run_ollama_action(
    action: str,
    content: str,
    model: str,
    endpoint_url: str = DEFAULT_OLLAMA_URL,
    target_language: str = "English",
    allow_external: bool = False,
    consent: bool = False,
    cancel_event: Optional[threading.Event] = None,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Run an optional AI action using streaming Ollama JSON lines so cancellation is responsive."""
    if action not in AI_ACTIONS:
        return {"ok": False, "status": "error", "error": f"Unknown AI action: {action}"}
    if not content or not content.strip():
        return {"ok": False, "status": "error", "error": "No text content available for AI processing."}
    if not model or not model.strip():
        return {"ok": False, "status": "error", "error": "Select an Ollama model in Settings or the AI panel."}

    endpoint = (endpoint_url or DEFAULT_OLLAMA_URL).strip().rstrip("/")
    local = is_local_endpoint(endpoint)

    # Hard privacy gate: NEVER send clipboard content outside localhost without explicit consent!
    if not local and not (allow_external and consent):
        return {
            "ok": False,
            "status": "consent_required",
            "error": (
                "Blocked: this AI endpoint is not local (127.0.0.1/localhost). "
                "Enable external AI in Settings AND explicitly confirm sending this clip before proceeding."
            ),
        }

    prompt = build_prompt(action, content, target_language=target_language)
    payload = json.dumps(
        {
            "model": model.strip(),
            "prompt": prompt,
            "stream": True,
        }
    ).encode("utf-8")

    conn = None
    try:
        conn, base_path = _open_connection(endpoint, timeout=timeout)
        conn.request(
            "POST",
            f"{base_path}/api/generate",
            body=payload,
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        if resp.status != 200:
            err_body = resp.read(512).decode("utf-8", errors="replace").strip()
            return {"ok": False, "status": "error", "error": f"Ollama HTTP {resp.status}: {err_body}"}

        chunks: list[str] = []
        while True:
            if cancel_event and cancel_event.is_set():
                return {"ok": False, "status": "cancelled", "error": "AI request cancelled."}
            line = resp.readline()
            if not line:
                break
            try:
                evt = json.loads(line.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if evt.get("error"):
                return {"ok": False, "status": "error", "error": str(evt["error"])}
            token = evt.get("response")
            if token:
                chunks.append(token)
            if evt.get("done"):
                break

        return {
            "ok": True,
            "status": "done",
            "action": action,
            "model": model.strip(),
            "is_local": local,
            "result": "".join(chunks).strip(),
        }
    except (ConnectionRefusedError, OSError, TimeoutError):
        return {
            "ok": False,
            "status": "offline",
            "error": "Could not reach Ollama. Ensure Ollama is running locally (`ollama serve`).",
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
