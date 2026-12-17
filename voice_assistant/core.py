"""Core: safety gate, planner (rule-based + optional LLM), recipes, log.
المساعد الصوتي — نواة الأمان والتخطيط والحفظ."""
import json, re, time, os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from urllib.parse import parse_qs, quote, quote_plus, urlparse

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "logs" / "actions.jsonl"
RECIPES = ROOT / "recipes"
KILL = ROOT / "STOP"          # kill switch: create this file to halt

# --- Risk classification (context-aware) -----------------------------------
# Red = send/delete/pay/buy/transfer/publish/password/OTP family.  A red word
# that is only the *object of inquiry* («ابحث عن طريقة حذف», «سعر الشراء كام؟»,
# «ازاي ابعت ايميل؟») is a yellow search/question, not a red action.  A red
# imperative directed at an object («ابعت الايميل», «دور على كذا وابعت
# النتيجة», «ممكن تبعت...») stays red.  Delete verbs stay red even for
# «امسح الشاشة» — ambiguous, and ambiguous defaults to the safe side.

def _norm(text: str) -> str:
    """Normalize Arabic for matching: strip diacritics/tatweel, unify letters."""
    t = (text or "").lower()
    t = re.sub(r"[ً-ٰٟـ]", "", t)          # harakat + tatweel
    t = t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    t = t.replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    return " ".join(t.split())

# Imperative red verbs (normalized spelling: حوّل -> حول, كلمة -> كلمه).
_RED_IMPERATIVE_AR = (
    "ابعت", "ارسل", "احذف", "امسح", "ادفع", "اشتري", "انشر",
    "تبعت", "ترسل", "تحذف", "تمسح", "تدفع", "تشتري", "تنشر", "تحول",
)
# حوّل alone also means "about" («حول الموضوع»); only money-directed حوّل is red.
_RED_TRANSFER_AR = re.compile(
    r"حول\s+(?:فلوس|مبلغ|جنيه|دولار|يورو|لحساب|لي|لـ|ل\s|\d)")
_RED_NOUN_AR = (
    "ارسال", "حذف", "مسح", "دفع", "شراء", "تحويل", "نشر",
    "باسورد", "كلمه السر", "كود التحقق", "رمز التحقق",
)
_RED_EN = re.compile(
    r"\b(send|sending|delete|deleting|pay|paying|payment|buy|buying|purchase|"
    r"transfer|transferring|publish|publishing|password|otp)\b")
_RED_IMPERATIVE_EN = ("send", "delete", "pay", "buy", "transfer", "publish")
_SENSITIVE = re.compile(r"(باسورد|كلمه السر|كود التحقق|رمز التحقق|\bpassword\b|\botp\b)")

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

# Inquiry framing (normalized): search verb / question word at the start, or
# price/how/method framing around the red word.
_INQUIRY_START = re.compile(
    r"^(?:دورلي|دور|ابحثلي|ابحث|شوفلي|هاتلي|اعرفلي|قولي|قول لي|كم|كام|بكام|ايه|"
    r"امتي|فين|مين|ليه|ازاي|هل|اخبار|سعر|طقس|ما هي|ما هو|يعني ايه|طريقه|كيفيه|"
    r"search|find|look up|how|what|when|where|who|why|price of)\b")
_INQUIRY_FRAMING = re.compile(
    r"(ازاي|طريقه|كيفيه|معني|يعني ايه|سعر|بكام|كام|كم|\bhow\b|\bprice\b)")
_POLITENESS = re.compile(
    r"^(?:يا مساعد|لو سمحت|من فضلك|please|ممكن)\s+")
_REQUEST_BEFORE = re.compile(
    r"(ممكن|عايزك|عاوزك|عايز|عاوز|لو سمحت|من فضلك|please)\s*$")


def _red_positions(t: str) -> list:
    """Start offsets of every red term in normalized text ``t``."""
    positions = []
    for term in _RED_IMPERATIVE_AR + _RED_NOUN_AR:
        start = 0
        while True:
            i = t.find(term, start)
            if i < 0:
                break
            positions.append(i)
            start = i + len(term)
    positions += [m.start() for m in _RED_TRANSFER_AR.finditer(t)]
    positions += [m.start() for m in _RED_EN.finditer(t)]
    return sorted(positions)


