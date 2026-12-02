"""Registry of external (and local) AI providers whose API keys the user registers in the UI.

Two wire protocols cover everything: "openai" (any OpenAI-compatible /chat/completions: OpenAI, Google Gemini, Mistral, xAI, DeepSeek,
Groq, OpenRouter, Ollama, llama.cpp, vLLM...) and "anthropic" (/v1/messages). Keys live in the SQLite DB on the Docker volume
(or as `env:NAME` to read an environment variable) and are never returned by the API. Nothing is sent to a provider except on an
explicit user action (Ask, Test) or for a task the user has routed to it (Settings -> AI models -> Task routing).
"""
import ipaddress
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import httpx

from . import config, db, llm

PRESETS = [
    dict(preset="anthropic", label="Anthropic Claude", kind="anthropic", base_url="https://api.anthropic.com", key_url="https://console.anthropic.com/settings/keys"),
    dict(preset="openai", label="OpenAI", kind="openai", base_url="https://api.openai.com/v1", key_url="https://platform.openai.com/api-keys"),
    dict(preset="gemini", label="Google Gemini", kind="openai", base_url="https://generativelanguage.googleapis.com/v1beta/openai", key_url="https://aistudio.google.com/apikey"),
    dict(preset="mistral", label="Mistral", kind="openai", base_url="https://api.mistral.ai/v1", key_url="https://console.mistral.ai/api-keys"),
    dict(preset="xai", label="xAI Grok", kind="openai", base_url="https://api.x.ai/v1", key_url="https://console.x.ai"),
    dict(preset="deepseek", label="DeepSeek", kind="openai", base_url="https://api.deepseek.com/v1", key_url="https://platform.deepseek.com/api_keys"),
    dict(preset="groq", label="Groq", kind="openai", base_url="https://api.groq.com/openai/v1", key_url="https://console.groq.com/keys"),
    dict(preset="openrouter", label="OpenRouter (one key, many models)", kind="openai", base_url="https://openrouter.ai/api/v1", key_url="https://openrouter.ai/keys"),
    dict(preset="llamacpp", label="llama.cpp on this PC", kind="openai", base_url="http://host.docker.internal:8082/v1", key_url=""),
    dict(preset="ollama", label="Ollama on this PC", kind="openai", base_url="http://host.docker.internal:11434/v1", key_url=""),
    dict(preset="custom", label="Custom OpenAI-compatible endpoint", kind="openai", base_url="", key_url=""),
]
TASKS = {
    "match_plan": "Match: R&D topic and plan text",
    "match_judge": "Match: S / I / F / St scoring and justification",
    "team_direction": "Team research-direction summary",
    "hypotheses": "Company need hypotheses (grade E, synthesized)",
}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}


class ProviderError(RuntimeError):
    pass


def is_external(base_url: str) -> bool:
    host = (urlparse(base_url or "").hostname or "").lower()
    if not host or host in _LOCAL_HOSTS or host.endswith(".localhost"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback)
    except ValueError:
        return True


def effective_kind(kind: str, base_url: str) -> str:
    """api.anthropic.com only speaks Anthropic's own protocol, whatever the form says."""
    host = (urlparse(base_url or "").hostname or "").lower()
    return "anthropic" if host == "api.anthropic.com" or host.endswith(".anthropic.com") else kind


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "provider"


def _key(p: dict) -> str:
    k = p.get("api_key") or ""
    return os.environ.get(k[4:], "") if k.startswith("env:") else k


def public(p: dict) -> dict:
    k = p.get("api_key") or ""
    return {"id": p["id"], "label": p["label"], "kind": p["kind"], "base_url": p["base_url"], "model": p.get("model") or "",
            "enabled": bool(p.get("enabled", 1)), "notes": p.get("notes") or "", "external": is_external(p["base_url"]),
            "key_set": bool(_key(p)), "key_hint": k if k.startswith("env:") else (("…" + k[-4:]) if k else ""), "builtin": bool(p.get("builtin"))}


