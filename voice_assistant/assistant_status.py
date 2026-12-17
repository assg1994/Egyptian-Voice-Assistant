"""Assistant-status bridge: «موسي وصل لفين؟» answered by voice, no browser.

جسر حالة المساعدين: أحمد يسأل «يا مساعد، موسي وصل لفين؟» أو «آخر تقرير؟»
فيرد المساعد بالصوت بآخر حالة وتقرير من موسي (أو أي مساعد تاني مسجل)،
من غير براوزر ومن غير ترمينال.

Transport (chosen 2026-12-17): a single JSON file synced VM -> LOQ by the
existing Syncthing "second-brain" folder (verified in the VM syncthing
config: ~/workspace/second-brain <-> LOQ D:\\muse-tools\\second-brain).
No server, no token, read-only for the voice assistant. Muse updates the
file with ~/workspace/voice-assistant-bridge/status_cli.py on the VM;
Syncthing carries it to the laptop within seconds.

Schema (schema_version 1), multiple assistants supported:
{
  "schema_version": 1,
  "assistants": [{
    "name": "muse", "display_name_ar": "موسي",
    "updated_at": "2026-12-17T07:35:00+02:00",
    "headline_ar": "…",
    "running_tasks": [{"title": "…", "status": "running",
                       "progress_note": "…"}],
    "latest_reports": [{"title": "…", "summary_ar": "…",
                        "at": "…", "path": "…"}],
    "blockers": ["…"], "next_steps": ["…"]
  }]
}
A legacy top-level object (same fields, no "assistants" list) is read as
the "muse" assistant, so older producers keep working.

Contract for the planner (mirrors answers.py):
    intent = detect_status_intent(command)   # dict | None
    text = answer_status_query(command, cfg) # spoken Arabic | None
    # planner wraps text in Action(kind="answer", value=text, risk="green")
    # wake_service already speaks kind="answer" and never opens a browser.

Stale/missing data is spoken honestly: «آخر تحديث من موسي كان من ساعة» /
«لسه موصلنيش أي تقرير من موسي». Pure stdlib, no network.
"""
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Where the synced status file may live, in priority order. The first
# existing file wins. VA_STATUS_PATH / cfg["assistant_status_path"] override.
DEFAULT_PATHS = [
    # LOQ: Syncthing second-brain copy (the real transport).
    r"D:\muse-tools\second-brain\assistant-status\status.json",
    # VM / dev: the synced source itself.
    "~/workspace/second-brain/assistant-status/status.json",
    # Fallback beside the app (manual copy / tests).
    str(ROOT / "assistant-status.json"),
]

STALE_AFTER_SECONDS = 30 * 60  # older than this -> say how old it is

# Known assistant names Ahmed may say. name -> spoken/display forms.
ASSISTANT_ALIASES = {
    "muse": ("موسي", "ميوز", "muse"),
}
# Other assistants need no code change: answer_status_query also matches
# each registered assistant's display_name_ar against the command.

_HARAKAT = "ًٌٍَُِّْٰـ"


def _norm(text):
    """Fold a command for intent matching: hamza/ة/ى, punctuation, spaces."""
    t = "".join(ch for ch in str(text or "") if ch not in _HARAKAT)
    t = (t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
          .replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و")
          .replace("ئ", "ي"))
    t = re.sub(r"[؟?،,.!؛;:«»\"'()\[\]]", " ", t)
    return " ".join(t.lower().split())


# ---------------------------------------------------------------------------
# Intent detection
# ---------------------------------------------------------------------------
# «وصل لفين» family, with optional assistant name / topic around it.
_PROGRESS = re.compile(
    r"(وصلت|وصل|وصلنا|خلصت|خلص|عملت ايه|عمل ايه|بيعمل ايه|بتعمل ايه|"
    r"اخر تقرير|اخر حاجه|اخر اخبار الشغل|تقرير الشغل|حاله الشغل|"
    r"ايه اللي شغال|ايه الشغال|الشغل عامل ايه|الشغل وصل|"
    r"فيه جديد|ايه الجديد|جديد الشغل|status|report)")
