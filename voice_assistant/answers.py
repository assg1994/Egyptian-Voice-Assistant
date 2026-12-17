"""Direct answers by voice — no browser for simple questions.

إجابات مباشرة بالصوت للحاجات البسيطة: «سعر الدولار» يتقال علطول،
من غير ما نفتح براوزر. الأخبار والبحث الصريح («دور على...») مش هنا —
دول يروحوا لمسار البراوزر.

Contract for the coordinator/planner:
    intent = detect_direct_intent(command)      # str | None
    ans = answer_direct(command)                # DirectAnswer | None
    if ans: tts.speak(ans.text_ar)              # never a browser

Rules baked in:
- Explicit search/open verbs («دور على», «ابحث», «افتح») are NOT direct,
  except «قولي سعر الدولار» style, which is exactly the direct case.
- News («اخبار...») is NOT direct; it needs browsing.
- Currency uses the free no-key open.er-api.com mid/interbank rate. That is
  NOT an Egyptian bank buy/sell rate, so the spoken answer always names the
  source and the update date and says the bank rate may differ.
- Weather uses free no-key Open-Meteo, default Cairo.
- Offline: say so honestly and only then offer to open a search.
- Spoken replies stay short (target < ~25 words; see tts.truncate_for_speech).
- Math is evaluated with a whitelisted AST walker — never eval().

Pure stdlib. Network fetchers and the clock are injectable for tests.
"""
import ast
import json
import os
import re
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime

try:  # reuse the planner's Egyptian number-word normalizer when present
    from .normalize import normalize_numbers as _normalize_numbers
except Exception:  # pragma: no cover - standalone use
    def _normalize_numbers(text):
        return str(text)


# ---------------------------------------------------------------------------
# Text normalization for matching (matching only; display keeps the original)
# ---------------------------------------------------------------------------
_DIGITS = {}
for _i in range(10):
    _DIGITS[chr(0x0660 + _i)] = str(_i)   # ٠-٩
    _DIGITS[chr(0x06F0 + _i)] = str(_i)   # ۰-۹
_DIGITS["٫"] = "."
_HARAKAT = "ًٌٍَُِّْٰـ"


def _norm(text):
    """Fold a command for intent matching: digits, hamza/ة/ى, punctuation."""
    t = "".join(_DIGITS.get(ch, ch) for ch in str(text or ""))
    t = "".join(ch for ch in t if ch not in _HARAKAT)
    t = (t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
          .replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و")
          .replace("ئ", "ي"))
    t = re.sub(r"[؟?،,.!؛;:«»\"'()\[\]]", " ", t)
    return " ".join(t.lower().split())


# ---------------------------------------------------------------------------
# Egyptian number words (spoken output)
# ---------------------------------------------------------------------------
_ONES = ["صفر", "واحد", "اتنين", "تلاتة", "أربعة", "خمسة", "ستة", "سبعة",
         "تمانية", "تسعة", "عشرة", "حداشر", "اتناشر", "تلتاشر", "اربعتاشر",
         "خمستاشر", "ستاشر", "سبعتاشر", "تمنتاشر", "تسعتاشر"]
_TENS = {20: "عشرين", 30: "تلاتين", 40: "اربعين", 50: "خمسين", 60: "ستين",
         70: "سبعين", 80: "تمانين", 90: "تسعين"}
_HUNDREDS = {100: "ميه", 200: "متين", 300: "تلتميه", 400: "ربعميه",
             500: "خمسميت", 600: "ستميه", 700: "سبعميه", 800: "تمنميه",
             900: "تسعميه"}


def _under_1000(n):
    parts = []
    h, rest = divmod(n, 100)
    if h:
        parts.append(_HUNDREDS[h * 100])
    if rest:
        if rest < 20:
            parts.append(_ONES[rest])
        else:
            t, u = divmod(rest, 10)
            if u:
                parts.append(_ONES[u] + " و" + _TENS[t * 10])
            else:
                parts.append(_TENS[t * 10])
    return " و".join(parts)


