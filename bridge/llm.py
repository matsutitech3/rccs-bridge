"""LLM adapter. Providers: none | openai | anthropic.

"openai" means ANY OpenAI-compatible /v1/chat/completions server: llama.cpp's llama-server (primary target), Ollama,
vLLM, LiteLLM, OpenAI. For llama-server the model name is ignored by the server, so BRIDGE_LLM_MODEL is optional
(default "local"); only BRIDGE_LLM_BASE_URL is required.
"""
import json
import re
import time

import httpx

from . import config

DEFAULT_LOCAL_MODEL = "local"


class LLMError(RuntimeError):
    pass


def base_url() -> str:
    b = (config.LLM_BASE_URL or "").strip().rstrip("/")
    if b and re.fullmatch(r"https?://[^/]+", b):  # bare host:port -> add the conventional /v1
        b += "/v1"
    return b


def effective_model(model: str | None = None) -> str:
    return model or config.LLM_MODEL or (DEFAULT_LOCAL_MODEL if config.LLM_PROVIDER == "openai" else "")


def available(task: str | None = None) -> bool:
    if task:
        from . import aiproviders
        if aiproviders.routed(task):
            return True
    if config.LLM_PROVIDER == "openai":
        return bool(base_url())
    if config.LLM_PROVIDER == "anthropic":
        return bool(config.LLM_API_KEY and config.LLM_MODEL)
    return False


def describe(task: str | None = None) -> dict:
    """Which model really runs a task: the provider the user routed it to (AI models tab), else the .env model, else none (heuristic).
    The header chip, the progress bars and the stored match all use this, so the screen never names a model that is not the one working."""
    if task:
        from . import aiproviders
        p = aiproviders.routed(task)
        if p:
            return {"source": "routed", "provider": p["label"], "model": p.get("model") or "", "external": aiproviders.is_external(p["base_url"]),
                    "name": f'{p["label"]} · {p.get("model") or "default model"}'}
    if config.LLM_PROVIDER in ("openai", "anthropic") and available():
        m = effective_model()
        ext = config.LLM_PROVIDER == "anthropic"
        if not ext:
            from . import aiproviders
            ext = aiproviders.is_external(base_url())
        return {"source": ".env", "provider": config.LLM_PROVIDER, "model": m, "external": ext, "name": f"{'local model' if not ext else config.LLM_PROVIDER} · {m}"}
    return {"source": "none", "provider": "", "model": "", "external": False, "name": "no AI model (heuristic)"}


def _extra_body() -> dict:
    if not config.LLM_EXTRA_BODY.strip():
        return {}
    try:
        v = json.loads(config.LLM_EXTRA_BODY)
        return v if isinstance(v, dict) else {}
    except json.JSONDecodeError as e:
        raise LLMError(f"BRIDGE_LLM_EXTRA_BODY is not valid JSON: {e}") from e


def _strip_reasoning(text: str) -> str:
    """Remove <think>...</think> blocks (Qwen/DeepSeek-style reasoning) so braces inside thoughts are not parsed."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I)
    if "</think>" in text:  # opening tag was consumed by the chat template
        text = text.split("</think>", 1)[1]
    return text.strip()


def _extract_json(text: str):
    text = _strip_reasoning(text)
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    s, e = text.find("{"), text.rfind("}")
    if s >= 0 and e > s:
        try:
            return json.loads(text[s:e + 1])
        except Exception as ex:
            raise LLMError(f"model returned invalid JSON: {ex}") from ex
    raise LLMError("model returned no JSON object (reasoning model out of tokens? raise BRIDGE_LLM_MAX_TOKENS "
                   "or disable thinking via BRIDGE_LLM_EXTRA_BODY)")


def _post_openai(c: httpx.Client, payload: dict) -> str:
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY or 'none'}"}
    url = base_url() + "/chat/completions"
    r = c.post(url, headers=headers, json=payload)
    if r.status_code == 400 and "response_format" in payload:  # server/model without JSON mode: retry plainly
        payload = {k: v for k, v in payload.items() if k != "response_format"}
        r = c.post(url, headers=headers, json=payload)
    r.raise_for_status()
    msg = r.json()["choices"][0]["message"]
    content = msg.get("content") or ""
    if not content.strip() and msg.get("reasoning_content"):  # llama-server --reasoning-format deepseek, out of tokens
        raise LLMError("model produced only reasoning and no answer; raise BRIDGE_LLM_MAX_TOKENS or disable thinking")
    return content


def chat_json(system: str, user: str, model: str | None = None, max_tokens: int | None = None, task: str | None = None) -> dict:
    if task:  # the user may have routed this task to a registered provider (Settings -> AI models)
        from . import aiproviders
        p = aiproviders.routed(task)
        if p:
            try:
                txt, _ = aiproviders.complete(p, system + "\nReply with a single JSON object only.", user, max_tokens=max_tokens, json_mode=True)
            except aiproviders.ProviderError as e:
                raise LLMError(f"{p['label']}: {e}") from e
            return _extract_json(txt)
    if not available():
        raise LLMError("LLM not configured")
    model = effective_model(model)
    max_tokens = max_tokens or config.LLM_MAX_TOKENS
    try:
        with httpx.Client(timeout=config.LLM_TIMEOUT) as c:
            if config.LLM_PROVIDER == "anthropic":
                r = c.post((config.LLM_BASE_URL or "https://api.anthropic.com").rstrip("/") + "/v1/messages",
                           headers={"x-api-key": config.LLM_API_KEY, "anthropic-version": "2023-06-01"},
                           json={"model": model, "max_tokens": max_tokens, "system": system,
                                 "messages": [{"role": "user", "content": user}]})
                r.raise_for_status()
                txt = "".join(b.get("text", "") for b in r.json()["content"])
            else:
                payload = {"model": model, "max_tokens": max_tokens, "temperature": 0.2,
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
                if config.LLM_JSON_MODE:
                    payload["response_format"] = {"type": "json_object"}
                payload.update(_extra_body())
                txt = _post_openai(c, payload)
    except httpx.HTTPError as e:
        raise LLMError(f"LLM request failed: {type(e).__name__}: {e}") from e
    return _extract_json(txt)


def ping() -> dict:
    """Connectivity diagnostic: list models (if the server offers it) and run one tiny completion."""
    out = {"provider": config.LLM_PROVIDER, "base_url": base_url() or None, "configured": available(), "model": effective_model() or None}
    if not available():
        out["error"] = "not configured: set BRIDGE_LLM_PROVIDER=openai and BRIDGE_LLM_BASE_URL in .env"
        return out
    t0 = time.time()
    try:
        if config.LLM_PROVIDER == "openai":
            with httpx.Client(timeout=15) as c:
                try:
                    r = c.get(base_url() + "/models", headers={"Authorization": f"Bearer {config.LLM_API_KEY or 'none'}"})
                    if r.status_code == 200:
                        out["server_models"] = [m.get("id") for m in r.json().get("data", [])][:10]
                except httpx.HTTPError:
                    pass
        res = chat_json('Reply with only this JSON: {"ok": true}', "ping", max_tokens=256)
        out.update(ok=bool(res), seconds=round(time.time() - t0, 1), reply=res)
    except LLMError as e:
        out.update(ok=False, seconds=round(time.time() - t0, 1), error=str(e))
        if "ConnectError" in str(e) or "ConnectTimeout" in str(e):
            out["hint"] = ("Container cannot reach the server. Use http://host.docker.internal:<port>/v1 for a server on this PC; "
                           "if it still fails start llama-server with --host 0.0.0.0 and check the Windows firewall.")
    return out