# Bare «إيه الأخبار» (nothing after it) = ask Muse. «أخبار الطقس/الدولار»
# is news/weather and stays with answers.py / the browser path.
_BARE_NEWS = re.compile(r"^(طيب |طب |ها )?ايه الاخبار( يا مساعد)?$")
# Screen-control verbs are commands TO the app, not status questions:
# «اكتب لموسي خلصت الشغل» is dictation, «ابعت» is send (Ahmed 2026-12-17).
_SEARCH_OPEN = re.compile(
    r"^(دور|ابحث|افتح|شوفلي|هاتلي|اكتب|ابعت|ارسل|دوس|اضغط|شوف انا)\b")


def detect_status_intent(command):
    """Return {'assistant': name|None, 'topic': str|None, 'detail': bool}
    or None when this is not an assistant-status question.

    Matches: «موسي وصل لفين», «آخر تقرير», «إيه اللي شغال دلوقتي»,
    «الشغل وصل لفين», «وصلت لفين في الباك أب» (topic), «إيه الأخبار» bare.
    Never matches explicit search/open («دور على آخر تقرير») or news with
    a subject («أخبار الطقس»)."""
    t = _norm(command)
    if not t or _SEARCH_OPEN.search(t):
        return None
    assistant = None
    for name, aliases in ASSISTANT_ALIASES.items():
        if any(_norm(a) in t for a in aliases):
            assistant = name
            break
    detail = bool(re.search(r"بالتفصيل|التفاصيل|كله|كل حاجه", t))
    if _BARE_NEWS.match(t):
        return {"assistant": assistant, "topic": None, "detail": detail}
    if not _PROGRESS.search(t):
        return None
    # Topic: «وصلت لفين في الباك أب» / «موسي وصل لفين في اللينكدإن».
    topic = None
    m = re.search(r"\bفي\s+(.+)$", t)
    if m:
        cand = re.sub(r"\b(دلوقتي|النهارده|يا مساعد)\b", "", m.group(1)).strip()
        if cand and len(cand.split()) <= 4:
            topic = cand
    return {"assistant": assistant, "topic": topic, "detail": detail}


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
def status_paths(cfg=None):
    cfg = cfg or {}
    paths = []
    if os.environ.get("VA_STATUS_PATH"):
        paths.append(os.environ["VA_STATUS_PATH"])
    if cfg.get("assistant_status_path"):
        paths.append(cfg["assistant_status_path"])
    paths.extend(DEFAULT_PATHS)
    return [Path(p).expanduser() for p in paths]


def load_status(cfg=None, paths=None):
    """Return (data_dict, path) for the first readable status file,
    or (None, None). Never raises: missing/corrupt = spoken fallback."""
    for p in (paths if paths is not None else status_paths(cfg)):
        try:
            p = Path(p).expanduser()
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data, p
        except Exception:
            continue
    return None, None


def _assistants(data):
    """Normalize both schema shapes to a list of assistant dicts."""
    if not isinstance(data, dict):
        return []
    lst = data.get("assistants")
    if isinstance(lst, list) and lst:
        return [a for a in lst if isinstance(a, dict)]
    if data.get("headline_ar") or data.get("running_tasks"):
        legacy = dict(data)
        legacy.setdefault("name", "muse")
        legacy.setdefault("display_name_ar", "موسي")
        return [legacy]
    return []


def _pick_assistant(data, name=None):
    assistants = _assistants(data)
    if not assistants:
        return None
    if name:
        for a in assistants:
            if a.get("name") == name:
                return a
    return assistants[0]