def _builtin() -> list[dict]:
    """The provider configured in .env (BRIDGE_LLM_*), shown read-only so it can be asked and routed like any other."""
    if not llm.available():
        return []
    kind = "anthropic" if config.LLM_PROVIDER == "anthropic" else "openai"
    return [dict(id="default", label="Default (.env / local LLM)", kind=kind, base_url=(llm.base_url() or config.LLM_BASE_URL or "https://api.anthropic.com"),
                 model=llm.effective_model(), api_key="", enabled=1, notes="configured in .env", builtin=True)]


def _stored() -> list[dict]:
    with db.db() as con:
        rows = db.rows(con, "SELECT * FROM ai_providers ORDER BY created_at")
    for r in rows:  # entries saved before this rule existed are corrected on the fly
        r["kind"] = effective_kind(r["kind"], r["base_url"])
    return rows


def get(pid: str) -> dict | None:
    for p in _builtin() + _stored():
        if p["id"] == pid:
            return p
    return None


def list_public() -> list[dict]:
    return [public(p) for p in _builtin() + _stored()]


def upsert(body: dict) -> dict:
    kind = effective_kind(body.get("kind", "openai"), body.get("base_url", ""))
    if kind not in ("openai", "anthropic"):
        raise ValueError("kind must be 'openai' (OpenAI-compatible) or 'anthropic'")
    label = (body.get("label") or "").strip()
    base = (body.get("base_url") or "").strip().rstrip("/")
    if not label or not re.match(r"https?://", base):
        raise ValueError("label and a base_url starting with http(s):// are required")
    pid = body.get("id") or _slug(label)
    if pid == "default":
        raise ValueError("'default' is reserved for the .env provider")
    with db.db() as con:
        ex = con.execute("SELECT * FROM ai_providers WHERE id=?", (pid,)).fetchone()
        key = ex["api_key"] if ex else ""
        if body.get("clear_key"):
            key = ""
        elif (body.get("api_key") or "").strip():
            key = body["api_key"].strip()
        if not ex and not key and body.get("copy_key_from"):  # one key, several models: reuse the key of another registered provider
            src = get(body["copy_key_from"])
            key = (src or {}).get("api_key") or ""
        if not ex:
            n = 1
            while con.execute("SELECT 1 FROM ai_providers WHERE id=?", (pid,)).fetchone():
                n += 1
                pid = f'{_slug(label)}-{n}'
        con.execute("INSERT OR REPLACE INTO ai_providers(id,label,kind,base_url,model,api_key,enabled,notes,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (pid, label, kind, base, (body.get("model") or "").strip(), key, int(body.get("enabled", True)), body.get("notes", ""),
                     ex["created_at"] if ex else db.now()))
    return public(get(pid))


def delete(pid: str) -> bool:
    with db.db() as con:
        n = con.execute("DELETE FROM ai_providers WHERE id=?", (pid,)).rowcount
        con.execute("DELETE FROM ai_routing WHERE provider_id=?", (pid,))
        con.execute("DELETE FROM settings WHERE key=?", (_cache_key(pid),))
    return bool(n)


# ---------------------------------------------------------------------------------------------- calls
def _text_openai(c: httpx.Client, p: dict, system: str, user: str, max_tokens: int, json_mode: bool) -> tuple[str, dict]:
    url = p["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {_key(p) or 'none'}"}
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
    payload = {"model": p.get("model") or "local", "messages": msgs, "max_tokens": max_tokens}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    for _ in range(3):  # adapt to provider quirks instead of failing: unsupported response_format / max_tokens naming
        r = c.post(url, headers=headers, json=payload)
        body = r.text.lower()
        if r.status_code == 400 and "response_format" in payload and "response_format" in body:
            payload.pop("response_format")
        elif r.status_code == 400 and "max_completion_tokens" in body and "max_tokens" in payload:
            payload["max_completion_tokens"] = payload.pop("max_tokens")
        elif r.status_code == 400 and "temperature" in payload:
            payload.pop("temperature")
        else:
            break
    if r.status_code >= 400:
        raise ProviderError(f"HTTP {r.status_code}: {r.text[:300]}")
    j = r.json()
    msg = j["choices"][0]["message"]
    return msg.get("content") or "", {"usage": j.get("usage")}