def _imperative_positions(t: str) -> list:
    positions = []
    for term in _RED_IMPERATIVE_AR:
        start = 0
        while True:
            i = t.find(term, start)
            if i < 0:
                break
            positions.append(i)
            start = i + len(term)
    positions += [m.start() for m in _RED_TRANSFER_AR.finditer(t)]
    for m in re.finditer(r"\b(" + "|".join(_RED_IMPERATIVE_EN) + r")\b", t):
        positions.append(m.start())
    return sorted(positions)


def _is_imperative_red(t: str) -> bool:
    """True when a red verb is an instruction directed at an object, as
    opposed to the object of a question («ازاي ابعت ايميل؟» is not)."""
    for pos in _imperative_positions(t):
        before = t[:pos]
        # Command-initial imperative (after wake word / politeness).
        if not _POLITENESS.sub("", before).strip(" ،,"):
            return True
        # «... وابعت النتيجة» / «... ثم احذف» — a second directed clause.
        if re.search(r"(?:^|\s)(?:و|ثم|وبعدين|بعدين|and|then)\s*$", before):
            return True
        if before.endswith("و") and (len(before) == 1 or before[-2] == " "):
            return True  # attached conjunction: وابعت
        # «ممكن تبعت» / «عايزك تحذف» / «please send» — a directed request,
        # unless a how/method framing governs it («عايز اعرف ازاي ابعت»).
        tail = " ".join(before.split()[-3:])
        if _REQUEST_BEFORE.search(tail + " ") and not re.search(
                r"(ازاي|طريقه|كيفيه|\bhow\b)", before):
            return True
    return False


def _is_inquiry(t: str, red_positions: list) -> bool:
    if _INQUIRY_START.search(t):
        return True
    first_red = red_positions[0] if red_positions else len(t)
    if _INQUIRY_FRAMING.search(t[:first_red]):
        return True
    # Price question with the price word after the red noun: «الشراء بكام؟»
    if re.search(r"(بكام|سعر)", t):
        return True
    if t.rstrip().endswith(("؟", "?")) and re.search(
            r"(ايه|ازاي|كم|كام|هل|ليه|امتي|فين|\bhow\b|\bwhat\b)", t):
        return True
    return False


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
    """Context-aware risk of a whole command / phrase."""
    t = _norm(text)
    red = _red_positions(t)
    if red:
        if _is_imperative_red(t):
            return "red"
        if _is_inquiry(t, red):
            return "yellow"   # asking/searching *about* a red thing
        return "red"          # red term, no clear inquiry framing: safe side
    if YELLOW.search(text or ""):
        return "yellow"
    return "green"

_GREEN_KINDS = ("screenshot", "note", "wait")

def classify_action(kind: str, target: str = "", value: str = "") -> str:
    """Per-action risk from kind+target+value only (never the whole command).

    screenshot/note/wait are green unless their content is red/sensitive;
    unknown kinds default to yellow, never green.
    """
    kind = (kind or "").strip().lower()
    target, value = target or "", value or ""
    if kind == "note":
        return "red" if classify(value or target) == "red" else "green"
    if kind in ("screenshot", "wait"):
        return "yellow" if _SENSITIVE.search(_norm(target + " " + value)) else "green"
    if kind == "search":
        query = value
        if not query and target:
            query = (parse_qs(urlparse(target).query).get("q") or [""])[0]
        return "red" if classify(query) == "red" else "yellow"
    if kind == "open_url":
        scheme = urlparse(target).scheme.lower()
        if scheme not in ("http", "https"):
            return "red"      # javascript:/file:/data:/... never auto-open
        return "red" if classify(value) == "red" else "yellow"
    if kind == "type":
        # Typing a password/OTP or a red imperative text is manual-only.
        if _SENSITIVE.search(_norm(value)):
            return "red"
        return "red" if classify(value) == "red" else "yellow"
    if kind == "click_text":
        # Clicking «Send»/«حذف»/«ادفع» *is* the red act itself.
        label = target or value
        return "red" if classify(label) == "red" else "yellow"
    if kind in ("open_app", "close_app"):
        return "yellow"       # launching/closing always confirms
    if kind in ("choose_app", "choose_close"):
        return "green"        # asking «تقصد كذا ولا كذا؟» executes nothing
    if kind == "device":
        try:
            from .device_control import risk_of
            return risk_of(json.loads(value or "{}"))
        except Exception:
            return "yellow"
    if kind == "screen":
        try:
            from .screen_control import risk_of
            return risk_of(json.loads(value or "{}"))
        except Exception:
            return "yellow"
    # Unknown kind: yellow by default, red if its content is red.
    return "red" if classify(target + " " + value) == "red" else "yellow"

