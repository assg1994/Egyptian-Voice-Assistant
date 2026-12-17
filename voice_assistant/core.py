"""Core: safety gate, planner (rule-based + optional LLM), recipes, log.
المساعد الصوتي — نواة الأمان والتخطيط والحفظ."""
import json, re, time, os
from dataclasses import dataclass, field, asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "logs" / "actions.jsonl"
RECIPES = ROOT / "recipes"
KILL = ROOT / "STOP"          # kill switch: create this file to halt
RED = re.compile(r"(ابعت|ارسل|احذف|امسح|ادفع|اشتري|باسورد|كلمة السر|send|delete|pay|buy|password)", re.I)
YELLOW = re.compile(r"(افتح|دور|ابحث|اكتب|اضغط|انقر|روح|open|search|type|click|go to)", re.I)

@dataclass
class Action:
    kind: str                 # open_url|search|type|click_text|screenshot|wait|note
    target: str = ""
    value: str = ""
    risk: str = "yellow"      # green|yellow|red

@dataclass
class Plan:
    command: str
    actions: list = field(default_factory=list)
    source: str = "rules"

def classify(text: str) -> str:
    if RED.search(text): return "red"
    if YELLOW.search(text): return "yellow"
    return "green"

SITES = {"جوجل": "https://www.google.com", "يوتيوب": "https://www.youtube.com",
         "لينكدإن": "https://www.linkedin.com", "لينكد ان": "https://www.linkedin.com",
         "جيتهاب": "https://github.com", "github": "https://github.com",
         "google": "https://www.google.com", "youtube": "https://www.youtube.com"}

def plan_rules(command: str) -> Plan:
    """Deterministic Egyptian-Arabic/English intent planner (offline, free)."""
    c = command.strip()
    risk = classify(c)
    acts = []
    m = re.search(r"(?:دور|ابحث|search)(?:\s+عن|\s+على|\s+علي)?\s+(.+)", c, re.I)
    if m:
        q = m.group(1).strip(" .؟?")
        acts.append(Action("search", "https://www.google.com/search?q=" + q.replace(" ", "+"), q, risk))
        return Plan(c, acts)
    for name, url in SITES.items():
        if name in c.lower():
            acts.append(Action("open_url", url, name, risk)); return Plan(c, acts)
    m = re.search(r"https?://\S+", c)
    if m:
        acts.append(Action("open_url", m.group(0), "", risk)); return Plan(c, acts)
    if re.search(r"(سكرين|صورة الشاشة|screenshot)", c, re.I):
        acts.append(Action("screenshot", "", "", "green")); return Plan(c, acts)
    acts.append(Action("note", "", c, risk))
    return Plan(c, acts)

def plan_llm(command: str, cfg: dict) -> Plan | None:
    """Optional planner: local Ollama qwen2.5:7b or Gemini free key from env.
    Returns None on any failure -> caller falls back to rules."""
    import urllib.request
    prompt = ("حوّل الأمر ده لخطة JSON بس: {\"actions\":[{\"kind\":\"open_url|search|type|click_text|note\","
              "\"target\":\"\",\"value\":\"\"}]} من غير شرح. الأمر: " + command)
    try:
        if cfg.get("planner") == "ollama":
            req = urllib.request.Request(cfg["ollama_url"] + "/api/generate",
                data=json.dumps({"model": cfg["ollama_model"], "prompt": prompt, "stream": False}).encode(),
                headers={"Content-Type": "application/json"})
            out = json.loads(urllib.request.urlopen(req, timeout=60).read())["response"]
        elif cfg.get("planner") == "gemini" and os.environ.get("GEMINI_API_KEY"):
            url = ("https://generativelanguage.googleapis.com/v1beta/models/"
                   + cfg["gemini_model"] + ":generateContent?key=" + os.environ["GEMINI_API_KEY"])
            req = urllib.request.Request(url, data=json.dumps(
                {"contents": [{"parts": [{"text": prompt}]}]}).encode(),
                headers={"Content-Type": "application/json"})
            out = json.loads(urllib.request.urlopen(req, timeout=60).read())["candidates"][0]["content"]["parts"][0]["text"]
        else:
            return None
        data = json.loads(re.search(r"\{.*\}", out, re.S).group(0))
        acts = [Action(a["kind"], a.get("target", ""), a.get("value", ""), classify(command))
                for a in data["actions"]]
        return Plan(command, acts, cfg["planner"])
    except Exception:
        return None