def _text_anthropic(c: httpx.Client, p: dict, system: str, user: str, max_tokens: int) -> tuple[str, dict]:
    base = p["base_url"].rstrip("/")
    base = base[:-3] if base.endswith("/v1") else base
    payload = {"model": p.get("model"), "max_tokens": max_tokens, "messages": [{"role": "user", "content": user}]}
    if system:
        payload["system"] = system
    r = c.post(base + "/v1/messages", headers={"x-api-key": _key(p), "anthropic-version": "2023-06-01"}, json=payload)
    if r.status_code >= 400:
        raise ProviderError(f"HTTP {r.status_code}: {r.text[:300]}")
    j = r.json()
    return "".join(b.get("text", "") for b in j.get("content", [])), {"usage": j.get("usage")}


def complete(p: dict, system: str, user: str, *, max_tokens: int | None = None, json_mode: bool = False, client: httpx.Client | None = None) -> tuple[str, dict]:
    if not p.get("model") and p["kind"] == "anthropic":
        raise ProviderError("model name is required for this provider")
    max_tokens = max_tokens or config.LLM_MAX_TOKENS
    timeout = config.LLM_TIMEOUT if not is_external(p["base_url"]) else 180
    c = client or httpx.Client(timeout=timeout)
    try:
        if p["id"] == "default":  # .env provider: reuse the exact existing code path (extra body, JSON mode quirks)
            return _default_text(c, system, user, max_tokens), {}
        return (_text_anthropic(c, p, system, user, max_tokens) if p["kind"] == "anthropic" else _text_openai(c, p, system, user, max_tokens, json_mode))
    except httpx.HTTPError as e:
        raise ProviderError(f"{type(e).__name__}: {e}") from e
    finally:
        if client is None:
            c.close()


def _default_text(c: httpx.Client, system: str, user: str, max_tokens: int) -> str:
    if config.LLM_PROVIDER == "anthropic":
        r = c.post((config.LLM_BASE_URL or "https://api.anthropic.com").rstrip("/") + "/v1/messages",
                   headers={"x-api-key": config.LLM_API_KEY, "anthropic-version": "2023-06-01"},
                   json={"model": config.LLM_MODEL, "max_tokens": max_tokens, "system": system, "messages": [{"role": "user", "content": user}]})
        if r.status_code >= 400:
            raise ProviderError(f"HTTP {r.status_code}: {r.text[:300]}")
        return "".join(b.get("text", "") for b in r.json()["content"])
    payload = {"model": llm.effective_model(), "max_tokens": max_tokens, "temperature": 0.2,
               "messages": ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]}
    payload.update(llm._extra_body())
    try:
        return llm._post_openai(c, payload)
    except (httpx.HTTPError, llm.LLMError) as e:
        raise ProviderError(str(e)) from e


def ask(prompt: str, provider_ids: list[str], system: str = "", max_tokens: int | None = None, client_factory=None, models: dict | None = None) -> list[dict]:
    """Send the same prompt to several providers in parallel and return one result per provider (errors are per provider)."""
    ps = []
    for pid in provider_ids:
        p = get(pid)
        if not p:
            ps.append({"id": pid, "label": pid, "error": "unknown provider"})
        elif not p.get("enabled", 1):
            ps.append({"id": pid, "label": p["label"], "error": "provider is disabled"})
        else:
            ov = ((models or {}).get(pid) or "").strip()
            ps.append({**p, "model": ov} if ov and not p.get("builtin") else p)

    def one(p: dict) -> dict:
        if "error" in p:
            return {"provider": p["id"], "label": p["label"], "ok": False, "error": p["error"]}
        t0 = time.time()
        try:
            text, meta = complete(p, system, prompt, max_tokens=max_tokens, client=client_factory(p) if client_factory else None)
            return {"provider": p["id"], "label": p["label"], "model": p.get("model"), "ok": True, "text": _strip(text), "seconds": round(time.time() - t0, 1),
                    "usage": meta.get("usage"), "external": is_external(p["base_url"])}
        except ProviderError as e:
            return {"provider": p["id"], "label": p["label"], "model": p.get("model"), "ok": False, "error": str(e), "seconds": round(time.time() - t0, 1)}

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(ps)))) as ex:
        return list(ex.map(one, ps))