SITES = {"جوجل": "https://www.google.com", "يوتيوب": "https://www.youtube.com",
         "لينكدإن": "https://www.linkedin.com", "لينكد ان": "https://www.linkedin.com",
         "جيتهاب": "https://github.com", "github": "https://github.com",
         "google": "https://www.google.com", "youtube": "https://www.youtube.com"}

# Site-search extraction (Ahmed bug 2026-12-17): «افتح جوجل دور علي سعر
# الدولار» searched for the WHOLE command.  The query must be only
# «سعر الدولار»: strip wake + open/site/search-verb prefixes, and route
# «افتح يوتيوب دور على X» to YouTube search, not Google.
_SITE_ALIASES = {
    "جوجل": "google", "google": "google",
    "يوتيوب": "youtube", "youtube": "youtube",
    "لينكدإن": "linkedin", "لينكد ان": "linkedin", "linkedin": "linkedin",
    "جيتهاب": "github", "جيت هاب": "github", "github": "github",
}
_SITE_SEARCH_URL = {
    "google": "https://www.google.com/search?q=",
    "youtube": "https://www.youtube.com/results?search_query=",
    "linkedin": "https://www.linkedin.com/search/results/all/?keywords=",
    "github": "https://github.com/search?q=",
}
_SITE_RE = (r"(جوجل|google|يوتيوب|youtube|لينكد\s*ان|لينكدإن|linkedin|"
            r"جيت\s*هاب|جيتهاب|github)")
_OPEN_RE = r"(?:افتحلي|افتحي|افتح|تفتح|خشلي|خش|ادخل|روحلي|روح|open|go\s+to)"
_SEARCHV_RE = (r"(?:دورلي|دور|تدور|ابحثلي|ابحث|تبحث|شوفلي|هاتلي|اعرفلي|"
               r"search|find|look\s+up)")
_PREP_RE = r"(?:عن|على|علي|في|لـ|ل|for|on)"
# «افتح جوجل دور على X» / «افتح يوتيوب X» / «افتح جوجل و دور على X»
_OPEN_SITE_SEARCH = re.compile(
    r"^" + _OPEN_RE + r"\s+(?:على\s+|علي\s+)?" + _SITE_RE +
    r"(?:\s+(?:و|ثم))?\s+(?:و)?(?:" + _SEARCHV_RE +
    r"(?:\s+" + _PREP_RE + r")?\s+)?(.+)$", re.I)
# «ابحث في جوجل عن X» / «دور في يوتيوب على X»
_SEARCH_IN_SITE = re.compile(
    r"^" + _SEARCHV_RE + r"\s+في\s+" + _SITE_RE +
    r"(?:\s+" + _PREP_RE + r")?\s+(.+)$", re.I)
# «في جوجل دور على X» / «جوجل دور على X»
_SITE_FIRST_SEARCH = re.compile(
    r"^(?:في\s+)?" + _SITE_RE + r"\s+(?:و)?" + _SEARCHV_RE +
    r"(?:\s+" + _PREP_RE + r")?\s+(.+)$", re.I)
# Trailing site: «ابحث عن سعر الدولار في جوجل»
_TRAILING_SITE = re.compile(r"\s+في\s+" + _SITE_RE + r"\s*$", re.I)
_WAKE_PREFIX = re.compile(
    r"^(?:يا+|لا|لاه|ياه|ي)\s*مساعد[هة]?\s*[،,]?\s*|"
    r"^(?:ممكن|لو سمحت|من فضلك|please)\s+", re.I)
