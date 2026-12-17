"""Core: safety gate, planner (rule-based + optional LLM), recipes, log.
المساعد الصوتي — نواة الأمان والتخطيط والحفظ."""
import json, re, time, os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from urllib.parse import quote_plus

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "logs" / "actions.jsonl"
RECIPES = ROOT / "recipes"
KILL = ROOT / "STOP"          # kill switch: create this file to halt
RED = re.compile(r"(ابعت|ارسل|احذف|امسح|ادفع|اشتري|باسورد|كلمة السر|send|delete|pay|buy|password)", re.I)
YELLOW = re.compile(r"(افتح|دور|ابحث|اكتب|اضغط|انقر|روح|شوفلي|هاتلي|قولي|كم سعر|كام سعر|بكام|سعر|اخبار|أخبار|طقس|open|search|type|click|go to)", re.I)
# Explicit Egyptian search verbs: «دور على/عن», «ابحث عن», «شوفلي», «هاتلي»...
SEARCH_VERB = re.compile(
    r"^(?:دورلي|دور|ابحثلي|ابحث|شوفلي|هاتلي|اعرفلي|قولي|قول\s+لي|search|find|look\s+up)"
    r"(?:\s+(?:عن|على|علي|لـ|ل))?\s+(.+)$", re.I)
# Question / information intents with no search verb, e.g. the real mic test:
# «كم سعر الدولار النهارده؟» must become a browser search, not an empty note.
QUESTION_INTENT = re.compile(
    r"^(?:كم|كام|بكام|ايه|إيه|امتى|امتي|فين|مين|ليه|ازاي|إزاي|هل|اخبار|أخبار|سعر|"
    r"طقس|حالة\s+الطقس|نتيجة|مواعيد|ميعاد|what|when|where|who|why|how|price\s+of)\b"
    r"|(?:سعر|بكام|اخبار|أخبار|طقس)\b", re.I)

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

def _search_action(query: str, risk: str) -> Action:
    q = " ".join(query.strip(" .؟?،,").split())
    # A browser search opens a page: yellow (confirm in live mode), unless the
    # command itself is red, in which case the red manual gate stays.
    return Action("search", "https://www.google.com/search?q=" + quote_plus(q),
                  q, "red" if risk == "red" else "yellow")

def plan_rules(command: str) -> Plan:
    """Deterministic Egyptian-Arabic/English intent planner (offline, free)."""
    c = command.strip()
    risk = classify(c)
    m = SEARCH_VERB.search(c)
    if m and m.group(1).strip(" .؟?"):
        return Plan(c, [_search_action(m.group(1), risk)])
    m = re.search(r"https?://\S+", c)
    if m:
        return Plan(c, [Action("open_url", m.group(0), "", risk)])
    if re.search(r"(سكرين|صورة الشاشة|screenshot)", c, re.I):
        return Plan(c, [Action("screenshot", "", "", "green")])
    # «كم سعر الدولار النهارده؟» / «سعر الدولار اليوم» / «ايه اخبار الطقس»:
    # a spoken question is a search request, never an empty note.
    if QUESTION_INTENT.search(c) or (c.endswith(("؟", "?")) and len(c.split()) >= 2):
        return Plan(c, [_search_action(c, risk)])
    for name, url in SITES.items():
        if name in c.lower():
            return Plan(c, [Action("open_url", url, name, risk)])
    return Plan(c, [Action("note", "", c, risk)])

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
        print("STOP: kill switch (STOP file) - halted."); return False
    if action.risk == "green":
        return True
    if action.risk == "red":
        # Red is never executed by the assistant, even with confirmation.
        # Send/delete/pay/password stay fully manual for the user.
        # ASCII only: Arabic values render reversed in Windows Terminal.
        print(f"RED blocked (manual only, never executed): {action.kind} {action.target}")
        return False
    print(f"YELLOW {action.kind} -> {action.target}")
    if auto_yes:
        print("   (auto-confirm for testing)"); return True
    return input_fn("Type yes or tamam to execute, anything else cancels: ").strip().lower() in (
        "تمام", "tamam", "ايوه", "أيوه", "yes")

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
