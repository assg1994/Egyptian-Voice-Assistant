"""Minimal MCP stdio server (no deps): exposes plan_command (dry-run only).
خادم MCP بسيط: بيخطط بس، مابينفذش — التنفيذ لازم تأكيد أحمد."""
import json, sys
from .core import make_plan, decide_fast
from dataclasses import asdict

def handle(req):
    m = req.get("method")
    if m == "tools/list":
        return {"tools": [{"name": "plan_command",
            "description": "Plan an Egyptian Arabic command (dry-run, never executes)",
            "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}]}
    if m == "tools/call" and req.get("params", {}).get("name") == "plan_command":
        cmd = req["params"]["arguments"]["command"]
        plan = make_plan(cmd, {})
        out = {"command": cmd, "mode": "dry-run",
               "actions": [{**asdict(a), "decision": decide_fast(a)} for a in plan.actions]}
        return {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]}
    return {"error": "unknown method"}

if __name__ == "__main__":
    for line in sys.stdin:
        if line.strip():
            req = json.loads(line)
            print(json.dumps({"jsonrpc": "2.0", "id": req.get("id"), "result": handle(req)}, ensure_ascii=False), flush=True)