_FILLER_ONLY = {"بس", "دلوقتي", "الان", "الآن", "now", "please"}


def _clean_query(query: str) -> str:
    q = " ".join((query or "").strip(" .؟?،,").split())
    q = re.sub(r"^(?:عن|على|علي)\s+", "", q)
    return q.strip(" .؟?،,")


def _site_key(name: str) -> str:
    return _SITE_ALIASES.get(" ".join((name or "").lower().split()),
                             "google")


def extract_site_search(command: str):
    """(site_key, query) for explicit site-search commands, else None.

    «افتح جوجل دور علي سعر الدولار» -> ("google", "سعر الدولار")
    «افتح يوتيوب دور على اغنية كذا»  -> ("youtube", "اغنية كذا")
    «ابحث في جوجل عن سعر الدهب»     -> ("google", "سعر الدهب")
    Plain «افتح جوجل» (no query) -> None (stays open_url).
    """
    c = _WAKE_PREFIX.sub("", (command or "").strip())
    for pattern in (_OPEN_SITE_SEARCH, _SEARCH_IN_SITE, _SITE_FIRST_SEARCH):
        m = pattern.search(c)
        if m:
            query = _clean_query(m.group(2))
            if query and query not in _FILLER_ONLY:
                return _site_key(m.group(1)), query
            return None
    return None


def _search_action(query: str, risk: str, site: str = "google") -> Action:
    q = _clean_query(query)
    # A browser search opens a page: yellow (confirm in live mode), unless the
    # command itself is red, in which case the red manual gate stays.
    base = _SITE_SEARCH_URL.get(site, _SITE_SEARCH_URL["google"])
    return Action("search", base + quote_plus(q),
                  q, "red" if risk == "red" else "yellow")

# --- Device settings + installed apps (Ahmed 2026-12-17) ------------------
# «علي الصوت للنص» / «قلل الاضاءه 20%» / «تحكم كامل في كل الاعدادات» /
# «افتح كروم» / «وقف تطبيق كذا».  Ambiguous app -> spoken choices
# («تقصد كذا ولا كذا؟»), never a guessed launch/close.
_OPEN_APP = re.compile(
    r"^(?:افتحلي|افتحي|افتح|شغلي|شغل|open|launch|start)\s+(?:تطبيق\s+|برنامج\s+)?(.+)$", re.I)
_CLOSE_APP = re.compile(
    r"^(?:اقفللي|اقفلي|اقفل|وقفلي|وقف|سكري|سكر|close|stop|kill)\s+"
    r"(?:تطبيق\s+|برنامج\s+)?(.+)$", re.I)
_SITE_ONLY = {"جوجل", "google", "يوتيوب", "youtube", "لينكدإن", "لينكد ان",
              "linkedin", "جيتهاب", "جيت هاب", "github"}


def _device_or_app_plan(command: str, risk: str):
    c = _WAKE_PREFIX.sub("", command.strip())
    try:
        from .device_control import parse_device_command, risk_of
        spec = parse_device_command(c)
    except Exception:
        spec = None
    if spec:
        return Plan(command.strip(), [Action(
            "device", spec.get("op", ""), json.dumps(spec, ensure_ascii=False),
            "red" if risk == "red" else risk_of(spec))], "device")
    close = _CLOSE_APP.search(c)
    opened = None if close else _OPEN_APP.search(c)
    match = close or opened
    if not match:
        return None
    query = _clean_query(match.group(1))
    if not query or _norm(query) in _SITE_ONLY or "://" in query:
        return None
    try:
        from .apps import match_app
        from dataclasses import asdict as _asdict
        best, candidates, confident = match_app(query)
    except Exception:
        best, candidates, confident = None, [], False
    verb = "أقفل" if close else "أفتح"
    if best is None:
        return Plan(command.strip(), [Action(
            "answer", "app-not-found",
            f"مش لاقي تطبيق اسمه {query} على الجهاز", "green")], "apps")
    if not confident and len(candidates) > 1:
        kind = "choose_close" if close else "choose_app"
        return Plan(command.strip(), [Action(
            kind, query,
            json.dumps([_asdict(e) for e in candidates],
                       ensure_ascii=False), "green")], "apps")
    kind = "close_app" if close else "open_app"
    return Plan(command.strip(), [Action(
        kind, best.launch, best.name,
        "red" if risk == "red" else "yellow")], "apps")