def _int_words(n):
    if n == 0:
        return "صفر"
    if n < 0:
        return "سالب " + _int_words(-n)
    parts = []
    billions, rest = divmod(n, 1_000_000_000)
    millions, rest = divmod(rest, 1_000_000)
    thousands, rest = divmod(rest, 1000)
    if billions:
        parts.append("مليار" if billions == 1 else
                     "مليارين" if billions == 2 else
                     _under_1000(billions) + " مليار")
    if millions:
        parts.append("مليون" if millions == 1 else
                     "مليونين" if millions == 2 else
                     _under_1000(millions) + " مليون")
    if thousands:
        if thousands == 1:
            parts.append("ألف")
        elif thousands == 2:
            parts.append("ألفين")
        elif thousands <= 10:
            parts.append(_ONES[thousands] + " آلاف")
        else:
            parts.append(_under_1000(thousands) + " ألف")
    if rest:
        parts.append(_under_1000(rest))
    return " و".join(parts)


def number_to_egyptian_words(n, money=False):
    """54.20 -> «أربعة وخمسين فاصلة عشرين»; money=True -> «... جنيه وعشرين قرش».

    Integers: واحد، اتنين، حداشر، خمسة وعشرين، ميه، ربعميه، خمسميت،
    ألف، ألفين، تلات آلاف، مليون. Money rounds to piastres (2 decimals).
    """
    try:
        value = float(n)
    except (TypeError, ValueError):
        return str(n)
    if money:
        total_piastres = int(round(abs(value) * 100))
        pounds, piastres = divmod(total_piastres, 100)
        sign = "سالب " if value < 0 else ""
        if pounds == 0 and piastres == 0:
            return "صفر جنيه"
        parts = []
        if pounds:
            parts.append("جنيه واحد" if pounds == 1 else
                         _int_words(pounds) + " جنيه")
        if piastres:
            parts.append("قرش واحد" if piastres == 1 else
                         _int_words(piastres) + " قرش")
        return sign + " و".join(parts)
    if value == int(value):
        return _int_words(int(value))
    sign = "سالب " if value < 0 else ""
    whole = int(abs(value))
    frac_text = ("%.10f" % (abs(value) - whole)).rstrip("0").split(".")[1]
    frac = int(frac_text)
    # 54.20 -> فاصلة عشرين (read the fraction as a number, trailing zero
    # kept via the 2-digit read); 3.5 -> فاصلة خمسة; 1.05 -> فاصلة صفر خمسة.
    if len(frac_text) == 2 and frac_text[0] == "0":
        frac_words = "صفر " + _int_words(frac)
    elif len(frac_text) > 2:
        frac_words = " ".join(_ONES[int(d)] for d in frac_text)
    else:
        frac_words = _int_words(frac)
    return "%s%s فاصلة %s" % (sign, _int_words(whole), frac_words)


# ---------------------------------------------------------------------------
# Intent detection
# ---------------------------------------------------------------------------
# Explicit search/open verbs -> browser path, never direct.
_SEARCH_OPEN = re.compile(
    r"^(دورلي|دور|ابحثلي|ابحث|افتحلي|افتح|شوفلي|هاتلي|اعرفلي|"
    r"search|find|open|look up)\b")
# «قولي سعر الدولار» IS direct: strip the soft prefix, then re-detect.
_SOFT_PREFIX = re.compile(
    r"^(قولي|قول لي|قوللي|عايز اعرف|عاوز اعرف|ممكن تقولي|"
    r"من فضلك|لو سمحت)\s+")

_CURRENCIES = [
    # (pattern on normalized text, code, spoken name, display name)
    (re.compile(r"جنيه\s+استرليني|استرليني"), "GBP", "الجنيه الاسترليني", "GBP"),
    (re.compile(r"دولار"), "USD", "الدولار", "USD"),
    (re.compile(r"يورو"), "EUR", "اليورو", "EUR"),
    (re.compile(r"ريال"), "SAR", "الريال السعودي", "SAR"),
    (re.compile(r"درهم"), "AED", "الدرهم الإماراتي", "AED"),
]

