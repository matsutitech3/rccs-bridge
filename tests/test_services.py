import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from fastapi.testclient import TestClient

from bridge import config, matcher
from bridge.api import app


def test_api_roundtrip():
    with TestClient(app) as c:
        assert c.get("/").status_code == 200
        h = c.get("/api/health").json()
        assert h["ok"] and h["counts"]["capabilities"] == 17
        needs = c.get("/api/needs?k=50").json()
        nid = next(n["id"] for n in needs if "aerodynamics" in n["title"])
        r = c.post("/api/match", json={"need_id": nid, "k": 3}).json()
        assert r["ranking"][0]["team_id"] == "tsubokura-cpus" and r["match_id"]
        assert c.get(f"/api/matches/{r['match_id']}").json()["priority"] == r["priority"]
        assert c.post("/api/match", json={}).status_code == 400
        assert c.post("/api/capabilities/tsubokura-vehicle-aero/approve", json={}).status_code == 400
        assert c.post("/api/capabilities/tsubokura-vehicle-aero/approve", json={"by": "pytest"}).status_code == 200
        caps = c.get("/api/capabilities?status=approved").json()
        assert [x["id"] for x in caps] == ["tsubokura-vehicle-aero"]
        # editing returns the card to draft
        assert c.put("/api/capabilities/tsubokura-vehicle-aero", json={"trl": 6}).status_code == 200
        assert c.get("/api/capabilities/tsubokura-vehicle-aero").json()["status"] == "draft"
        n = c.post("/api/needs", json={"company": "Acme", "title": "Casting porosity", "text": "mold filling CFD for casting"}).json()
        assert n["need_id"] and not n["duplicate"]
        assert c.post("/api/feedback", json={"match_id": r["match_id"], "team_id": "tsubokura-cpus", "rating": 3}).json()["ok"]
        assert c.post("/api/ingest/edinet", json={}).status_code == 400  # no key configured


def test_mcp_http_jsonrpc():
    with TestClient(app) as c:
        init = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}).json()
        assert init["result"]["serverInfo"]["name"] == "rccs-bridge"
        assert c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
        tl = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()["result"]["tools"]
        assert {"match", "search_capabilities", "add_need"} <= {t["name"] for t in tl}
        call = c.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                    "params": {"name": "match", "arguments": {"text": "ゲリラ豪雨 ナウキャスト レーダ データ同化", "k": 2}}}).json()["result"]
        assert not call["isError"] and "miyoshi-da" in call["content"][0]["text"]
        bad = c.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope", "arguments": {}}}).json()["result"]
        assert bad["isError"]


class _Fake(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        sysmsg = body["messages"][0]["content"]
        _Fake.calls.append(sysmsg[:30])
        if "evaluator" in sysmsg:
            content = '```json\n{"S": 80, "I": 70, "F": 60, "St": 50, "justification": "fake judge"}\n```'
        else:
            content = json.dumps({"topic": "LLM topic", "topic_ja": "LLMトピック", "rationale": "because",
                                  "plan": {"variant": "A: proof of concept", "duration_months": 4, "phases": [{"name": "P1", "work": "do"}],
                                           "deliverables": ["d"], "risks": ["r"]}})
        out = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(out)

    def log_message(self, *a):
        pass


def test_llm_mode_with_fake_openai_server(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), _Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(config, "LLM_BASE_URL", f"http://127.0.0.1:{srv.server_port}/v1")
    monkeypatch.setattr(config, "LLM_MODEL", "fake")
    monkeypatch.setattr(config, "LLM_JUDGE_MODEL", "fake-judge")
    r = matcher.run_match(need_text="heavy rain nowcasting radar data assimilation", k=3)
    assert r["mode"] == "llm" and r["proposal"]["topic"] == "LLM topic" and r["proposal"]["plan"]["mode"] == "llm"
    assert r["scores"]["S"] == 80 and r["scores"]["judge"] == "llm:fake-judge" and r["heuristic_scores"]["judge"] == "heuristic"
    srv.shutdown()


def test_llm_failure_falls_back(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://127.0.0.1:9/v1")  # closed port
    monkeypatch.setattr(config, "LLM_MODEL", "x")
    r = matcher.run_match(need_text="heavy rain nowcasting radar data assimilation", k=3)
    assert r["mode"] == "heuristic" and r["warnings"]


class _LlamaLike(BaseHTTPRequestHandler):
    """Mimics llama-server quirks: bare model name ignored, rejects response_format once, emits <think> blocks."""
    bodies, rejected = [], [False]

    def do_GET(self):
        out = json.dumps({"object": "list", "data": [{"id": "qwen-local.gguf"}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(out)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _LlamaLike.bodies.append(body)
        if "response_format" in body and not _LlamaLike.rejected[0]:
            _LlamaLike.rejected[0] = True
            self.send_response(400); self.end_headers(); self.wfile.write(b'{"error":"unsupported"}'); return
        sysmsg = body["messages"][0]["content"]
        if "ping" in body["messages"][1]["content"]:
            content = '<think>maybe {"ok": false}?</think>{"ok": true}'
        elif "evaluator" in sysmsg:
            content = '<think>reasoning with {braces}</think>\n{"S": 70, "I": 60, "F": 50, "St": 40, "justification": "j"}'
        else:
            content = json.dumps({"topic": "T", "rationale": "r", "plan": {"variant": "A", "duration_months": 3, "phases": [], "deliverables": [], "risks": []}})
        out = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(out)

    def log_message(self, *a):
        pass


def test_llama_cpp_style_server(monkeypatch):
    from bridge import llm
    _LlamaLike.bodies.clear(); _LlamaLike.rejected[0] = False
    srv = HTTPServer(("127.0.0.1", 0), _LlamaLike)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(config, "LLM_BASE_URL", f"http://127.0.0.1:{srv.server_port}")  # bare host:port, no /v1, no model name
    monkeypatch.setattr(config, "LLM_MODEL", "")
    monkeypatch.setattr(config, "LLM_JUDGE_MODEL", "")
    monkeypatch.setattr(config, "LLM_MAX_TOKENS", 1234)
    monkeypatch.setattr(config, "LLM_EXTRA_BODY", '{"chat_template_kwargs": {"enable_thinking": false}}')
    assert llm.available() and llm.base_url().endswith("/v1") and llm.effective_model() == "local"
    p = llm.ping()
    assert p["ok"] and p["server_models"] == ["qwen-local.gguf"]
    # first request was rejected for response_format, then retried without it
    first, second = _LlamaLike.bodies[0], _LlamaLike.bodies[1]
    assert "response_format" in first and "response_format" not in second
    assert second["model"] == "local" and second["max_tokens"] == 256  # ping uses a small cap
    assert second["chat_template_kwargs"] == {"enable_thinking": False}
    r = matcher.run_match(need_text="heavy rain nowcasting radar data assimilation", k=3)
    assert _LlamaLike.bodies[-1]["max_tokens"] == 1234
    assert r["mode"] == "llm" and r["scores"]["S"] == 70 and r["scores"]["judge"] == "llm:local"
    srv.shutdown()


def test_think_stripping_and_unreachable_hint(monkeypatch):
    from bridge import llm
    assert llm._extract_json('<think>x {"a": 1} y</think> {"b": 2}') == {"b": 2}
    assert llm._extract_json('thinking...</think>{"c": 3}') == {"c": 3}
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://127.0.0.1:9/v1")
    p = llm.ping()
    assert not p["ok"] and "host.docker.internal" in p["hint"]
    with TestClient(app) as c:
        assert c.post("/api/llm/test").json()["ok"] is False