def plan_rules(command: str) -> Plan:
    """Deterministic Egyptian-Arabic/English intent planner (offline, free)."""
    c = command.strip()
    risk = classify(c)
    # «موسي وصل لفين؟» / «آخر تقرير؟»: assistant-status bridge answers by
    # voice from the Syncthing-synced status file, never a browser.
    # (assistant_status.detect_status_intent excludes search/open verbs.)
    try:
        from .assistant_status import answer_status_query
        spoken = answer_status_query(c)
    except Exception:
        spoken = None
    if spoken:
        return Plan(c, [Action("answer", "", spoken,
                               "red" if risk == "red" else "green")],
                    "assistant-status")
    # Screen-aware control (Ahmed 2026-12-17): «شوف انا شايف ايه»,
    # «اكتب لميوز كذا», bare «ابعت/ارسل» sends his dictated message
    # (explicit override; «ابعت ايميل» is not bare and stays red).
    try:
        from .screen_control import parse_screen_command, risk_of as _srisk
        screen_spec = parse_screen_command(c)
    except Exception:
        screen_spec = None
    if screen_spec:
        return Plan(c, [Action(
            "screen", screen_spec.get("op", ""),
            json.dumps(screen_spec, ensure_ascii=False),
            _srisk(screen_spec))], "screen")
    # Explicit site search first: «افتح جوجل دور علي سعر الدولار» must
    # search «سعر الدولار» only, never the whole command (Ahmed bug).
    site_search = extract_site_search(c)
    if site_search:
        site, query = site_search
        return Plan(c, [_search_action(query, risk, site)])
    device_or_app = _device_or_app_plan(c, risk)
    if device_or_app is not None:
        return device_or_app
    c = _WAKE_PREFIX.sub("", c)
    m = SEARCH_VERB.search(c)
    if m and m.group(1).strip(" .؟?"):
        query, site = m.group(1), "google"
        trailing = _TRAILING_SITE.search(query)
        if trailing:      # «ابحث عن سعر الدولار في جوجل»
            site = _site_key(trailing.group(1))
            query = query[:trailing.start()]
        return Plan(command.strip(), [_search_action(query, risk, site)])
    m = re.search(r"https?://\S+", c)
    if m:
        return Plan(c, [Action("open_url", m.group(0), "", risk)])
    if re.search(r"(سكرين|صورة الشاشة|screenshot)", c, re.I):
        # «خد سكرين» is green; «خد سكرين وابعتها» keeps the red manual gate.
        return Plan(c, [Action("screenshot", "", "", "red" if risk == "red" else "green")])
    # «كم سعر الدولار النهارده؟» / «سعر الدولار اليوم» / «ايه اخبار الطقس»:
    # a spoken question is a search request, never an empty note.
    if QUESTION_INTENT.search(c) or (c.endswith(("؟", "?")) and len(c.split()) >= 2):
        return Plan(c, [_search_action(c, risk)])
    for name, url in SITES.items():
        if name in c.lower():
            return Plan(c, [Action("open_url", url, name, risk)])
    return Plan(c, [Action("note", "", c, risk)])

# --- Strict LLM plan validation ---------------------------------------------
ALLOWED_KINDS = ("open_url", "search", "type", "click_text", "screenshot",
                 "wait", "note")
MAX_PLAN_STEPS = 8
MAX_TYPE_VALUE = 500
MAX_CLICK_LABEL = 120
MAX_SEARCH_VALUE = 300
MAX_NOTE_VALUE = 500
MAX_URL_LENGTH = 2048
MAX_WAIT_SECONDS = 30.0
_DANGEROUS_SCHEME = re.compile(
    r"^(?:javascript|file|data|blob|about|chrome|vbscript|ftp|ws|wss)\s*:", re.I)