_CITIES = {  # normalized name -> (spoken, lat, lon); default Cairo
    "القاهره": ("القاهرة", 30.0444, 31.2357),
    "الجيزه": ("الجيزة", 30.0131, 31.2089),
    "اسكندريه": ("اسكندرية", 31.2001, 29.9187),
    "الاسكندريه": ("اسكندرية", 31.2001, 29.9187),
    "المنصوره": ("المنصورة", 31.0409, 31.3785),
    "طنطا": ("طنطا", 30.7865, 31.0004),
    "اسيوط": ("أسيوط", 27.1783, 31.1859),
    "الاقصر": ("الأقصر", 25.6872, 32.6396),
    "اسوان": ("أسوان", 24.0889, 32.8998),
    "بورسعيد": ("بورسعيد", 31.2653, 32.3019),
    "السويس": ("السويس", 29.9668, 32.5498),
    "الاسماعيليه": ("الإسماعيلية", 30.5965, 32.2715),
    "شرم الشيخ": ("شرم الشيخ", 27.9158, 34.3310),
    "الغردقه": ("الغردقة", 27.2579, 33.8116),
    "الفيوم": ("الفيوم", 29.3084, 30.8428),
    "بني سويف": ("بني سويف", 29.0661, 31.0994),
    "المنيا": ("المنيا", 28.1099, 30.7503),
    "سوهاج": ("سوهاج", 26.5570, 31.6948),
    "قنا": ("قنا", 26.1551, 32.7160),
    "دبي": ("دبي", 25.2048, 55.2708),
    "الرياض": ("الرياض", 24.7136, 46.6753),
    "لندن": ("لندن", 51.5074, -0.1278),
}


def _strip_soft(t):
    prev = None
    while prev != t:
        prev = t
        t = _SOFT_PREFIX.sub("", t)
    return t


# Ahmed's phrasing «اخبار الشغل ايه» is not in assistant_status' progress
# pattern yet; match it here and delegate the reading to the bridge.
_MUSE_STATUS_EXTRA = re.compile(r"اخبار الشغل|الشغل اخباره|موسي وصل|موسي عمل")


def _is_muse_status(command, t):
    if _MUSE_STATUS_EXTRA.search(t):
        return True
    try:
        from .assistant_status import detect_status_intent
        return detect_status_intent(command) is not None
    except Exception:
        return False


def _currency_of(t):
    for pattern, code, spoken, disp in _CURRENCIES:
        if pattern.search(t):
            return code, spoken, disp
    return None


def _is_math(t):
    return _parse_math(t) is not None


def detect_direct_intent(command):
    """Return 'time'|'date'|'math'|'greeting'|'battery'|'currency'|'weather'
    or None (None = let the planner/browser path handle it)."""
    t = _strip_soft(_norm(command))
    if not t:
        return None
    if _SEARCH_OPEN.search(t):
        return None
    # «موسي وصل لفين؟» / «اخبار الشغل ايه» — Muse's latest status by voice,
    # no browser. Detection/reading live in assistant_status.py (bridge);
    # delegate lazily, never build a parallel status reader here.
    if _is_muse_status(command, t):
        return "muse_status"
    # News needs browsing. («اخبار الطقس» is weather, handled below.)
    if re.search(r"\b(اخبار|نشرة|عناوين)\b", t) and not re.search(
            r"طقس|حراره|الجو", t):
        return None
    if re.search(r"^(ازيك|ازيكم|عامل ايه|عامله ايه|صباح الخير|صباح النور|"
                 r"مساء الخير|مساء النور|السلام عليكم|سلام عليكم|اهلا|"
                 r"هلا|مرحبا|هاي|hello|hi)\b", t) and len(t.split()) <= 5:
        return "greeting"
    if re.search(r"الساعه كام|كام الساعه|الوقت كام|الساعه دلوقتي|"
                 r"what time", t):
        return "time"
    if re.search(r"النهارده ايه|النهارده يوم ايه|احنا في يوم ايه|"
                 r"تاريخ النهارده|تاريخ اليوم|ايه التاريخ|كام في الشهر|"
                 r"النهارده كام|what day|what date", t):
        return "date"
    if re.search(r"بطاريه|نسبه الشحن|الشحن كام|اللاب مشحون|battery", t):
        return "battery"
    if _currency_of(t) and re.search(
            r"سعر|بكام|كام|تحويل|حول|يساوي|يعمل|النهارده|اليوم|دلوقتي|"
            r"\d", t):
        return "currency"
    if re.search(r"طقس|حراره|الجو عامل|الجو ايه|درجه الحراره|weather", t):
        return "weather"
    if _is_math(t):
        return "math"
    return None


