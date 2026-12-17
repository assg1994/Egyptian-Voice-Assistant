"""Egyptian Arabic normalization for the planner + hotword/correction store.

تطبيع الأرقام والعملات والتواريخ بالعامية المصرية قبل ما توصل للمخطط.

Pure stdlib (no numpy), so it can be imported anywhere cheaply.

Examples:
    normalize_numbers("عايز خمسميت جنيه")        -> "عايز 500 جنيه"
    normalize_for_planner("خمسميت جنيه بكره")    -> "500 EGP بكره (2026-12-18)"
    normalize_for_planner("الساعة سبعة ونص")     -> "الساعة 7:30"

Known limitation (documented, deliberate): «واحد» is also the pronoun
"someone / one (of them)", so a standalone «واحد» is NOT converted when it
is followed by «من» or preceded by «كل»/«أي» ("كل واحد", "واحد من صحابي").
Inside a compound ("واحد وعشرين" = 21) it always converts. Other number
words are unambiguous enough in command speech and always convert; e.g.
"خمسة صحابي" -> "5 صحابي" is intended.
"""
import json
import os
import re
import tempfile
from datetime import date, timedelta
from pathlib import Path

# --------------------------------------------------------------------------
# Digits: Arabic-Indic (٠١٢٣) and Extended Arabic-Indic (۰۱۲۳) -> ASCII.
# --------------------------------------------------------------------------
_DIGIT_MAP = {}
for _i in range(10):
    _DIGIT_MAP[chr(0x0660 + _i)] = str(_i)   # ٠-٩
    _DIGIT_MAP[chr(0x06F0 + _i)] = str(_i)   # ۰-۹
_DIGIT_MAP["٫"] = "."                        # Arabic decimal separator
_DIGIT_MAP["٬"] = ""                         # Arabic thousands separator


def normalize_digits(text):
    """٠١٢٣٤٥٦٧٨٩ -> 0123456789 (also ۰۱۲۳, ٫ decimal, ٬ thousands)."""
    return "".join(_DIGIT_MAP.get(ch, ch) for ch in str(text))


# --------------------------------------------------------------------------
# Number words (Egyptian + common fusha spellings, ة/ه and hamza variants).
# category: unit / teen / ten / hundred / scale  (used to stop a phrase when
# the same category repeats, e.g. a list "خمسة ستة" stays "5 6", not 11).
# --------------------------------------------------------------------------
def _words(category, mapping):
    return {w: (v, category) for w, v in mapping.items()}