def _strip(t: str) -> str:
    return llm._strip_reasoning(t or "")


def test(pid: str) -> dict:
    p = get(pid)
    if not p:
        return {"ok": False, "error": "unknown provider"}
    r = ask("Reply with the single word: ok", [pid], max_tokens=256)[0]
    if r["ok"]:
        r["reply"] = r.pop("text")[:80]
    return r


_NON_CHAT = re.compile(r"embed|whisper|tts|dall-e|moderation|transcribe|realtime|audio|image|rerank|guard|speech|sora", re.I)


def _date(v) -> str:
    if isinstance(v, (int, float)) and v > 1e8:
        return time.strftime("%Y-%m-%d", time.gmtime(v if v < 1e11 else v / 1000))
    return str(v)[:10] if v else ""


def _first(*vals):
    return next((v for v in vals if v not in (None, "", 0)), None)


def _price(m: dict) -> str:
    pr = m.get("pricing") or {}
    try:  # OpenRouter-style: USD per token as strings
        a, b = float(pr["prompt"]) * 1e6, float(pr["completion"]) * 1e6
        return f"${a:g} in / ${b:g} out per 1M tok"
    except (KeyError, TypeError, ValueError):
        return ""


def parse_models(data) -> list[dict]:
    """Normalise the model list of any provider (Anthropic, OpenAI, Gemini, OpenRouter, Ollama, llama.cpp...) into
    [{id, name, context, created, owner, description, price, chat}], chat models first, newest first."""
    items = data.get("data") if isinstance(data, dict) else data
    if items is None and isinstance(data, dict):
        items = data.get("models")
    out, seen = [], set()
    for m in items or []:
        m = {"id": m} if isinstance(m, str) else m
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("name") or m.get("model") or "")
        mid = mid[7:] if mid.startswith("models/") else mid
        if not mid or mid in seen:
            continue
        seen.add(mid)
        name = _first(m.get("display_name"), m.get("displayName"), m.get("name") if m.get("id") and m.get("name") != m.get("id") else None) or ""
        meta, top = m.get("meta") or {}, m.get("top_provider") or {}
        ctx = _first(m.get("context_length"), m.get("input_token_limit"), m.get("inputTokenLimit"), m.get("max_context_length"),
                     m.get("context_window"), top.get("context_length"), meta.get("n_ctx_train"))
        methods = m.get("supported_generation_methods") or m.get("supportedGenerationMethods")
        chat = not _NON_CHAT.search(mid) and (methods is None or "generateContent" in methods)
        out.append({"id": mid, "name": str(name) if name and name != mid else "", "context": int(ctx) if isinstance(ctx, (int, float)) else None,
                    "created": _date(_first(m.get("created"), m.get("created_at"))), "owner": str(m.get("owned_by") or ""),
                    "description": str(m.get("description") or "")[:200], "price": _price(m), "chat": chat})
    out.sort(key=lambda x: x["id"])
    out.sort(key=lambda x: x["created"], reverse=True)
    out.sort(key=lambda x: not x["chat"])
    return out


def fetch_models(kind: str, base_url: str, key: str, client: httpx.Client | None = None, timeout: float = 20) -> dict:
    """Ask a provider which models it offers. Only the key and the model-list request go to the provider."""
    if not re.match(r"https?://", base_url or ""):
        return {"ok": False, "error": "base URL must start with http(s)://", "models": []}
    kind = effective_kind(kind, base_url)
    c = client or httpx.Client(timeout=timeout)
    try:
        if kind == "anthropic":
            base = base_url.rstrip("/")
            base = base[:-3] if base.endswith("/v1") else base
            r = c.get(base + "/v1/models", headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, params={"limit": 100})
        else:
            r = c.get(base_url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {key or 'none'}"})
        if r.status_code >= 400:
            return {"ok": False, "error": f"HTTP {r.status_code}: {r.text[:200]}", "models": []}
        models = parse_models(r.json())
        return {"ok": True, "models": models, "fetched_at": db.now()} if models else {"ok": False, "error": "the provider returned no model list", "models": []}
    except (httpx.HTTPError, ValueError) as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "models": []}
    finally:
        if client is None:
            c.close()