# ---------------------------------------------------------------------------
# Math: Egyptian phrasing -> expression -> whitelisted AST evaluation
# ---------------------------------------------------------------------------
_MATH_WORDS = [
    (re.compile(r"\bزايد\b|\bزائد\b|\bجمع\b|\bاضافه\b"), "+"),
    (re.compile(r"\bناقص\b|\bطرح\b"), "-"),
    (re.compile(r"\bمضروب في\b|\bضرب\b|\bفي\b|×|\*"), "*"),
    (re.compile(r"\bمقسوم علي\b|\bمقسوم على\b|\bقسمه\b|\bعلي\b|\bعلى\b|÷"), "/"),
    (re.compile(r"\bاس\b|\^"), "**"),
]
_EXPR_CHARS = re.compile(r"^[\d\s\.\+\-\*/%\(\)]+$")


def _parse_math(t):
    """Normalized command -> (expression, percent_of) or None.

    Accepts «كام ٥ في ٦», «احسب ١٢ زائد ٣», «خمسة في ستة»,
    «٢٠٪ من ٥٠٠», «عشرين في المية من خمسميت». Anything with leftover
    words (or code-like text) is rejected, so injection strings such as
    «احسب __import__('os')» never reach the evaluator.
    """
    s = _normalize_numbers(t)          # خمسة -> 5, عشرين في المية -> 20%
    s = _norm(s)
    s = re.sub(r"^(احسبلي|احسب|حساب|كام|كم|يساوي كام|الناتج)\s+", "", s)
    s = re.sub(r"\s+(يساوي كام|يساوي|كام|بكام)$", "", s)
    s = s.replace("٪", "%").replace("في الميه", "%").replace("في المية", "%")
    # Percent-of: «20% من 500» -> 20/100*500
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*%\s*من\s*(\d+(?:\.\d+)?)", s)
    if m:
        return "%s/100*%s" % (m.group(1), m.group(2)), True
    for pattern, op in _MATH_WORDS:
        s = pattern.sub(" %s " % op, s)
    s = " ".join(s.split())
    if not s or not _EXPR_CHARS.match(s):
        return None
    if not re.search(r"\d\s*[\+\-\*/%]\s*\(?\s*\d", s):
        return None                     # a bare number is not a question
    if len(s) > 80:
        return None
    return s, False


def _safe_eval(expr):
    """Evaluate an arithmetic expression via a whitelisted AST walk."""
    tree = ast.parse(expr, mode="eval")

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)) and \
                    not isinstance(node.value, bool):
                return float(node.value)
            raise ValueError("bad constant")
        if isinstance(node, ast.UnaryOp) and isinstance(
                node.op, (ast.UAdd, ast.USub)):
            v = walk(node.operand)
            return v if isinstance(node.op, ast.UAdd) else -v
        if isinstance(node, ast.BinOp) and isinstance(
                node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div,
                          ast.Mod, ast.Pow)):
            a, b = walk(node.left), walk(node.right)
            if isinstance(node.op, ast.Pow) and (abs(b) > 12 or abs(a) > 1e6):
                raise ValueError("power too large")
            if isinstance(node.op, (ast.Div, ast.Mod)) and b == 0:
                raise ZeroDivisionError("division by zero")
            if isinstance(node.op, ast.Add):
                r = a + b
            elif isinstance(node.op, ast.Sub):
                r = a - b
            elif isinstance(node.op, ast.Mult):
                r = a * b
            elif isinstance(node.op, ast.Div):
                r = a / b
            elif isinstance(node.op, ast.Mod):
                r = a % b
            else:
                r = a ** b
            if abs(r) > 1e15:
                raise ValueError("result too large")
            return r
        raise ValueError("disallowed node: %s" % type(node).__name__)

    return walk(tree)


