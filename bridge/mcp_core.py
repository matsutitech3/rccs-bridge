"""Minimal, dependency-free MCP server core (JSON-RPC 2.0): tools only.
Hand-rolled on purpose so the container does not depend on a fast-moving SDK; verified against the official Python SDK client."""
import json

from . import __version__, db, matcher, store

SUPPORTED = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]

TOOLS = [
    {"name": "list_teams", "description": "List the R-CCS teams/units loaded in the atlas, with PI and number of capability cards.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "search_capabilities", "description": "Search R-CCS capability cards (bilingual EN/JA). Returns ranked cards with team, PI, TRL, approval status.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "k": {"type": "integer", "default": 8}}, "required": ["query"]}},
    {"name": "get_capability", "description": "Full capability card by id, including constraints and evidence.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
    {"name": "search_needs", "description": "Search collected industry needs (EDINET R&D text, manual intake, synthetic demo data).",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "k": {"type": "integer", "default": 8}}, "required": ["query"]}},
    {"name": "get_need", "description": "Full need record by id.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
    {"name": "add_need", "description": "Add an industry need (e.g. from a meeting or a patent problem statement). Evidence grade is derived from source.",
     "inputSchema": {"type": "object", "properties": {"company": {"type": "string"}, "sector": {"type": "string"}, "title": {"type": "string"},
                                                       "text": {"type": "string"}, "url": {"type": "string"}, "source": {"type": "string", "default": "manual"}},
                     "required": ["title", "text"]}},
    {"name": "match", "description": "Match a need (by need_id or free text) to R-CCS teams: ranked teams, multi-team composition, topic, proof-of-concept plan and S/I/F/St scores. Never sends anything externally.",
     "inputSchema": {"type": "object", "properties": {"need_id": {"type": "integer"}, "text": {"type": "string"}, "k": {"type": "integer", "default": 5},
                                                       "use_llm": {"type": "boolean"}}}},
    {"name": "get_match", "description": "Retrieve a stored match result by match_id.",
     "inputSchema": {"type": "object", "properties": {"match_id": {"type": "integer"}}, "required": ["match_id"]}},
]


def _call(name: str, a: dict):
    if name == "list_teams":
        with db.db() as con:
            return db.rows(con, "SELECT t.id, t.name_en, t.pi, t.division, (SELECT COUNT(*) FROM capabilities c WHERE c.team_id=t.id) AS capability_cards FROM teams t ORDER BY t.id")
    if name == "search_capabilities":
        return matcher.search_capabilities(a["query"], int(a.get("k", 8)))
    if name == "get_capability":
        with db.db() as con:
            caps = [c for c in store.load_capabilities(con) if c["id"] == a["id"]]
        if not caps:
            raise KeyError(f'capability {a["id"]} not found')
        return caps[0]
    if name == "search_needs":
        return matcher.search_needs(a["query"], int(a.get("k", 8)))
    if name == "get_need":
        with db.db() as con:
            r = con.execute("SELECT * FROM needs WHERE id=?", (int(a["id"]),)).fetchone()
        if not r:
            raise KeyError("need not found")
        return dict(r)
    if name == "add_need":
        with db.db() as con:
            nid = store.add_need(con, source=a.get("source", "manual"), company=a.get("company", ""), sector=a.get("sector", ""),
                                 title=a["title"], text=a["text"], url=a.get("url", ""))
        return {"need_id": nid, "duplicate": nid is None}
    if name == "match":
        if a.get("need_id") is None and not a.get("text"):
            raise ValueError("provide need_id or text")
        return matcher.run_match(need_text=a.get("text", ""), need_id=a.get("need_id"), k=int(a.get("k", 5)), use_llm=a.get("use_llm"))
    if name == "get_match":
        with db.db() as con:
            r = con.execute("SELECT result_json FROM matches WHERE id=?", (int(a["match_id"]),)).fetchone()
        if not r:
            raise KeyError("match not found")
        return json.loads(r["result_json"])
    raise KeyError(f"unknown tool {name}")


def handle(msg: dict) -> dict | None:
    """Process one JSON-RPC message; returns a response dict, or None for notifications."""
    mid, method = msg.get("id"), msg.get("method")
    if mid is None:  # notification
        return None
    def ok(result): return {"jsonrpc": "2.0", "id": mid, "result": result}
    def err(code, m): return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": m}}
    try:
        if method == "initialize":
            want = (msg.get("params") or {}).get("protocolVersion")
            return ok({"protocolVersion": want if want in SUPPORTED else SUPPORTED[1],
                       "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": {"name": "rccs-bridge", "version": __version__},
                       "instructions": "R-CCS Bridge: search R-CCS capability cards and industry needs, and run matchmaking. Capability cards marked 'draft' are not yet approved by their PI."})
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": TOOLS})
        if method == "tools/call":
            p = msg.get("params") or {}
            try:
                res = _call(p.get("name", ""), p.get("arguments") or {})
                return ok({"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=1)}], "isError": False})
            except Exception as e:  # tool-level error, reported to the model
                return ok({"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True})
        return err(-32601, f"method not found: {method}")
    except Exception as e:
        return err(-32603, str(e))
