"""Screen-aware desktop control (Ahmed 2026-12-17).

«عاوزه يشوف انا شايف ايه و ينفذ التعليمات جوا البرنامج يعني هقوله
اكتب لميوز / موسي كذا يكتب» + override «يبعت بالامر ابعت او ارسل».

- «شوف انا شايف ايه / ايه اللي قدامي»: screenshot + UIA accessibility
  tree + Windows OCR (ar/en), all LOCAL.  No vision model is installed
  on the LOQ (Ollama has qwen2.5 text only, and it was down), and
  nothing is uploaded without consent — the summary is built from the
  foreground window, its controls and OCR lines.
- «اكتب لميوز كذا / اكتب كذا»: dictation typed into the focused field
  (or the named app window, focused first) via clipboard paste, which
  is reliable for Arabic; the old clipboard is restored.  A preview is
  spoken/shown in the bubble and confirmed («تمام؟») before typing.
- «ابعت / ارسل» (bare command only): sends the dictated message —
  send button via UIA, else Enter.  This is Ahmed's explicit override
  of the red-send rule for HIS OWN dictated chat message.  It never
  auto-sends: only his ابعت command, and only after a dictation
  preview; with no recent dictation the service asks first.
  «ابعت ايميل لاحمد» is NOT a bare send and stays red/manual, as do
  pay/delete/password.
- «دوس على زر كذا», scroll, select-all/copy/paste/undo/save by voice.
"""
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PS_SCRIPT = ROOT / "scripts" / "screen-control.ps1"

# Dictation targets Ahmed actually uses; value = window-title needle.
TARGET_ALIASES = {
    "ميوز": "Muse", "موسي": "Muse", "موسى": "Muse", "ميوس": "Muse",
    # STT variants Ahmed actually produced: «ابعث الميوز»
    "الميوز": "Muse", "اللميوز": "Muse", "الميوس": "Muse", "الموسي": "Muse",
    "muse": "Muse",
    "واتساب": "WhatsApp", "whatsapp": "WhatsApp",
    "تليجرام": "Telegram", "telegram": "Telegram",
    "كروم": "Chrome", "chrome": "Chrome",
    "نوت باد": "Notepad", "نوت باد": "Notepad", "notepad": "Notepad",
}
SEND_LABELS = ["Send", "إرسال", "ارسال", "ابعت", "Submit", "➤", "↑"]

_WAKE = re.compile(
    r"^(?:يا+|لا|لاه|ياه|ي)\s*مساعد[هة]?\s*[،,]?\s*|"
    r"^(?:ممكن|لو سمحت|من فضلك|please)\s+", re.I)
# Trailing "now" filler Ahmed/STT actually produce: دلوقت / دلوقتي /
# دلوقا (Whisper hearing) / حالا / الآن.  Live bug 2026-12-17: «شوف انا
# شايف ايه دلوقت» missed the anchored describe regex, fell through to
# a note, and the assistant only repeated «سمعتك بتقول...» doing nothing.
_NOW = r"(?:دلوقت|دلوقتي|دلوقا|دلوقتى|حالا|حالاً|الآن|الان|now)"
_DESCRIBE = re.compile(
    r"^(?:طيب\s+|يعني\s+)?(?:شوف|شوفي|بص|بصي)?\s*(?:انا\s+|أنا\s+)?"
    r"(?:شايف\s+(?:ايه|إيه)|ايه\s+اللي\s+قدامي|إيه\s+اللي\s+قدامي|"
    r"ايه\s+المفتوح(?:\s+قدامي)?|الشاشه\s+فيها\s+ايه|الشاشة\s+فيها\s+ايه|"
    r"وصف\s+الشاشه|وصف\s+الشاشة|اوصف\s+الشاشه|"
    r"اوصف\s+الشاشة|اقرا\s+الشاشه|اقرأ\s+الشاشة|ايه\s+اللي\s+على\s+الشاشه|"
    r"ايه\s+اللي\s+على\s+الشاشة|what(?:'s| is) on (?:my )?screen|"
    r"describe (?:the )?screen)"
    r"(?:\s+" + _NOW + r")?\s*[؟?]?\s*$", re.I)
_SEND = re.compile(
    r"^(?:ابعت|ابعتي|ارسل|ارسلي|send)"
    r"(?:\s+(?:الرساله|الرسالة|" + _NOW + r"|it))?"
    r"(?:\s+" + _NOW + r")?\s*[.!؟?]*$", re.I)
_TARGET_ALT = "|".join(sorted((re.escape(k) for k in TARGET_ALIASES),
                               key=len, reverse=True))