# ---------------------------------------------------------------------------
# DirectAnswer + per-intent answers
# ---------------------------------------------------------------------------
@dataclass
class DirectAnswer:
    text_ar: str                 # spoken text (short, Egyptian)
    display_text: str            # on-screen text (digits allowed)
    intent: str
    source: str = ""             # e.g. "open.er-api.com", "Open-Meteo"
    stale: bool = False          # cached/old data, said honestly
    data: dict = field(default_factory=dict)


_WEEKDAYS = ["الاتنين", "التلات", "الأربع", "الخميس", "الجمعة", "السبت", "الحد"]
_MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو",
           "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
_HOUR_WORDS = ["اتناشر", "واحدة", "اتنين", "تلاتة", "أربعة", "خمسة", "ستة",
               "سبعة", "تمانية", "تسعة", "عشرة", "حداشر"]


def _spoken_time(now):
    h24, minute = now.hour, now.minute
    if h24 < 5:
        period = "بالليل"
    elif h24 < 12:
        period = "الصبح"
    elif h24 < 15:
        period = "الضهر"
    elif h24 < 18:
        period = "العصر"
    elif h24 < 20:
        period = "المغرب"
    else:
        period = "بالليل"
    hour = h24 % 12
    if minute == 0:
        tail = ""
    elif minute == 15:
        tail = " وربع"
    elif minute == 20:
        tail = " وتلت"
    elif minute == 30:
        tail = " ونص"
    elif minute == 40:
        hour, tail = (hour + 1) % 12, " إلا تلت"
    elif minute == 45:
        hour, tail = (hour + 1) % 12, " إلا ربع"
    elif minute in (50, 55):
        hour = (hour + 1) % 12
        tail = " إلا " + number_to_egyptian_words(60 - minute)
    elif minute < 30:
        tail = " و" + number_to_egyptian_words(minute) + \
               (" دقيقة" if minute == 1 else " دقايق" if minute <= 10 else " دقيقة")
    else:
        tail = " و" + number_to_egyptian_words(minute) + " دقيقة"
    return "الساعة %s%s %s" % (_HOUR_WORDS[hour], tail, period)


def _answer_time(now):
    spoken = _spoken_time(now)
    return DirectAnswer(spoken, "%02d:%02d — %s" % (now.hour, now.minute, spoken),
                        "time", source="clock")


def _answer_date(now):
    spoken = "النهارده %s، %s %s %s" % (
        _WEEKDAYS[now.weekday()], number_to_egyptian_words(now.day),
        _MONTHS[now.month - 1], number_to_egyptian_words(now.year))
    return DirectAnswer(spoken, now.strftime("%Y-%m-%d") + " — " + spoken,
                        "date", source="clock")


def _answer_greeting(t, now):
    if "صباح" in t:
        spoken = "صباح النور، عامل ايه؟"
    elif "مساء" in t:
        spoken = "مساء النور، عامل ايه؟"
    elif "سلام" in t:
        spoken = "وعليكم السلام، عامل ايه؟"
    elif "ازيك" in t or "عامل" in t:
        spoken = "الحمد لله تمام، انت عامل ايه؟"
    else:
        spoken = ("صباح النور، عامل ايه؟" if now.hour < 12
                  else "مساء النور، عامل ايه؟")
    return DirectAnswer(spoken, spoken, "greeting")