def make_plan(command: str, cfg: dict) -> Plan:
    return plan_llm(command, cfg) or plan_rules(command)

def confirm(action: Action, auto_yes: bool = False, input_fn=input) -> bool:
    """Confirm-before-every-action gate. Red = manual always (never auto)."""
    if KILL.exists():
        print("⛔ Kill switch (STOP file) — halted."); return False
    if action.risk == "green":
        return True
    if action.risk == "red":
        print(f"🔴 إجراء حساس: {action.kind} {action.target} {action.value}")
        return input_fn("اكتب «تمام» بنفسك للتنفيذ: ").strip() == "تمام"
    print(f"🟡 {action.kind} → {action.target} {action.value}")
    if auto_yes:
        print("   (تأكيد تلقائي للتجربة)"); return True
    return input_fn("تمام؟ [تمام/لأ] ").strip() in ("تمام", "ايوه", "أيوه", "yes", "y")

def log(event: dict):
    LOG.parent.mkdir(exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), **event}, ensure_ascii=False) + "\n")

def save_recipe(name: str, plan: Plan):
    RECIPES.mkdir(exist_ok=True)
    p = RECIPES / (re.sub(r"[^\w\-]+", "_", name) + ".json")
    p.write_text(json.dumps(asdict(plan), ensure_ascii=False, indent=2), encoding="utf-8")
    return p

def _resolve_recipe_target(target: str) -> str:
    """Resolve a recipe's local file target relative to the project root.

    Recipes store portable relative paths (e.g. "examples/demo.html" or
    "file:examples/demo.html"); the absolute file:// URI is built here, at
    runtime, on the machine actually running the recipe. Web URLs and
    already-absolute file:// URIs pass through unchanged.
    """
    if not target or re.match(r"^(https?|data|about):", target, re.I):
        return target
    rel = target[5:] if target.lower().startswith("file:") else target
    if rel.startswith("//"):  # absolute file:// URI, leave as-is
        return target
    if Path(rel).is_absolute():
        return target
    return (ROOT / rel).resolve().as_uri()

def load_recipe(name: str) -> Plan:
    d = json.loads((RECIPES / (name + ".json")).read_text(encoding="utf-8"))
    actions = []
    for a in d["actions"]:
        a = dict(a)
        if a.get("kind") in ("open_url", "search"):
            a["target"] = _resolve_recipe_target(a.get("target", ""))
        actions.append(Action(**a))
    return Plan(d["command"], actions, "recipe")

# --- Adapted ideas (2026-12-15) inspired by Freefall (MIT, macOS-only) ---
# Idea adapted, no code copied: modes, fast decision lane, change-gated frames,
# vendor:model config. Our version: Windows desktop + Egyptian Arabic + confirm gate.
MODES = ("guide", "dry-run", "live")

def decide_fast(action: Action) -> dict:
    """Fast deterministic decision lane: quick yes/no before planner/executor.
    مسار قرار سريع: خطر؟ محتاج تأكيد؟ من غير ما نصحّي الموديل الكبير."""
    return {"risk": action.risk, "needs_confirm": action.risk != "green",
            "manual_only": action.risk == "red", "kind": action.kind}

def frame_changed(prev_hash: str, frame_bytes: bytes) -> tuple:
    """Change-gated screen frames: only send frame to model if it changed.
    منبعتش نفس الشاشة للموديل كل مرة."""
    import hashlib
    h = hashlib.sha256(frame_bytes).hexdigest()
    return (h != prev_hash, h)

def parse_model_string(s: str) -> tuple:
    """'vendor:model' e.g. 'ollama:qwen2.5:7b' / 'gemini:gemini-2.5-flash' / 'rules:'"""
    vendor, _, model = (s or "rules:").partition(":")
    return vendor.strip().lower() or "rules", model.strip()