_NUMBER_WORDS = {}
_NUMBER_WORDS.update(_words("unit", {
    "صفر": 0,
    "واحد": 1, "واحدة": 1, "واحده": 1, "احد": 1, "أحد": 1,
    "اتنين": 2, "إتنين": 2, "اثنين": 2, "اتنان": 2, "تنين": 2, "اتنتين": 2,
    "تلاتة": 3, "تلاته": 3, "ثلاثة": 3, "ثلاثه": 3, "تلات": 3, "ثلاث": 3,
    "اربعة": 4, "أربعة": 4, "اربعه": 4, "أربعه": 4, "اربع": 4, "أربع": 4,
    "خمسة": 5, "خمسه": 5, "خمس": 5,
    "ستة": 6, "سته": 6, "ست": 6,
    "سبعة": 7, "سبعه": 7, "سبع": 7,
    "تمانية": 8, "تمانيه": 8, "ثمانية": 8, "ثمانيه": 8, "تمان": 8, "ثمان": 8,
    "تسعة": 9, "تسعه": 9, "تسع": 9,
    "عشرة": 10, "عشره": 10, "عشر": 10,
}))
_NUMBER_WORDS.update(_words("teen", {
    "حداشر": 11, "احداشر": 11, "إحداشر": 11, "احدعشر": 11,
    "اتناشر": 12, "اثناشر": 12, "اتنعشر": 12,
    "تلتاشر": 13, "تلاتاشر": 13, "ثلاثتاشر": 13,
    "اربعتاشر": 14, "أربعتاشر": 14,
    "خمستاشر": 15,
    "ستاشر": 16,
    "سبعتاشر": 17,
    "تمنتاشر": 18, "ثمنتاشر": 18,
    "تسعتاشر": 19,
}))
_NUMBER_WORDS.update(_words("ten", {
    "عشرين": 20, "عشرون": 20,
    "تلاتين": 30, "ثلاثين": 30, "تلتين": 30,
    "اربعين": 40, "أربعين": 40,
    "خمسين": 50,
    "ستين": 60,
    "سبعين": 70,
    "تمانين": 80, "ثمانين": 80,
    "تسعين": 90,
}))
_NUMBER_WORDS.update(_words("hundred", {
    "ميه": 100, "مية": 100, "مائة": 100, "مائه": 100, "مئة": 100, "ميت": 100,
    "ميتين": 200, "مئتين": 200, "مائتين": 200,
    "تلتميه": 300, "تلاتميه": 300, "تلتمية": 300, "ثلاثمائة": 300, "ثلاثميه": 300,
    "ربعميه": 400, "اربعمية": 400, "اربعمية": 400, "أربعمائة": 400, "اربعمائة": 400,
    "خمسميت": 500, "خمسميه": 500, "خمسمية": 500, "خمسمائة": 500, "خمسمائه": 500,
    "ستميه": 600, "ستمية": 600, "ستمائة": 600,
    "سبعميه": 700, "سبعمية": 700, "سبعمائة": 700,
    "تمنميه": 800, "ثمنميه": 800, "ثمانمائة": 800, "تمنمية": 800,
    "تسعميه": 900, "تسعمية": 900, "تسعمائة": 900,
}))
_NUMBER_WORDS.update(_words("scale", {
    "الف": 1000, "ألف": 1000, "إلف": 1000,
    "الفين": 2000, "ألفين": 2000,   # dual: value already includes the 2
    "مليون": 1000000, "مليونين": 2000000,
    "مليار": 1000000000,
}))
# Plural scales only count after a multiplier ("تلات آلاف" = 3000);
# alone ("آلاف الناس") they are not a number.
_PLURAL_SCALES = {"الاف": 1000, "آلاف": 1000, "الآف": 1000,
                  "ملايين": 1000000, "مليارات": 1000000000}

_FRACTIONS = {"ونص": 0.5, "نص": 0.5, "وربع": 0.25, "ربع": 0.25,
              "وتلت": 1 / 3, "تلت": 1 / 3}

# «واحد» pronoun guards (see module docstring).
_WAHED_KEEP_PREV = {"كل", "اي", "أي", "إي"}
_WAHED_KEEP_NEXT = {"من"}

_TOKEN_RE = re.compile(r"[^\s،,؛;:.!?؟()\[\]{}\"'«»/\\|]+")
_STRIP_CHARS = "ًٌٍَُِّْٰـ"  # harakat + tatweel


def _clean(word):
    return "".join(ch for ch in word if ch not in _STRIP_CHARS)


def _lookup(word):
    """(value, category) for a token, allowing an attached leading و."""
    w = _clean(word)
    if w in _NUMBER_WORDS:
        return _NUMBER_WORDS[w], False
    if len(w) > 1 and w[0] == "و" and w[1:] in _NUMBER_WORDS:
        return _NUMBER_WORDS[w[1:]], True
    return None, False