def _answer_math(t):
    parsed = _parse_math(t)
    if not parsed:
        return None
    expr, _percent = parsed
    try:
        result = _safe_eval(expr)
    except ZeroDivisionError:
        spoken = "مينفعش نقسم على صفر"
        return DirectAnswer(spoken, spoken, "math", data={"expr": expr})
    except Exception:
        return None
    if result == int(result):
        result = int(result)
        spoken = "الناتج %s" % number_to_egyptian_words(result)
    else:
        result = round(result, 4)
        spoken = "الناتج %s" % number_to_egyptian_words(result)
    return DirectAnswer(spoken, "%s = %s" % (expr, result), "math",
                        data={"expr": expr, "result": result})


def _read_battery():
    """(percent, plugged) or None. Windows ctypes, then psutil if present."""
    if os.name == "nt":
        try:
            import ctypes

            class _Status(ctypes.Structure):
                _fields_ = [("ACLineStatus", ctypes.c_ubyte),
                            ("BatteryFlag", ctypes.c_ubyte),
                            ("BatteryLifePercent", ctypes.c_ubyte),
                            ("SystemStatusFlag", ctypes.c_ubyte),
                            ("BatteryLifeTime", ctypes.c_ulong),
                            ("BatteryFullLifeTime", ctypes.c_ulong)]

            status = _Status()
            if ctypes.windll.kernel32.GetSystemPowerStatus(
                    ctypes.byref(status)):
                percent = status.BatteryLifePercent
                if percent == 255:      # unknown per Win32 docs
                    return None
                return percent, status.ACLineStatus == 1
        except Exception:
            pass
    try:
        import psutil
        batt = psutil.sensors_battery()
        if batt is not None:
            return round(batt.percent), bool(batt.power_plugged)
    except Exception:
        pass
    return None


def _answer_battery(battery_fn=None):
    info = (battery_fn or _read_battery)()
    if not info:
        spoken = "مش قادر أعرف نسبة البطارية دلوقتي"
        return DirectAnswer(spoken, spoken, "battery", stale=True)
    percent, plugged = info
    spoken = "البطارية %s في المية%s" % (
        number_to_egyptian_words(percent),
        " وبتتشحن" if plugged else " ومش بتتشحن")
    return DirectAnswer(spoken, "Battery %s%%%s" % (
        percent, " (charging)" if plugged else ""), "battery",
        data={"percent": percent, "plugged": plugged})


# ---------------------------------------------------------------------------
# Currency (open.er-api.com, free, no key) + weather (Open-Meteo, no key)
# ---------------------------------------------------------------------------
_CACHE_TTL = 1800                 # 30 minutes
_mem_cache = {}                   # base -> (fetched_at_epoch, payload)