def _valid_http_url(url: str) -> bool:
    if not url or len(url) > MAX_URL_LENGTH or re.search(r"[\s\x00-\x1f]", url):
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False
    if parsed.username or parsed.password:
        return False  # never carry credentials inside a planned URL
    host = parsed.hostname or ""
    return host == "localhost" or "." in host


def validate_plan_actions(data, command: str = "") -> list | None:
    """Validate raw LLM plan JSON -> list[Action], or None if anything is off.

    Strict on purpose: an invalid plan falls back to the rule planner rather
    than executing a partially-trusted plan.  Risk is computed per action
    from kind+target+value; any red action stays red (manual-only) in the
    plan.  ``command`` is accepted for context/logging but deliberately does
    not blanket-taint every action.
    """
    if not isinstance(data, dict):
        return None
    raw = data.get("actions")
    if not isinstance(raw, list) or not (1 <= len(raw) <= MAX_PLAN_STEPS):
        return None
    actions = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        kind = item.get("kind")
        target = item.get("target", "")
        value = item.get("value", "")
        if not isinstance(kind, str) or not isinstance(target, str) \
                or not isinstance(value, str):
            return None
        kind = kind.strip().lower()
        target, value = target.strip(), value.strip()
        if kind not in ALLOWED_KINDS:
            return None
        if kind == "open_url":
            if _DANGEROUS_SCHEME.match(target) or not _valid_http_url(target):
                return None
            if len(value) > MAX_CLICK_LABEL:
                return None
        elif kind == "search":
            if _DANGEROUS_SCHEME.match(target):
                return None
            if len(value) > MAX_SEARCH_VALUE:
                return None
            if not _valid_http_url(target):
                # Invalid/missing target: build the search URL from the query.
                query = value or target
                if not query or len(query) > MAX_SEARCH_VALUE:
                    return None
                value = query
                target = "https://www.google.com/search?q=" + quote_plus(query)
            elif not value:
                value = (parse_qs(urlparse(target).query).get("q") or [""])[0]
        elif kind == "type":
            if not value or len(value) > MAX_TYPE_VALUE:
                return None
            if len(target) > MAX_CLICK_LABEL:
                return None
        elif kind == "click_text":
            label = target or value
            if not label or len(label) > MAX_CLICK_LABEL:
                return None
            target, value = label, value if target else ""
        elif kind == "note":
            if not (value or target) or len(value or target) > MAX_NOTE_VALUE:
                return None
            value = value or target
            target = ""
        elif kind == "wait":
            try:
                seconds = float(value or target or 1)
            except (TypeError, ValueError):
                return None
            if not (0 <= seconds <= MAX_WAIT_SECONDS):
                return None
            target, value = "", str(seconds)
        elif kind == "screenshot":
            if len(target) > 260:
                return None
            value = ""
        actions.append(Action(kind, target, value,
                              classify_action(kind, target, value)))
    return actions


def plan_llm(command: str, cfg: dict) -> Plan | None:
    """Optional planner: local Ollama or Gemini free key from env.
    Returns None on any failure -> caller falls back to rules."""
    import urllib.request
    cfg = cfg or {}
    prompt = ("حوّل الأمر ده لخطة JSON بس: {\"actions\":[{\"kind\":"
              "\"open_url|search|type|click_text|screenshot|wait|note\","
              "\"target\":\"\",\"value\":\"\"}]} من غير شرح. الأمر: " + command)
    try:
        if cfg.get("planner") == "ollama":
            base = (cfg.get("ollama_url") or "http://localhost:11434").rstrip("/")
            req = urllib.request.Request(base + "/api/generate",
                data=json.dumps({"model": cfg.get("ollama_model") or "qwen2.5:7b",
                                 "prompt": prompt, "stream": False}).encode(),
                headers={"Content-Type": "application/json"})
            out = json.loads(urllib.request.urlopen(req, timeout=60).read())["response"]
        elif cfg.get("planner") == "gemini" and os.environ.get("GEMINI_API_KEY"):
            model = cfg.get("gemini_model") or "gemini-2.5-flash"
            # API key goes in the x-goog-api-key header, never in the URL
            # (URLs end up in logs/proxies; headers do not).
            url = ("https://generativelanguage.googleapis.com/v1beta/models/"
                   + quote(model, safe="") + ":generateContent")
            req = urllib.request.Request(url, data=json.dumps(
                {"contents": [{"parts": [{"text": prompt}]}]}).encode(),
                headers={"Content-Type": "application/json",
                         "x-goog-api-key": os.environ["GEMINI_API_KEY"]})
            out = json.loads(urllib.request.urlopen(req, timeout=60).read())["candidates"][0]["content"]["parts"][0]["text"]
        else:
            return None
        match = re.search(r"\{.*\}", out, re.S)
        if not match:
            return None
        acts = validate_plan_actions(json.loads(match.group(0)), command)
        if acts is None:
            return None
        return Plan(command, acts, cfg["planner"])
    except Exception:
        return None