def _parse_number_at(tokens, i):
    """Parse a number phrase starting at tokens[i].

    Returns (value, next_index) or (None, i) if tokens[i] is not a number.
    Handles compounds: خمسه وعشرين=25, ميتين وخمسين=250, ألف وخمسميه=1500,
    عشرين ألف=20000, تلات آلاف=3000, ميه وخمسه وعشرين=125.
    """
    total = 0          # completed scale groups
    current = 0        # group being built (< next scale)
    seen_categories = set()
    last_scale = None
    consumed = 0
    j = i
    while j < len(tokens):
        word = _clean(tokens[j])
        # Standalone connector «و» between number words.
        if word == "و" and consumed and j + 1 < len(tokens):
            nxt, _ = _lookup(tokens[j + 1])
            if nxt is not None or _clean(tokens[j + 1]) in _PLURAL_SCALES:
                j += 1
                continue
            break
        entry, had_waw = _lookup(tokens[j])
        if entry is None and word in _PLURAL_SCALES and current > 0:
            entry = (_PLURAL_SCALES[word], "scale")
        if entry is None:
            break
        value, category = entry
        if category == "scale":
            if last_scale is not None and value >= last_scale and current == 0:
                break  # e.g. "ألف ألف" is not one number
            if value in (2000, 2000000) and current > 0:
                break  # dual forms (الفين) take no multiplier
            current = (current or 1) * value if value not in (2000, 2000000) \
                else value
            total += current
            current = 0
            last_scale = value
            seen_categories = set()
        else:
            if category in seen_categories:
                break  # list, not compound: "خمسة ستة" -> 5, 6
            # A unit/teen/ten after a hundred etc. is fine; a bigger
            # category after a smaller one without و is a new number
            # ("خمسة ميه" is not 105 in speech; "خمسه وميه" is).
            order = {"unit": 1, "teen": 2, "ten": 3, "hundred": 4}
            if seen_categories and not had_waw and consumed and \
                    order[category] > max(order[c] for c in seen_categories):
                break
            seen_categories.add(category)
            current += value
        consumed += 1
        j += 1
    if not consumed:
        return None, i
    return total + current, j


def _format_number(value):
    if isinstance(value, float):
        if value == int(value):
            return str(int(value))
        return ("%f" % value).rstrip("0").rstrip(".")
    return str(value)


def normalize_numbers(text):
    """Replace Egyptian number words with digits; Arabic-Indic digits too.

    "خمسميت جنيه" -> "500 جنيه", "خمسه وعشرين" -> "25", "٥٠٠" -> "500",
    "خمسين في المية" -> "50%", "خمسة ونص" -> "5.5".
    Currency words, dates and clock times are left for normalize_for_planner.
    """
    text = normalize_digits(str(text))
    matches = list(_TOKEN_RE.finditer(text))
    tokens = [m.group(0) for m in matches]
    out = []
    pos = 0          # char offset already copied
    i = 0
    while i < len(tokens):
        value, nxt = _parse_number_at(tokens, i)
        if value is None:
            i += 1
            continue
        # «واحد» pronoun guard: only for a standalone واحد/واحدة.
        if nxt == i + 1 and _clean(tokens[i]) in ("واحد", "واحدة", "واحده"):
            prev = _clean(tokens[i - 1]) if i > 0 else ""
            following = _clean(tokens[nxt]) if nxt < len(tokens) else ""
            if prev in _WAHED_KEEP_PREV or following in _WAHED_KEEP_NEXT:
                i += 1
                continue
        end = nxt
        suffix = ""
        # Fraction tail: خمسة ونص = 5.5 (but not after a scale: ألف ونص
        # means 1500 in speech, handled below).
        if end < len(tokens) and _clean(tokens[end]) in ("ونص", "وربع", "وتلت"):
            frac = _FRACTIONS[_clean(tokens[end])]
            value = value + frac * 1000 if value >= 1000 and value % 1000 == 0 \
                else value + frac
            end += 1
        # Percent tail: خمسين في المية = 50%
        if end + 1 < len(tokens) and _clean(tokens[end]) == "في" and \
                _clean(tokens[end + 1]) in ("الميه", "المية", "المائة", "الميت"):
            suffix = "%"
            end += 2
        out.append(text[pos:matches[i].start()])
        out.append(_format_number(value) + suffix)
        pos = matches[end - 1].end()
        i = end
    out.append(text[pos:])
    return "".join(out)


# --------------------------------------------------------------------------
# Currency / dates / clock times (planner layer).
# --------------------------------------------------------------------------
# (?<![letters]) guard: «سعر الدولار» / «الجنيه» must NOT become الUSD/الEGP —
# only the bare unit word (usually right after an amount) converts.
_NOT_AFTER_LETTER = r"(?<![A-Za-z\u0600-\u06FF])"
_CURRENCY = [
    (re.compile(_NOT_AFTER_LETTER + r"جنيه(?:ات|اً|ا)?\s+مصري"), "EGP"),
    (re.compile(_NOT_AFTER_LETTER + r"جنيه(?:ات|اً|ا)?"), "EGP"),
    (re.compile(_NOT_AFTER_LETTER + r"دولار(?:ات|اً|ا)?\s+أمريكي"), "USD"),
    (re.compile(_NOT_AFTER_LETTER + r"دولار(?:ات|اً|ا)?"), "USD"),
    (re.compile(_NOT_AFTER_LETTER + r"يورو(?:هات)?"), "EUR"),
    (re.compile(_NOT_AFTER_LETTER + r"ريال(?:ات)?\s+سعودي"), "SAR"),
    (re.compile(_NOT_AFTER_LETTER + r"ريال(?:ات)?"), "SAR"),
    (re.compile(_NOT_AFTER_LETTER + r"(?:درهم|دراهم)"), "AED"),
]