def _http_json(url, timeout=6):
    req = urllib.request.Request(
        url, headers={"User-Agent": "egyptian-voice-assistant/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _default_currency_fetch(base):
    return _http_json("https://open.er-api.com/v6/latest/" + base)


def _default_weather_fetch(lat, lon):
    return _http_json(
        "https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
        "&current=temperature_2m,relative_humidity_2m,weather_code,"
        "wind_speed_10m&timezone=auto" % (lat, lon))


def _load_file_cache(cache_path):
    try:
        with open(cache_path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _save_file_cache(cache_path, data):
    try:
        tmp = str(cache_path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, cache_path)
    except Exception:
        pass


def _currency_payload(base, fetch, cache_path, now_epoch):
    """(payload, stale) — fresh cache, else fetch, else expired cache."""
    cached = _mem_cache.get(base)
    if cached and now_epoch - cached[0] < _CACHE_TTL:
        return cached[1], False
    file_cache = _load_file_cache(cache_path) if cache_path else {}
    entry = file_cache.get(base)
    if entry and now_epoch - entry.get("fetched_at", 0) < _CACHE_TTL:
        _mem_cache[base] = (entry["fetched_at"], entry["payload"])
        return entry["payload"], False
    try:
        payload = fetch(base)
        if not payload or "EGP" not in (payload.get("rates") or {}):
            raise ValueError("bad currency payload")
    except Exception:
        if cached:
            return cached[1], True
        if entry:
            return entry["payload"], True
        return None, True
    _mem_cache[base] = (now_epoch, payload)
    if cache_path:
        file_cache[base] = {"fetched_at": now_epoch, "payload": payload}
        _save_file_cache(cache_path, file_cache)
    return payload, False


def _rate_date_words(payload, now):
    """('النهاردة'|'امبارح'|'يوم ١٥ ديسمبر', is_today) from the API stamp."""
    raw = payload.get("time_last_update_utc") or ""
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%Y-%m-%dT%H:%M:%S%z",
                "%Y-%m-%d %H:%M:%S"):
        try:
            stamp = datetime.strptime(raw.strip(), fmt)
            break
        except ValueError:
            stamp = None
    if stamp is None:
        return "آخر تحديث معروف", False
    delta = (now.date() - stamp.date()).days
    if delta <= 0:
        return "النهاردة", True
    if delta == 1:
        return "امبارح", False
    return "يوم %s %s" % (number_to_egyptian_words(stamp.day),
                           _MONTHS[stamp.month - 1]), False


def _answer_currency(t, now, fetchers, cache_path):
    found = _currency_of(t)
    if not found:
        return None
    code, spoken_name, _disp = found
    # Optional amount: «١٠٠ دولار بكام جنيه» / «حول ٥٠ يورو».
    amount = None
    t_amount = _norm(_normalize_numbers(t))   # «ميت دولار» -> «100 دولار»
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:دولار|يورو|ريال|درهم|استرليني)",
                  t_amount)
    if m:
        amount = float(m.group(1))
    fetch = (fetchers or {}).get("currency") or _default_currency_fetch
    payload, cache_stale = _currency_payload(
        code, fetch, cache_path, time.time())
    if payload is None:
        spoken = ("مش قادر أوصل للنت دلوقتي عشان أجيب سعر %s، "
                  "تحب أفتحلك البحث؟" % spoken_name)
        return DirectAnswer(spoken, spoken, "currency",
                            source="offline", stale=True,
                            data={"code": code, "offline": True})
    rate = float(payload["rates"]["EGP"])
    when, is_today = _rate_date_words(payload, now)
    stale = cache_stale or not is_today
    # Honest source: this is the global mid/interbank rate, not a bank rate.
    honesty = "ده سعر السوق العالمي آخر تحديث %s، سعر البنك ممكن يختلف شوية" % when
    if amount and amount != 1:
        total = amount * rate
        spoken = "%s %s يعملوا حوالي %s، %s" % (
            number_to_egyptian_words(amount), spoken_name.replace("ال", "", 1),
            number_to_egyptian_words(total, money=True), honesty)
        display = "%s %s = %.2f EGP (rate %.4f, open.er-api.com, %s)" % (
            amount, code, total, rate, payload.get("time_last_update_utc", ""))
    else:
        spoken = "%s النهارده بحوالي %s، %s" % (
            spoken_name, number_to_egyptian_words(rate, money=True), honesty)
        display = "1 %s = %.2f EGP (open.er-api.com mid rate, %s)" % (
            code, rate, payload.get("time_last_update_utc", ""))
    return DirectAnswer(spoken, display, "currency",
                        source="open.er-api.com", stale=stale,
                        data={"code": code, "rate_egp": rate,
                              "amount": amount})


_WEATHER_CODES = {
    0: "الجو صافي", 1: "الجو صافي غالباً", 2: "فيه شوية سحاب",
    3: "الجو مغيم", 45: "فيه شبورة", 48: "فيه شبورة",
    51: "فيه رذاذ خفيف", 53: "فيه رذاذ", 55: "فيه رذاذ تقيل",
    61: "فيه مطر خفيف", 63: "فيه مطر", 65: "فيه مطر تقيل",
    71: "فيه تلج خفيف", 73: "فيه تلج", 75: "فيه تلج تقيل",
    80: "فيه مطر متقطع", 81: "فيه مطر متقطع", 82: "فيه مطر تقيل متقطع",
    95: "فيه رعد وبرق", 96: "فيه رعد وبرق", 99: "فيه رعد وبرق",
}


