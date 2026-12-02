"""stdio MCP server:  docker compose exec -T api python -m bridge.mcp_stdio"""
import json
import sys

from . import db, mcp_core, store


def main() -> None:
    db.init()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = mcp_core.handle(msg) if isinstance(msg, dict) else None
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
