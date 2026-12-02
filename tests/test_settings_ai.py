"""UI-editable settings, the AI provider registry, task routing and the new browse endpoints. No network: httpx MockTransport."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from bridge import aiproviders, config, db, llm, settings
from bridge.api import app

client = TestClient(app)


def test_settings_override_and_mask():
    r = client.post("/api/settings", json={"values": {"OPENALEX_API_KEY": "sk-test-1234", "WEB_DAILY_BUDGET": "7", "SEARCH_PROVIDER": "brave"}})
    assert r.status_code == 200 and set(r.json()["changed"]) == {"OPENALEX_API_KEY", "WEB_DAILY_BUDGET", "SEARCH_PROVIDER"}
    assert config.OPENALEX_API_KEY == "sk-test-1234" and config.WEB_DAILY_BUDGET == 7 and config.SEARCH_PROVIDER == "brave"
    view = {f["key"]: f for f in client.get("/api/settings").json()}
    assert view["OPENALEX_API_KEY"]["set"] and view["OPENALEX_API_KEY"]["hint"] == "…1234" and "value" not in view["OPENALEX_API_KEY"]
    assert "sk-test-1234" not in json.dumps(view)
    assert view["OPENALEX_API_KEY"]["source"] == "ui"
    assert client.get("/api/health").json()["openalex_key_set"] is True
    # clearing the override falls back to the environment value
    client.post("/api/settings", json={"values": {"OPENALEX_API_KEY": "", "WEB_DAILY_BUDGET": "", "SEARCH_PROVIDER": ""}})
    assert config.OPENALEX_API_KEY == "" and config.WEB_DAILY_BUDGET == 100 and config.SEARCH_PROVIDER == "none"


def test_settings_validation():
    assert client.post("/api/settings", json={"values": {"NOPE": "x"}}).status_code == 400
    assert client.post("/api/settings", json={"values": {"SEARCH_PROVIDER": "bing"}}).status_code == 400
    assert client.post("/api/settings", json={"values": {"WEB_DAILY_BUDGET": "abc"}}).status_code == 400


def test_settings_connection_test_never_leaks_key():
    settings.save({"OPENALEX_API_KEY": "sk-secret-9999"})
    seen = {}

    def h(req):
        seen["key"] = req.url.params.get("api_key")
        return httpx.Response(403, json={"error": "bad"})
    r = settings.test("OPENALEX_API_KEY", client=httpx.Client(transport=httpx.MockTransport(h)))
    assert seen["key"] == "sk-secret-9999" and r["ok"] is False and "rejected" in r["detail"] and "9999" not in json.dumps(r)
    settings.save({"OPENALEX_API_KEY": ""})


@pytest.fixture()
def providers():
    ids = []
    a = aiproviders.upsert({"label": "Test OpenAI", "kind": "openai", "base_url": "https://api.openai.com/v1", "model": "m1", "api_key": "sk-AAAA-1111"})
    b = aiproviders.upsert({"label": "Test Claude", "kind": "anthropic", "base_url": "https://api.anthropic.com", "model": "claude-x", "api_key": "sk-ant-2222"})
    ids = [a["id"], b["id"]]
    yield ids
    for i in ids:
        aiproviders.delete(i)


def test_provider_registry_masks_keys(providers):
    r = client.get("/api/ai/providers").json()
    mine = [p for p in r["providers"] if p["id"] in providers]
    assert len(mine) == 2 and all(p["key_set"] and p["external"] for p in mine)
    assert "AAAA" not in json.dumps(r) and "sk-ant" not in json.dumps(r) and mine[0]["key_hint"].startswith("…")
    assert {p["preset"] for p in r["presets"]} >= {"anthropic", "openai", "gemini", "ollama", "custom"}
    # editing without a key keeps the stored key; clear_key removes it
    aiproviders.upsert({"id": providers[0], "label": "Test OpenAI", "kind": "openai", "base_url": "https://api.openai.com/v1", "model": "m2"})
    assert aiproviders.get(providers[0])["api_key"] == "sk-AAAA-1111" and aiproviders.get(providers[0])["model"] == "m2"
    aiproviders.upsert({"id": providers[0], "label": "Test OpenAI", "kind": "openai", "base_url": "https://api.openai.com/v1", "clear_key": True})
    assert aiproviders.get(providers[0])["api_key"] == ""
    assert client.post("/api/ai/providers", json={"label": "x", "base_url": "ftp://bad"}).status_code == 400


def test_local_vs_external_detection():
    assert not aiproviders.is_external("http://host.docker.internal:8082/v1") and not aiproviders.is_external("http://192.168.1.5:8000/v1")
    assert aiproviders.is_external("https://api.mistral.ai/v1") and aiproviders.is_external("http://8.8.8.8/v1")


def test_ask_many_in_parallel_with_per_provider_errors(providers):
    def factory(p):
        def h(req):
            if p["kind"] == "anthropic":
                assert req.headers["x-api-key"] == "sk-ant-2222" and req.url.path == "/v1/messages"
                body = json.loads(req.content)
                assert body["system"] == "be brief" and body["model"] == "claude-x"
                return httpx.Response(200, json={"content": [{"type": "text", "text": "claude says hi"}], "usage": {"input_tokens": 5, "output_tokens": 3}})
            assert req.headers["authorization"] == "Bearer sk-AAAA-1111" and req.url.path.endswith("/chat/completions")
            return httpx.Response(401, json={"error": {"message": "invalid key"}})
        return httpx.Client(transport=httpx.MockTransport(h))
    res = aiproviders.ask("hello", providers + ["nope"], system="be brief", client_factory=factory)
    assert [r["ok"] for r in res] == [False, True, False]
    assert "401" in res[0]["error"] and res[1]["text"] == "claude says hi" and res[1]["usage"]["output_tokens"] == 3 and res[2]["error"] == "unknown provider"


def test_openai_quirks_are_adapted(providers):
    calls = []

    def h(req):
        b = json.loads(req.content)
        calls.append(sorted(b))
        if "max_tokens" in b:
            return httpx.Response(400, text='{"error":"Unsupported parameter: max_tokens. Use max_completion_tokens"}')
        return httpx.Response(200, json={"choices": [{"message": {"content": "<think>x</think>fine"}}]})
    p = aiproviders.get(providers[0])
    text, _ = aiproviders.complete(p, "", "q", client=httpx.Client(transport=httpx.MockTransport(h)))
    assert text == "<think>x</think>fine" and "max_completion_tokens" in calls[-1]


def test_task_routing_used_by_llm_and_fails_soft(providers, monkeypatch):
    assert not llm.available("hypotheses")
    aiproviders.set_route("hypotheses", providers[1])
    assert llm.available("hypotheses") and not llm.available("match_plan")

    def fake_complete(p, system, user, **kw):
        assert p["id"] == providers[1] and kw["json_mode"] is True
        return '```json\n{"hypotheses": []}\n```', {}
    monkeypatch.setattr(aiproviders, "complete", fake_complete)
    assert llm.chat_json("s", "u", task="hypotheses") == {"hypotheses": []}

    def boom(p, system, user, **kw):
        raise aiproviders.ProviderError("HTTP 500")
    monkeypatch.setattr(aiproviders, "complete", boom)
    with pytest.raises(llm.LLMError):
        llm.chat_json("s", "u", task="hypotheses")
    aiproviders.set_route("hypotheses", None)
    assert not llm.available("hypotheses")
    with pytest.raises(ValueError):
        aiproviders.set_route("bogus", None)


def test_ai_ask_endpoint_validation():
    assert client.post("/api/ai/ask", json={"prompt": "", "providers": []}).status_code == 400


def test_models_listing():
    p = aiproviders.upsert({"label": "Lister", "kind": "openai", "base_url": "http://host.docker.internal:11434/v1", "model": ""})
    h = lambda req: httpx.Response(200, json={"data": [{"id": "b-model"}, {"id": "a-model"}]})  # noqa: E731
    r = aiproviders.models(p["id"], client=httpx.Client(transport=httpx.MockTransport(h)))
    assert r["ok"] and r["ids"] == ["a-model", "b-model"] and r["models"][0]["chat"]
    aiproviders.delete(p["id"])


def test_parse_models_provider_formats():
    anth = aiproviders.parse_models({"data": [{"id": "claude-sonnet-4-5", "display_name": "Claude Sonnet 4.5", "created_at": "2025-09-29T00:00:00Z", "type": "model"},
                                              {"id": "claude-opus-4-1", "display_name": "Claude Opus 4.1", "created_at": "2025-08-05T00:00:00Z"}]})
    assert [m["id"] for m in anth] == ["claude-sonnet-4-5", "claude-opus-4-1"]  # newest first
    assert anth[0]["name"] == "Claude Sonnet 4.5" and anth[0]["created"] == "2025-09-29"
    oa = aiproviders.parse_models({"data": [{"id": "text-embedding-3-small", "created": 1700000000, "owned_by": "openai"}, {"id": "gpt-x", "created": 1710000000, "owned_by": "system"}]})
    assert oa[0]["id"] == "gpt-x" and oa[0]["chat"] and not oa[1]["chat"] and oa[0]["created"].startswith("2024-03")  # chat models before embeddings
    gem = aiproviders.parse_models({"data": [{"id": "models/gemini-2.5-pro", "inputTokenLimit": 1048576, "displayName": "Gemini 2.5 Pro"}]})
    assert gem[0]["id"] == "gemini-2.5-pro" and gem[0]["context"] == 1048576 and gem[0]["name"] == "Gemini 2.5 Pro"
    orr = aiproviders.parse_models({"data": [{"id": "vendor/m1", "name": "Vendor M1", "context_length": 128000, "pricing": {"prompt": "0.000003", "completion": "0.000015"}, "description": "d"}]})
    assert orr[0]["context"] == 128000 and orr[0]["price"] == "$3 in / $15 out per 1M tok" and orr[0]["name"] == "Vendor M1"
    lc = aiproviders.parse_models({"models": [{"id": "qwen.gguf", "meta": {"n_ctx_train": 32768}}]})
    assert lc[0]["id"] == "qwen.gguf" and lc[0]["context"] == 32768
    assert aiproviders.parse_models({}) == [] and aiproviders.parse_models({"data": ["plain-id"]})[0]["id"] == "plain-id"


def _mock(models):
    seen = {}

    def h(req):
        seen["auth"] = req.headers.get("authorization") or req.headers.get("x-api-key")
        seen["url"] = str(req.url)
        return httpx.Response(200, json={"data": models})
    return httpx.Client(transport=httpx.MockTransport(h)), seen


def test_models_cache_draft_autofill_and_key_reuse(monkeypatch):
    p = aiproviders.upsert({"label": "Multi", "kind": "anthropic", "base_url": "https://api.anthropic.com", "model": "", "api_key": "sk-ant-secret1234"})
    cl, seen = _mock([{"id": "m-new", "created_at": "2026-01-01T00:00:00Z"}, {"id": "m-old", "created_at": "2025-01-01T00:00:00Z"}])
    # draft with blank key + saved id uses the saved key; the key is never echoed back
    r = aiproviders.models_draft({"id": p["id"], "kind": "anthropic", "base_url": "https://api.anthropic.com", "api_key": ""}, client=cl)
    assert r["ok"] and r["ids"] == ["m-new", "m-old"] and seen["auth"] == "sk-ant-secret1234" and "secret1234" not in json.dumps(r)
    assert seen["url"].startswith("https://api.anthropic.com/v1/models")
    # cached list is served without a network call
    boom = httpx.Client(transport=httpx.MockTransport(lambda req: (_ for _ in ()).throw(AssertionError("no network expected"))))
    assert aiproviders.models(p["id"], client=boom, refresh=False)["cached"] is True
    # saving without a model auto-selects the newest chat model
    cl2, _ = _mock([{"id": "m-new", "created_at": "2026-01-01T00:00:00Z"}, {"id": "emb-x"}])
    out = aiproviders.autofill_model(p["id"], client=cl2)
    assert out["model"] == "m-new" and out["autoselected"] == "m-new"
    # a second model of the same service reuses the key
    q = aiproviders.upsert({"label": "Multi 2", "kind": "anthropic", "base_url": "https://api.anthropic.com", "model": "m-old", "copy_key_from": p["id"]})
    assert q["key_set"] and q["key_hint"].endswith("1234") and q["id"] != p["id"]
    # per-ask model override reaches the request
    used = []

    def factory(pp):
        def h(req):
            used.append(json.loads(req.content)["model"])
            return httpx.Response(200, json={"content": [{"type": "text", "text": "ok"}]})
        return httpx.Client(transport=httpx.MockTransport(h))
    res = aiproviders.ask("hi", [p["id"], q["id"]], client_factory=factory, models={p["id"]: "m-old", q["id"]: ""})
    assert [r["model"] for r in res] == ["m-old", "m-old"] and used == ["m-old", "m-old"]
    assert aiproviders.models_cached(p["id"]) is not None
    aiproviders.delete(p["id"])
    assert aiproviders.models_cached(p["id"]) is None
    aiproviders.delete(q["id"])


def test_models_failure_is_reported_not_raised():
    cl = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(401, json={"error": "bad key"})))
    r = aiproviders.fetch_models("openai", "https://api.openai.com/v1", "k", client=cl)
    assert not r["ok"] and "401" in r["error"]
    assert not aiproviders.fetch_models("openai", "not-a-url", "")["ok"]


def test_browse_endpoints():
    t = client.get("/api/teams").json()
    assert t and {"n_cards", "n_approved", "n_evidence", "n_recent", "top_archetypes", "members", "card_archetypes", "last_checked"} <= set(t[0])
    t = [x for x in t if x["n_cards"]]  # teams registered from data/org.yaml have cards only after their page was read
    caps = client.get("/api/capabilities?team=" + t[0]["id"]).json()
    assert caps and all(c["team_id"] == t[0]["id"] for c in caps) and {"archetypes", "scale", "constraints", "evidence"} <= set(caps[0])
    assert client.get("/api/archetypes").json()[0]["name_en"]
    assert client.get("/api/companies/facets").status_code == 200
    assert client.get("/api/companies?sort=signals&signals=real&k=5").status_code == 200
    assert client.get("/static/core.js").status_code == 200 and client.get("/").status_code == 200
    man = client.get("/api/manual")
    assert man.status_code == 200 and "rccs refresh" in man.text and "OpenAlex" in man.text
    d = client.get("/api/companies/NOPE")
    assert d.status_code == 404


def test_company_detail_has_browse_insight():
    from bridge import discovery, store
    with db.db() as con:
        con.execute("INSERT OR REPLACE INTO companies(id,name_ja,name_en,sec_code,market,industry33,size_class,tracked,source) VALUES('JP-9999','試験自動車','Test Auto','9999','プライム','輸送用機器','TOPIX Core30',1,'t')")
        store.add_need(con, source="edinet_issues", company="試験自動車", sector="", title="車両空力の風洞試験コスト削減と非定常CFD",
                       text="車両空力の開発期間短縮が課題。風洞試験を減らしたい。非定常CFDの活用。", company_id="JP-9999", kind="edinet_issues", signal_date="2026-05-01")
        store.add_need(con, source="edinet_rd", company="試験自動車", sector="", title="研究開発費", text="研究開発費 12,000 百万円 空力", company_id="JP-9999",
                       kind="edinet_rd", signal_date="2026-05-01", rd_spend_jpy_m=12000.0)
    d = client.get("/api/companies/JP-9999").json()
    assert d["grade_counts"].get("B") == 1 and d["rd_series"] and d["archetype_weights"] and d["fit"]
    assert {"team_id", "team", "capability", "fit"} <= set(d["fit"][0]) and d["needs"][0]["snippet"]
    lst = client.get("/api/companies?q=試験&sort=signals").json()
    assert lst and lst[0]["n_real"] == 2 and lst[0]["best_grade"] == "B"
    assert any(i["name"] == "輸送用機器" for i in client.get("/api/companies/facets").json()["industries"])
    assert not client.get("/api/companies?signals=none&q=試験").json()
    with db.db() as con:  # leave no trace for order-dependent registry tests
        con.execute("DELETE FROM needs WHERE company_id='JP-9999'")
        con.execute("DELETE FROM companies WHERE id='JP-9999'")


def test_settings_test_uses_the_typed_value_without_saving():
    seen = {}

    def h(req):
        seen["key"] = req.url.params.get("api_key")
        return httpx.Response(200 if seen["key"] == "typed-key-1234" else 403, json={})
    cl = httpx.Client(transport=httpx.MockTransport(h))
    settings.save({"OPENALEX_API_KEY": ""})  # nothing saved
    assert not config.OPENALEX_API_KEY
    r = settings.test("OPENALEX_API_KEY", client=cl)
    assert not r["ok"] and "paste it in the box" in r["detail"]
    r = settings.test("OPENALEX_API_KEY", client=cl, value="typed-key-1234")
    assert r["ok"] and r["typed"] and seen["key"] == "typed-key-1234"
    assert not config.OPENALEX_API_KEY and not [x for x in settings.view() if x["key"] == "OPENALEX_API_KEY"][0]["set"]  # tested, not stored
    assert not settings.test("OPENALEX_API_KEY", client=cl, value="wrong")["ok"]
    assert "typed-key-1234" not in json.dumps(r)


def test_anthropic_host_forces_anthropic_protocol():
    assert aiproviders.effective_kind("openai", "https://api.anthropic.com") == "anthropic"
    assert aiproviders.effective_kind("openai", "https://api.openai.com/v1") == "openai"
    p = aiproviders.upsert({"label": "Wrongly typed", "kind": "openai", "base_url": "https://api.anthropic.com", "model": "x", "api_key": "k"})
    assert p["kind"] == "anthropic"
    with db.db() as con:  # an entry saved before the rule: corrected when read
        con.execute("UPDATE ai_providers SET kind='openai' WHERE id=?", (p["id"],))
    assert aiproviders.get(p["id"])["kind"] == "anthropic"
    seen = {}

    def h(req):
        seen["url"], seen["key"] = str(req.url), req.headers.get("x-api-key")
        return httpx.Response(200, json={"data": [{"id": "claude-x", "display_name": "Claude X", "created_at": "2026-01-01T00:00:00Z"}]})
    r = aiproviders.fetch_models("openai", "https://api.anthropic.com", "k", client=httpx.Client(transport=httpx.MockTransport(h)))
    assert r["ok"] and seen["url"].startswith("https://api.anthropic.com/v1/models") and seen["key"] == "k"
    aiproviders.delete(p["id"])