# «ابعث لميوز صباح الخير» = type + send in ONE command (Ahmed live
# 2026-12-17).  Only known chat targets; «ابعت ايميل لاحمد» has no
# known target right after the verb and stays red/manual.
_SEND_TO = re.compile(
    r"^(?:ابعث|ابعت|ابعتي|ارسل|ارسلي|send)\s+"
    r"(?:(?:ل|لـ|لل|في|عند)\s*)?(" + _TARGET_ALT + r")\s+(.+)$", re.I)
_DICTATE = re.compile(
    r"^(?:اكتبلي|اكتبي|اكتب|قوللي|قولي|قول|type|write)\s+"
    r"(?:(?:ل|لـ|لل|في|عند)\s*(" + _TARGET_ALT + r")\s+)?(.+)$", re.I)
_CLICK = re.compile(
    r"^(?:دوسلي|دوسي|دوس|اضغطي|اضغط|انقر|click)"
    r"(?:\s+(?:على|علي|on))?\s+(?:زر|زرار|button)?\s*(.+)$", re.I)
_SCROLL = re.compile(
    r"^(?:نزل|انزل|سكرول|اطلع|اصعد|scroll)"
    r"(?:\s+(لتحت|تحت|down|لفوق|فوق|up))?\s*$", re.I)
_EDIT_OPS = [
    (re.compile(r"^(?:حدد|علم)\s+(?:الكل|كله|all)$", re.I), "^a", "أحدد الكل"),
    (re.compile(r"^(?:انسخ|انسخي|copy)$", re.I), "^c", "أنسخ"),
    (re.compile(r"^(?:الصق|الزق|الصقي|paste)$", re.I), "^v", "ألصق"),
    (re.compile(r"^(?:تراجع|ارجع\s+خطوه|ارجع\s+خطوة|undo)$", re.I), "^z",
     "أتراجع"),
    (re.compile(r"^(?:اعاده|إعاده|إعادة|redo)$", re.I), "^y", "أعيد"),
    (re.compile(r"^(?:احفظ|احفظي|save)$", re.I), "^s", "أحفظ"),
]
_SENSITIVE = re.compile(
    r"(باسورد|كلمه السر|كلمة السر|كود التحقق|رمز التحقق|"
    r"\bpassword\b|\botp\b)", re.I)
_RED_LABEL = re.compile(
    r"(حذف|امسح|ادفع|دفع|شراء|اشتري|delete|pay|buy|purchase)", re.I)
_SEND_LABEL = re.compile(r"^(?:send|إرسال|ارسال|ابعت|submit)$", re.I)


def _clean(text: str) -> str:
    return " ".join((text or "").strip(" .،,").split())


def parse_screen_command(command: str):
    """Egyptian command -> screen spec dict, or None if not ours."""
    c = _WAKE.sub("", (command or "").strip())
    if not c:
        return None
    if _DESCRIBE.search(c):
        return {"op": "describe"}
    m = _SEND_TO.search(c)
    if m:
        target_word, text = m.group(1), _clean(m.group(2))
        if text:
            return {"op": "dictate_send", "text": text,
                    "target_word": target_word,
                    "window": TARGET_ALIASES.get(target_word.lower(),
                                                 target_word)}
    if _SEND.search(c):
        return {"op": "send"}
    m = _DICTATE.search(c)
    if m:
        target_word, text = m.group(1), _clean(m.group(2))
        # «اكتب» alone with a search-like tail is dictation only when
        # there is actual text; «اكتب ايه؟» is a question, not dictation.
        if text and not re.match(r"^(?:ايه|إيه|ازاي|إزاي)\b", text):
            spec = {"op": "dictate", "text": text}
            if target_word:
                spec["target_word"] = target_word
                spec["window"] = TARGET_ALIASES.get(
                    target_word.lower(), target_word)
            return spec
        return None
    m = _CLICK.search(c)
    if m:
        label = _clean(m.group(1))
        if label:
            if _SEND_LABEL.search(label):
                return {"op": "send"}
            return {"op": "click", "label": label}
    m = _SCROLL.search(c)
    if m:
        direction_word = (m.group(1) or "").lower()
        up = direction_word in ("لفوق", "فوق", "up") or \
            c.startswith(("اطلع", "اصعد"))
        return {"op": "scroll", "direction": "up" if up else "down"}
    for pattern, keys, _label in _EDIT_OPS:
        if pattern.search(c):
            return {"op": "keys", "keys": keys}
    return None