def _parse_ts(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _age_ar(updated_at, now=None):
    """«من خمس دقايق» / «من ساعة ونص» / None when fresh or unknown."""
    dt = _parse_ts(updated_at)
    if dt is None:
        return None
    now = now or datetime.now(timezone.utc)
    secs = (now - dt).total_seconds()
    if secs < STALE_AFTER_SECONDS:
        return None
    mins = int(secs // 60)
    if mins < 90:
        return "من حوالي %d دقيقة" % mins
    hours = secs / 3600
    if hours < 36:
        return "من حوالي %s ساعة" % (
            ("%g" % (round(hours * 2) / 2)).replace(".5", " ونص"))
    return "من حوالي %d يوم" % int(hours // 24)


# ---------------------------------------------------------------------------
# Spoken summary
# ---------------------------------------------------------------------------
def _match_topic(assistant, topic):
    """Find running task / report whose title matches the spoken topic."""
    if not topic:
        return None
    def bare(s):  # «الباك أب» vs title «باك أب الفون»: strip definite ال
        return " ".join(w[2:] if w.startswith("ال") and len(w) > 3 else w
                        for w in s.split())
    t = bare(_norm(topic))
    words = [w for w in t.split() if len(w) > 2]
    for key in ("running_tasks", "latest_reports"):
        for item in assistant.get(key) or []:
            title = bare(_norm(item.get("title", "")))
            if t in title or any(w in title for w in words):
                return key, item
    return None


def spoken_summary(assistant, topic=None, detail=False, now=None):
    """Short Egyptian spoken status: headline + running + latest + blocker."""
    name = assistant.get("display_name_ar") or "موسي"
    age = _age_ar(assistant.get("updated_at"), now=now)
    parts = []
    if age:
        parts.append("خد بالك، آخر تحديث من %s كان %s." % (name, age))

    hit = _match_topic(assistant, topic)
    if topic and hit:
        key, item = hit
        if key == "running_tasks":
            note = item.get("progress_note") or item.get("status") or "شغال"
            parts.append("في %s: %s." % (item.get("title", topic), note))
        else:
            parts.append("آخر حاجة في %s: %s" % (
                item.get("title", topic), item.get("summary_ar", "")))
        return " ".join(p for p in parts if p).strip()
    if topic and not hit:
        parts.append("معنديش تحديث مخصوص عن %s، بس أقولك الصورة العامة." % topic)

    if assistant.get("headline_ar"):
        parts.append(assistant["headline_ar"].rstrip(".") + ".")
    running = assistant.get("running_tasks") or []
    if running:
        titles = "، و".join(
            (r.get("title", "") + (": " + r["progress_note"]
                                   if r.get("progress_note") else ""))
            for r in running[:3] if r.get("title"))
        if titles:
            parts.append("اللي شغال دلوقتي: %s." % titles)
    reports = assistant.get("latest_reports") or []
    if reports and reports[0].get("summary_ar"):
        parts.append("آخر تقرير: %s" % reports[0]["summary_ar"].rstrip(".") + ".")
    blockers = assistant.get("blockers") or []
    if blockers:
        parts.append("وفيه حاجة واقفة: %s." % "، ".join(blockers[:2]))
    if detail:
        nxt = assistant.get("next_steps") or []
        if nxt:
            parts.append("اللي جاي: %s." % "، ".join(nxt[:3]))
        for r in reports[1:3]:
            if r.get("summary_ar"):
                parts.append("وكمان %s: %s." % (
                    r.get("title", ""), r["summary_ar"].rstrip(".")))
    elif reports or running:
        parts.append("أقولك التفاصيل؟")
    if not parts:
        parts.append("%s لسه مبعتش أي تحديث." % name)
    return " ".join(parts).strip()


def answer_status_query(command, cfg=None, paths=None, now=None):
    """Command -> spoken Arabic status text, or None if not a status ask.

    Missing file is still an answer (honest fallback), never a browser."""
    intent = detect_status_intent(command)
    if intent is None:
        return None
    data, _path = load_status(cfg=cfg, paths=paths)
    assistant = None
    if not intent.get("assistant"):
        # Future assistants: «فلان وصل لفين» matches display_name_ar.
        t = _norm(command)
        for a in _assistants(data):
            disp = _norm(a.get("display_name_ar", ""))
            if disp and disp in t:
                assistant = a
                break
    if assistant is None:
        assistant = _pick_assistant(data, intent.get("assistant"))
    if assistant is None:
        name = "موسي"
        if intent.get("assistant"):
            name = ASSISTANT_ALIASES.get(intent["assistant"], (name,))[0]
        return ("لسه موصلنيش أي تقرير من %s، "
                "أول ما يبعت تحديث هقولهولك." % name)
    return spoken_summary(assistant, topic=intent.get("topic"),
                          detail=intent.get("detail", False), now=now)
