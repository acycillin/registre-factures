"""Talking to the model server (Ollama native API, or any OpenAI-compatible server such as vLLM)."""
import base64
import json
import re
import time
import urllib.error
import urllib.request

from .config import SETTINGS


class ModelError(RuntimeError):
    pass


def _base(endpoint):
    url = endpoint.rstrip("/")
    for tail in ("/api/chat", "/v1/chat/completions", "/chat/completions", "/v1"):
        if url.endswith(tail):
            return url[: -len(tail)]
    return url


def _post(url, body, timeout, api_key=None):
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def chat(model, prompt, images=(), schema=None, num_ctx=None, think=None, max_tokens=None):
    """One request. images: list of PNG bytes. schema: JSON schema the answer must follow (or None for free text).
    Network/server errors are retried; a 4xx (wrong model name ...) stops at once."""
    llm = SETTINGS["llm"]
    base = _base(llm["endpoint"])
    b64 = [base64.b64encode(i).decode() for i in images]
    if llm["backend"] == "ollama":
        url = base + "/api/chat"
        options = {"temperature": 0}
        if num_ctx:
            options["num_ctx"] = num_ctx
        if max_tokens:
            options["num_predict"] = max_tokens
        msg = {"role": "user", "content": prompt}
        if b64:
            msg["images"] = b64
        body = {"model": model, "stream": False, "options": options, "messages": [msg],
                "keep_alive": llm.get("keep_alive", "30m")}
        if schema:
            body["format"] = schema
        if think is not None:
            body["think"] = think
    else:
        url = base + "/v1/chat/completions"
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + x}} for x in b64]
        body = {"model": model, "temperature": 0, "messages": [{"role": "user", "content": content}]}
        if max_tokens:
            body["max_tokens"] = max_tokens
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
    last = None
    for attempt in range(1, llm.get("retries", 3) + 1):
        try:
            reply = _post(url, body, llm["timeout_seconds"], llm.get("api_key"))
            if llm["backend"] == "ollama":
                return reply.get("message", {}).get("content") or ""
            return reply["choices"][0]["message"].get("content") or ""
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            last = ModelError(f"HTTP {e.code} from {url} ({model}): {detail}")
            if e.code < 500:
                raise last
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = ModelError(f"cannot reach {url}: {e}")
        time.sleep(5 * attempt)
    raise last


def parse_json(text):
    """The answer as a dict, or None when it is not readable JSON."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    for candidate in (text, (re.search(r"\{.*\}", text, re.S) or [None])[0]):
        if not candidate:
            continue
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            pass
    return None


def server_status():
    """For 'run check': which models the server has."""
    llm = SETTINGS["llm"]
    base = _base(llm["endpoint"])
    try:
        if llm["backend"] == "ollama":
            with urllib.request.urlopen(base + "/api/tags", timeout=10) as r:
                return {"ok": True, "models": [m["name"] for m in json.load(r)["models"]]}
        with urllib.request.urlopen(base + "/v1/models", timeout=10) as r:
            return {"ok": True, "models": [m["id"] for m in json.load(r)["data"]]}
    except Exception as e:  # noqa: BLE001 - reported to the user as is
        return {"ok": False, "error": str(e), "models": []}