def risk_of(spec: dict) -> str:
    op = (spec or {}).get("op", "")
    if op == "describe":
        return "green"
    if op in ("dictate", "dictate_send"):
        # Typing a password/OTP stays red/manual.  Dictated text that
        # merely contains «ابعت» is text, not a send instruction.
        return "red" if _SENSITIVE.search(spec.get("text", "")) else "yellow"
    if op == "send":
        # Ahmed override 2026-12-17: bare «ابعت/ارسل» sends HIS dictated
        # message.  Yellow: the wake service executes it directly only
        # after a dictation preview, otherwise it asks first.
        return "yellow"
    if op == "click":
        return "red" if _RED_LABEL.search(spec.get("label", "")) else "yellow"
    if op == "scroll":
        return "green"
    if op == "keys":
        return "green" if spec.get("keys") in ("^a", "^c") else "yellow"
    return "yellow"


def describe_ar(spec: dict) -> str:
    op = (spec or {}).get("op", "")
    if op == "describe":
        return "هشوف الشاشة وأقولك اللي قدامك"
    if op == "dictate":
        where = spec.get("target_word") or "الخانة المفتوحة"
        return f"هكتب في {where}: {spec.get('text', '')}"
    if op == "dictate_send":
        where = spec.get("target_word") or "الخانة المفتوحة"
        return f"هكتب في {where} وأبعت: {spec.get('text', '')}"
    if op == "send":
        return "هبعت الرسالة اللي كتبتها"
    if op == "click":
        return f"هدوس على {spec.get('label', '')}"
    if op == "scroll":
        return "هنزل لتحت" if spec.get("direction") == "down" else "هطلع لفوق"
    if op == "keys":
        for _pattern, keys, label in _EDIT_OPS:
            if keys == spec.get("keys"):
                return label
        return "هنفذ الاختصار"
    return op


def send_allowed(last_dictation_ts, now=None, window_s: float = 600.0) -> bool:
    """Send executes directly only right after a dictation preview."""
    if not last_dictation_ts:
        return False
    now = time.time() if now is None else now
    return 0 <= now - last_dictation_ts <= window_s


# ------------------------------------------------------------- execution --
def _run_ps(action: str, spec: dict, timeout_s: float = 60.0) -> dict:
    if sys.platform != "win32":
        return {"ok": False, "detail": "screen control needs Windows"}
    with tempfile.TemporaryDirectory(prefix="va-screen-") as tmp:
        spec_file = Path(tmp) / "spec.json"
        out_file = Path(tmp) / "out.json"
        spec_file.write_text(json.dumps(spec, ensure_ascii=False),
                             encoding="utf-8")
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
               "-File", str(PS_SCRIPT), "-Action", action,
               "-JsonFile", str(spec_file), "-OutFile", str(out_file)]
        try:
            subprocess.run(cmd, timeout=timeout_s, capture_output=True,
                           creationflags=getattr(subprocess,
                                                 "CREATE_NO_WINDOW", 0))
        except Exception as e:
            return {"ok": False, "detail": f"powershell failed: {e}"}
        if not out_file.exists():
            return {"ok": False, "detail": "screen helper produced no output"}
        try:
            return json.loads(out_file.read_text(encoding="utf-8-sig"))
        except Exception as e:
            return {"ok": False, "detail": f"bad helper output: {e}"}


def summarize_describe(data: dict) -> str:
    """Short spoken Egyptian summary from UIA + OCR (local only)."""
    fg = data.get("foreground") or {}
    title = (fg.get("title") or "").strip()
    process = (fg.get("process") or "").strip()
    parts = []
    if title:
        parts.append(f"انت فاتح {title}" +
                     (f" في {process}" if process else "") + ".")
    elif process:
        parts.append(f"البرنامج اللي قدامك {process}.")
    else:
        parts.append("مش قادر أحدد النافذة اللي قدامك.")
    focused = data.get("focused") or {}
    if focused.get("name"):
        parts.append(f"التركيز على {focused['name']}.")
    seen = set()
    texts = []
    for item in (data.get("texts") or []) + (data.get("ocr_lines") or []):
        text = " ".join(str(item).split())
        key = text.lower()
        if len(text) < 3 or key in seen or text == title:
            continue
        seen.add(key)
        texts.append(text)
        if len(texts) >= 6:
            break
    if texts:
        parts.append("اللي ظاهر: " + "، ".join(texts) + ".")
    buttons = []
    for item in data.get("buttons") or []:
        name = " ".join(str(item).split())
        if name and name.lower() not in seen and len(buttons) < 6:
            seen.add(name.lower())
            buttons.append(name)
    if buttons:
        parts.append("أزرار قدامك: " + "، ".join(buttons) + ".")
    return " ".join(parts)[:700]