def _cache_key(pid: str) -> str:
    return "ai_models." + pid


def models_cached(pid: str) -> dict | None:
    with db.db() as con:
        r = con.execute("SELECT value FROM settings WHERE key=?", (_cache_key(pid),)).fetchone()
    try:
        return json.loads(r["value"]) if r else None
    except ValueError:
        return None


def _cache_put(pid: str, res: dict) -> None:
    with db.db() as con:
        con.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (_cache_key(pid), json.dumps(res), time.time()))


def _shape(res: dict, **extra) -> dict:
    ms = res.get("models") or []
    return {**res, "ids": [m["id"] for m in ms], **extra}


def models(pid: str, client: httpx.Client | None = None, refresh: bool = True) -> dict:
    """The model list of a registered provider. refresh=False serves the cached list when there is one."""
    p = get(pid)
    if not p:
        return {"ok": False, "error": "unknown provider", "models": [], "ids": []}
    if not refresh:
        c = models_cached(pid)
        if c and c.get("ok"):
            return _shape(c, cached=True)
    res = fetch_models(p["kind"], p["base_url"], _key(p), client=client)
    if res["ok"]:
        _cache_put(pid, res)
    return _shape(res, cached=False)


def models_draft(body: dict, client: httpx.Client | None = None) -> dict:
    """Model list for a provider that is being typed into the form (not saved yet). A blank key + an id means: use the saved key."""
    key = (body.get("api_key") or "").strip()
    key = os.environ.get(key[4:], "") if key.startswith("env:") else key
    saved = get(body["id"]) if body.get("id") else None
    if not key and saved:
        key = _key(saved)
    res = fetch_models(body.get("kind", "openai"), (body.get("base_url") or "").strip(), key, client=client, timeout=15)
    if res["ok"] and saved and saved["base_url"].rstrip("/") == (body.get("base_url") or "").strip().rstrip("/") and not saved.get("builtin"):
        _cache_put(saved["id"], res)
    return _shape(res)


def autofill_model(pid: str, client: httpx.Client | None = None) -> dict:
    """A provider was saved without a model: look its list up and pick the only chat model (local servers) or the newest chat model."""
    p = get(pid)
    if not p or p.get("model") or p.get("builtin"):
        return public(p) if p else {}
    res = fetch_models(p["kind"], p["base_url"], _key(p), client=client, timeout=8)
    if res["ok"]:
        _cache_put(pid, res)
        pick = next((m["id"] for m in res["models"] if m["chat"]), None)
        if pick:
            with db.db() as con:
                con.execute("UPDATE ai_providers SET model=? WHERE id=?", (pick, pid))
            return {**public(get(pid)), "autoselected": pick, "n_models": len(res["models"])}
    return public(get(pid))


# ---------------------------------------------------------------------------------------------- task routing
def routing() -> dict:
    with db.db() as con:
        r = {x["task"]: x["provider_id"] for x in con.execute("SELECT task, provider_id FROM ai_routing")}
    return {"tasks": TASKS, "routes": r}


def set_route(task: str, provider_id: str | None) -> None:
    if task not in TASKS:
        raise ValueError(f"unknown task {task}")
    if provider_id and not get(provider_id):
        raise ValueError("unknown provider")
    with db.db() as con:
        if provider_id:
            con.execute("INSERT OR REPLACE INTO ai_routing(task, provider_id) VALUES(?,?)", (task, provider_id))
        else:
            con.execute("DELETE FROM ai_routing WHERE task=?", (task,))


def routed(task: str) -> dict | None:
    """The provider a task is routed to, if it is enabled and usable; otherwise None (caller uses the .env default)."""
    with db.db() as con:
        r = con.execute("SELECT provider_id FROM ai_routing WHERE task=?", (task,)).fetchone()
    p = get(r["provider_id"]) if r else None
    if p and p.get("enabled", 1) and (_key(p) or not is_external(p["base_url"])) and (p.get("model") or p["kind"] == "openai"):
        return p
    return None