def _answer_weather(t, fetchers):
    city, lat, lon = "القاهرة", 30.0444, 31.2357
    for name in sorted(_CITIES, key=len, reverse=True):
        if name in t:
            city, lat, lon = _CITIES[name]
            break
    fetch = (fetchers or {}).get("weather") or _default_weather_fetch
    try:
        payload = fetch(lat, lon)
        current = payload["current"]
        temp = float(current["temperature_2m"])
    except Exception:
        spoken = ("مش قادر أوصل للنت دلوقتي عشان أجيب طقس %s، "
                  "تحب أفتحلك البحث؟" % city)
        return DirectAnswer(spoken, spoken, "weather", source="offline",
                            stale=True, data={"city": city, "offline": True})
    desc = _WEATHER_CODES.get(int(current.get("weather_code", -1)), "")
    spoken = "الحرارة في %s دلوقتي حوالي %s درجة%s" % (
        city, number_to_egyptian_words(round(temp)),
        "، " + desc if desc else "")
    display = "%s: %.1f°C, humidity %s%%, wind %s km/h (Open-Meteo, %s)" % (
        city, temp, current.get("relative_humidity_2m", "?"),
        current.get("wind_speed_10m", "?"), current.get("time", ""))
    return DirectAnswer(spoken, display, "weather", source="Open-Meteo",
                        data={"city": city, "temp_c": temp})


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def _answer_muse_status(command, now, status_loader=None, status_cfg=None):
    """Delegate to assistant_status.answer_status_query (bridge-owned).

    Planner contract (per assistant_status.py): wrap the spoken text in
    Action(kind='answer', value=text, risk='green'); wake_service speaks
    kind='answer' and never opens a browser. Missing status is answered
    honestly by the bridge («لسه موصلنيش أي تقرير...») — never invented.
    status_loader: injectable fn(command) -> str | None for tests.
    """
    if status_loader is not None:
        text = status_loader(command)
    else:
        try:
            from .assistant_status import answer_status_query
        except Exception:
            text = None
        else:
            aware = now if now.tzinfo else now.astimezone()
            text = answer_status_query(command, cfg=status_cfg, now=aware)
            if text is None:
                # Our extra phrasing («اخبار الشغل ايه») matched here but
                # not in the bridge pattern: ask it canonically instead.
                text = answer_status_query("موسي وصل لفين",
                                           cfg=status_cfg, now=aware)
    if not text:
        text = ("لسه معنديش تقرير حالة جاهز، "
                "أول ما موسي يبعت تحديث هقولهولك")
    stale = ("لسه موصلنيش" in text or "لسه معنديش" in text
             or "آخر تحديث" in text)
    return DirectAnswer(text, text, "muse_status",
                        source="assistant_status", stale=stale)


def answer_direct(command, now=None, fetchers=None, cache_path=None,
                  battery_fn=None, status_loader=None, status_cfg=None):
    """Answer a simple question directly, or None if it needs the browser.

    now: injectable datetime. fetchers: {"currency": fn(base)->dict,
    "weather": fn(lat, lon)->dict}. cache_path: optional currency file
    cache. battery_fn: injectable () -> (percent, plugged) | None.
    status_loader/status_cfg: muse_status injection / bridge config.
    """
    now = now or datetime.now()
    t = _strip_soft(_norm(command))
    intent = detect_direct_intent(command)
    if intent is None:
        return None
    if intent == "muse_status":
        return _answer_muse_status(command, now, status_loader, status_cfg)
    if intent == "time":
        return _answer_time(now)
    if intent == "date":
        return _answer_date(now)
    if intent == "greeting":
        return _answer_greeting(t, now)
    if intent == "math":
        return _answer_math(t)
    if intent == "battery":
        return _answer_battery(battery_fn)
    if intent == "currency":
        return _answer_currency(t, now, fetchers, cache_path)
    if intent == "weather":
        return _answer_weather(t, fetchers)
    return None