def execute_screen(spec: dict, runner=None) -> dict:
    """Run one screen spec.  Returns {ok, spoken_ar, detail, ...}."""
    op = (spec or {}).get("op", "")
    run = runner or _run_ps
    if op == "describe":
        shot = ROOT / "logs" / "screen-describe.png"
        shot.parent.mkdir(exist_ok=True)
        data = run("describe", {"screenshot": str(shot)})
        if not data.get("ok"):
            return {"ok": False,
                    "spoken_ar": "معرفتش أشوف الشاشة دلوقتي",
                    "detail": data.get("detail", "")}
        return {"ok": True, "spoken_ar": summarize_describe(data),
                "detail": "uia+ocr local", "data": data}
    if op == "dictate":
        data = run("type", {"text": spec.get("text", ""),
                            "window": spec.get("window", "")})
        if data.get("ok") and data.get("verified"):
            where = spec.get("target_word") or "الخانة"
            verified = data.get("verified")
            return {"ok": True, "verified": bool(verified),
                    "spoken_ar": f"كتبت في {where}. قول ابعت لو عاوز تبعتها",
                    "detail": data.get("detail", ""), "data": data}
        detail = data.get("detail", "")
        if "composer not empty" in detail:
            spoken = ("فيه كلام مكتوب أصلًا في الخانة، "
                      "مش هكتب فوقه ولا أبعته")
        elif "window not found" in detail:
            spoken = f"مش لاقي نافذة {spec.get('target_word', '')} مفتوحة"
        elif "not editable" in detail:
            spoken = "مفيش خانة كتابة مركزة، دوس على الخانة الأول"
        else:
            spoken = "معرفتش أكتب دلوقتي"
        return {"ok": False, "spoken_ar": spoken, "detail": detail,
                "data": data}
    if op == "dictate_send":
        typed = execute_screen({**spec, "op": "dictate"}, runner=runner)
        if not typed.get("ok"):
            return typed
        sent = execute_screen({"op": "send",
                               "text": spec.get("text", ""),
                               "window": spec.get("window", "")},
                              runner=runner)
        if sent.get("ok"):
            where = spec.get("target_word") or "الخانة"
            return {"ok": True, "spoken_ar": f"بعتها ل{where}",
                    "detail": sent.get("detail", "")}
        return {"ok": False,
                "spoken_ar": "كتبتها بس معرفتش أبعت، قول ابعت تاني",
                "detail": sent.get("detail", "")}
    if op == "send":
        data = run("send", {"window": spec.get("window", ""),
                            "text": spec.get("text", ""),
                            "send_labels": SEND_LABELS})
        # «بعتها» only when the composer verifiably cleared; a helper
        # that merely pressed something is a false success (live bug
        # 2026-12-17: claimed sent, text still in composer).
        ok = bool(data.get("ok")) and bool(data.get("verified_cleared"))
        detail = data.get("detail", "")
        if ok:
            spoken = "بعتها"
        elif "composer mismatch" in detail:
            spoken = "اللي في الخانة مش الرسالة اللي قلتها، مبعتش حاجة"
        elif "composer empty" in detail:
            spoken = "الخانة فاضية، مفيش حاجة تتبعت"
        else:
            spoken = "معرفتش أبعت، الرسالة لسه في الخانة"
        return {"ok": ok, "verified_cleared": ok,
                "spoken_ar": spoken, "detail": detail, "data": data}
    if op == "click":
        data = run("click", {"label": spec.get("label", "")})
        return {"ok": bool(data.get("ok")),
                "spoken_ar": (f"دوست على {data.get('name') or spec.get('label')}"
                              if data.get("ok") else
                              f"مش لاقي زر {spec.get('label', '')} قدامي"),
                "detail": data.get("detail", ""), "data": data}
    if op == "scroll":
        data = run("scroll", {"direction": spec.get("direction", "down")})
        return {"ok": bool(data.get("ok")), "spoken_ar": describe_ar(spec),
                "detail": data.get("detail", ""), "data": data}
    if op == "keys":
        data = run("keys", {"keys": spec.get("keys", "")})
        return {"ok": bool(data.get("ok")), "spoken_ar": describe_ar(spec),
                "detail": data.get("detail", ""), "data": data}
    return {"ok": False, "spoken_ar": "مش فاهم الأمر ده",
            "detail": f"unknown screen op {op!r}"}