def normalize_currency(text):
    """جنيه -> EGP, دولار/$ -> USD, يورو -> EUR (codes the planner can use)."""
    text = str(text)
    # $500 / 500$ / €500 -> 500 USD / 500 EUR
    text = re.sub(r"\$\s*(\d+(?:\.\d+)?)", r"\1 USD", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*\$", r"\1 USD", text)
    text = re.sub(r"€\s*(\d+(?:\.\d+)?)", r"\1 EUR", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*€", r"\1 EUR", text)
    for pattern, code in _CURRENCY:
        text = pattern.sub(code, text)
    return text


_DATE_WORDS = [
    # (phrase, day offset) — longest first so بعد بكره wins over بكره.
    ("بعد بكره", 2), ("بعد بكرة", 2), ("بعد غد", 2),
    ("اول امبارح", -2), ("أول امبارح", -2), ("اول امس", -2),
    ("النهارده", 0), ("النهاردة", 0), ("اليوم", 0),
    ("بكره", 1), ("بكرة", 1), ("غدا", 1), ("غداً", 1),
    ("امبارح", -1), ("إمبارح", -1), ("أمس", -1), ("امس", -1),
]


def normalize_dates(text, today=None):
    """Keep the spoken word, append its ISO date: بكره -> بكره (2026-12-18).

    `today` may be a datetime.date or an ISO 'YYYY-MM-DD' string; defaults
    to the real today. The word stays so the planner/user still sees what
    was actually said.
    """
    if today is None:
        today = date.today()
    elif isinstance(today, str):
        today = date.fromisoformat(today)
    text = str(text)
    for phrase, offset in _DATE_WORDS:
        iso = (today + timedelta(days=offset)).isoformat()
        text = re.sub(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)(?!\s*\()",
                      "%s (%s)" % (phrase, iso), text)
    return text


# Note: normalize_numbers turns «سبعة ونص» into 7.5 before this runs, so a
# decimal hour (7.5 / 7.25) is accepted here and rendered as 7:30 / 7:15.
_TIME_RE = re.compile(
    r"(الساعة|الساعه)\s+(\d{1,2})(?:([:.])(\d{1,2}))?"
    r"(?:\s+(ونص|وربع|إلا ربع|الا ربع|إلا تلت|الا تلت))?"
    r"(?:\s+(صباحاً|صباحا|الصبح|مساءً|مساء|بالليل|الضهر|الظهر|العصر|المغرب))?")


def normalize_times(text):
    """الساعة 7 -> الساعة 7:00, الساعة 7 ونص بالليل -> الساعة 19:30.

    Runs after normalize_numbers, so it sees digits. «إلا ربع» subtracts:
    الساعة 7 إلا ربع -> الساعة 6:45.
    """
    def repl(m):
        hour = int(m.group(2))
        if m.group(3) == "." and m.group(4):      # 7.5 / 7.25 from ونص/وربع
            minute = round(float("0." + m.group(4)) * 60)
        elif m.group(4):
            minute = int(m.group(4))
        else:
            minute = 0
        tail = m.group(5) or ""
        period = m.group(6) or ""
        if tail == "ونص":
            minute = 30
        elif tail == "وربع":
            minute = 15
        elif tail in ("إلا ربع", "الا ربع"):
            hour, minute = hour - 1, 45
        elif tail in ("إلا تلت", "الا تلت"):
            hour, minute = hour - 1, 40
        if period in ("مساءً", "مساء", "بالليل", "المغرب", "العصر") and hour < 12:
            hour += 12
        elif period in ("الضهر", "الظهر") and hour < 12:
            hour = 12 if hour == 12 else hour + 12 if hour <= 2 else hour
        if hour <= 0:
            hour += 12
        return "%s %d:%02d" % (m.group(1), hour, minute)
    return _TIME_RE.sub(repl, str(text))


def normalize_for_planner(text, today=None):
    """Full pipeline: digits -> numbers -> times -> currency -> dates.

    normalize_for_planner("الساعة سبعة ونص هات خمسميت جنيه بكره")
        -> "الساعة 7:30 هات 500 EGP بكره (2026-12-18)"
    """
    text = normalize_numbers(text)
    text = normalize_times(text)
    text = normalize_currency(text)
    text = normalize_dates(text, today=today)
    return text


# --------------------------------------------------------------------------
# Hotword dictionary + correction learning (consent-gated).
# --------------------------------------------------------------------------
DEFAULT_HOTWORDS = ["يا مساعد", "سعر الدولار", "يوتيوب", "جوجل",
                    "لينكدإن", "جيتهاب"]


class HotwordStore:
    """Terms biased into STT + learned wrong->correct fixes.

    Learning is OFF until the user consents: `learn()` is a no-op (returns
    False) while `consent` is False. Consent is persisted in the JSON file
    so it survives restarts; pass consent=True/False explicitly to override
    the stored value, or call set_consent().

    File shape: {"consent": bool, "terms": [...], "corrections": {wrong: right}}
    Saves are atomic (temp file in the same directory + os.replace).
    """

    def __init__(self, path=None, consent=None):
        self.path = Path(path) if path else None
        self.terms = list(DEFAULT_HOTWORDS)
        self.corrections = {}
        self.consent = False
        if self.path and self.path.exists():
            self.load()
        if consent is not None:
            self.consent = bool(consent)

    # -- persistence -------------------------------------------------------
    def load(self):
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.consent = bool(data.get("consent", False))
        # Respect a stored empty list (user removed everything); only a
        # missing key falls back to the seed terms.
        if "terms" in data:
            self.terms = [str(t) for t in data["terms"]]
        self.corrections = {str(k): str(v)
                            for k, v in (data.get("corrections") or {}).items()}
        return self

    def save(self):
        if not self.path:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"consent": self.consent, "terms": self.terms,
             "corrections": self.corrections},
            ensure_ascii=False, indent=2)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent),
                                   prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return True

    def _autosave(self):
        if self.path:
            self.save()

    # -- terms -------------------------------------------------------------
    def add_term(self, term):
        term = str(term).strip()
        if not term or term in self.terms:
            return False
        self.terms.append(term)
        self._autosave()
        return True

    def remove_term(self, term):
        if term not in self.terms:
            return False
        self.terms.remove(term)
        self._autosave()
        return True

    remove = remove_term

    # -- corrections (consent-gated learning) ------------------------------
    def set_consent(self, consent):
        self.consent = bool(consent)
        self._autosave()
        return self.consent

    def learn(self, wrong, correct):
        """Record wrong->correct. No-op (False) unless consent is True."""
        wrong, correct = str(wrong).strip(), str(correct).strip()
        if not self.consent or not wrong or not correct or wrong == correct:
            return False
        self.corrections[wrong] = correct
        self._autosave()
        return True

    def forget_correction(self, wrong):
        if wrong not in self.corrections:
            return False
        del self.corrections[wrong]
        self._autosave()
        return True

    def apply_corrections(self, text):
        """Replace learned mishearings; longest wrong-phrase first."""
        text = str(text)
        for wrong in sorted(self.corrections, key=len, reverse=True):
            pattern = re.compile(r"(?<!\w)" + re.escape(wrong) + r"(?!\w)",
                                 re.IGNORECASE)
            text = pattern.sub(self.corrections[wrong], text)
        return text

    def prompt_terms(self):
        """Comma-joined terms (+ correction targets) for STT initial_prompt."""
        seen, out = set(), []
        for term in list(self.terms) + list(self.corrections.values()):
            if term and term not in seen:
                seen.add(term)
                out.append(term)
        return "، ".join(out)