def make_plan(command: str, cfg: dict) -> Plan:
    """Direct spoken answers first (no browser), then LLM/rules.

    Ahmed: simple things that do not need a browser are answered directly
    by voice (dollar price, time, math, weather, «موسي وصل لفين؟»).
    Browser search stays for explicit search/open or browsing questions.
    """
    cfg = cfg or {}
    if cfg.get("direct_answers", True):
        try:
            from .assistant_status import answer_status_query
            status_text = answer_status_query(command, cfg)
            if status_text:
                return Plan(command, [Action("answer", "", status_text, "green")],
                            "assistant-status")
        except Exception:
            pass
        try:
            from .answers import answer_direct
            direct = answer_direct(command)
            if direct is not None:
                return Plan(command, [Action("answer", direct.intent,
                                             direct.text_ar, "green")],
                            "direct-answer")
        except Exception:
            pass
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
    answer = input_fn("Type yes or tamam to execute, anything else cancels: ")
    answer = answer.strip().strip(".!؟?،,").lower()
    return answer in ("تمام", "tamam", "ايوه", "أيوه", "ايوا", "أيوة", "yes")

def log(event: dict):
    LOG.parent.mkdir(exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), **event}, ensure_ascii=False) + "\n")

def save_recipe(name: str, plan: Plan):
    RECIPES.mkdir(exist_ok=True)
    safe = re.sub(r"[^\w\-]+", "_", name).strip("_") or "recipe"
    p = RECIPES / (safe + ".json")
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

_RISK_ORDER = {"green": 0, "yellow": 1, "red": 2}

def load_recipe(name: str) -> Plan:
    """Load a recipe by bare name.  Path traversal is rejected outright:
    no separators, no ``..``, no absolute/drive paths — recipes live in
    RECIPES and nowhere else."""
    if not isinstance(name, str) or not name.strip() \
            or "/" in name or "\\" in name or ".." in name \
            or "\x00" in name or ":" in name or name.strip().startswith("."):
        raise ValueError(f"invalid recipe name: {name!r}")
    path = (RECIPES / (name.strip() + ".json")).resolve()
    if path.parent != RECIPES.resolve():
        raise ValueError(f"invalid recipe name: {name!r}")
    d = json.loads(path.read_text(encoding="utf-8"))
    actions = []
    for a in d["actions"]:
        a = {k: a.get(k, "") for k in ("kind", "target", "value", "risk")}
        a["risk"] = a["risk"] if a["risk"] in _RISK_ORDER else "yellow"
        if a.get("kind") in ("open_url", "search"):
            a["target"] = _resolve_recipe_target(a.get("target", ""))
        # A stored risk can only be raised, never lowered, by re-classifying
        # the action itself (a recipe claiming click «Send» is green is
        # lying).  Exception: a recipe's local demo file:// target is a
        # deliberate, user-saved local page — cap that at yellow instead of
        # the red an LLM-planned file: target would get.
        computed = classify_action(a["kind"], a["target"], a["value"])
        if a["kind"] in ("open_url", "search") \
                and a["target"].lower().startswith("file://") \
                and computed == "red":
            computed = "yellow"
        if _RISK_ORDER[computed] > _RISK_ORDER[a["risk"]]:
            a["risk"] = computed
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
