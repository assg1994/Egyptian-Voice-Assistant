"""Direct answers + voice reply tests (plain python, no pytest needed).

Run: python tests/test_p0_answers.py
Covers: intents (dollar variants, search-verb exclusion, news exclusion,
muse_status delegation), safe math + injection rejection, Egyptian number
words, currency/weather with fake fetchers (online + offline), fixed
time/date, battery fallback, TTS null backend + echo guard + stop, and an
end-to-end «يا مساعد سعر الدولار النهارده» -> spoken answer with NO
browser/executor involved.
"""
import os
import sys
import tempfile
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from voice_assistant import answers, tts
from voice_assistant.answers import (answer_direct, detect_direct_intent,
                                     number_to_egyptian_words)

NOW = datetime(2026, 12, 17, 7, 30)          # Thursday 07:30


def fake_currency(base):
    assert base in ("USD", "EUR", "SAR", "GBP", "AED")
    return {"result": "success", "base_code": base,
            "time_last_update_utc": "Thu, 17 Dec 2026 00:02:31 +0000",
            "rates": {"EGP": 54.20, "USD": 1.0}}


def fake_weather(lat, lon):
    return {"current": {"time": "2026-12-17T07:30", "temperature_2m": 18.4,
                        "relative_humidity_2m": 55, "weather_code": 0,
                        "wind_speed_10m": 12.0}}


def offline_fetch(*_a):
    raise OSError("no network")


FETCHERS = {"currency": fake_currency, "weather": fake_weather}
OFFLINE = {"currency": offline_fetch, "weather": offline_fetch}


# ---------------------------------------------------------------- intents
def test_currency_intents():
    for cmd in ("سعر الدولار النهارده", "كم سعر الدولار النهارده؟",
                "كام سعر الدولار", "بكام الدولار النهارده",
                "الدولار بكام", "قولي سعر الدولار", "قول لي سعر اليورو",
                "سعر الريال السعودي", "سعر الجنيه الاسترليني",
                "١٠٠ دولار بكام جنيه", "ميت دولار بكام"):
        assert detect_direct_intent(cmd) == "currency", cmd


def test_search_open_and_news_are_not_direct():
    for cmd in ("دور على سعر الدولار النهارده", "ابحث عن سعر الدولار",
                "افتح جوجل", "افتح سعر الدولار", "شوفلي سعر الدهب",
                "هاتلي اخبار مصر", "ايه اخبار مصر النهارده",
                "اخبار السياسة", "دور على موسي وصل لفين"):
        assert detect_direct_intent(cmd) is None, cmd
        assert answer_direct(cmd, now=NOW, fetchers=FETCHERS) is None, cmd


def test_other_intents():
    assert detect_direct_intent("الساعة كام") == "time"
    assert detect_direct_intent("كام الساعة دلوقتي") == "time"
    assert detect_direct_intent("النهارده ايه") == "date"
    assert detect_direct_intent("تاريخ النهارده ايه") == "date"
    assert detect_direct_intent("ازيك") == "greeting"
    assert detect_direct_intent("صباح الخير") == "greeting"
    assert detect_direct_intent("السلام عليكم") == "greeting"
    assert detect_direct_intent("بطارية اللاب كام") == "battery"
    assert detect_direct_intent("نسبة الشحن كام") == "battery"
    assert detect_direct_intent("طقس القاهرة النهارده") == "weather"
    assert detect_direct_intent("الجو عامل ايه") == "weather"
    assert detect_direct_intent("حرارة اسكندرية كام") == "weather"
    assert detect_direct_intent("كام ٥ في ٦") == "math"
    assert detect_direct_intent("احسب ١٢ زائد ٣") == "math"
    assert detect_direct_intent("افتح يوتيوب") is None


def test_muse_status_intent_and_delegation():
    for cmd in ("موسي وصل لفين؟", "موسي عمل ايه", "وصلت لفين يا موسي",
                "اخبار الشغل ايه"):
        assert detect_direct_intent(cmd) == "muse_status", cmd
    seen = []

    def loader(command):
        seen.append(command)
        return "موسي شغال على المساعد الصوتي، آخر تحديث من عشر دقايق"

    ans = answer_direct("موسي وصل لفين؟", now=NOW, status_loader=loader)
    assert ans.intent == "muse_status" and "المساعد الصوتي" in ans.text_ar
    assert seen == ["موسي وصل لفين؟"]
    # No status available -> honest, never invented.
    ans = answer_direct("اخبار الشغل ايه", now=NOW,
                        status_loader=lambda _c: None)
    assert "لسه معنديش تقرير" in ans.text_ar and ans.stale


# ---------------------------------------------------------------- numbers
def test_number_words():
    cases = {
        0: "صفر", 1: "واحد", 2: "اتنين", 3: "تلاتة", 10: "عشرة",
        11: "حداشر", 12: "اتناشر", 19: "تسعتاشر", 20: "عشرين",
        21: "واحد وعشرين", 25: "خمسة وعشرين", 54: "أربعة وخمسين",
        99: "تسعة وتسعين", 100: "ميه", 101: "ميه وواحد",
        125: "ميه وخمسة وعشرين", 200: "متين", 250: "متين وخمسين",
        400: "ربعميه", 500: "خمسميت", 900: "تسعميه",
        1000: "ألف", 2000: "ألفين", 3000: "تلاتة آلاف",
        10000: "عشرة آلاف", 2026: "ألفين وستة وعشرين",
        100000: "ميه ألف", 1000000: "مليون", 2000000: "مليونين",
        5000000: "خمسة مليون", -5: "سالب خمسة",
        3.5: "تلاتة فاصلة خمسة", 54.25: "أربعة وخمسين فاصلة خمسة وعشرين",
    }
    for n, expected in cases.items():
        got = number_to_egyptian_words(n)
        assert got == expected, (n, got, expected)
    money = {
        54.20: "أربعة وخمسين جنيه وعشرين قرش",
        1: "جنيه واحد", 2: "اتنين جنيه", 0.5: "خمسين قرش",
        0.01: "قرش واحد", 100: "ميه جنيه", 5420: "خمسة آلاف وربعميه وعشرين جنيه",
    }
    for n, expected in money.items():
        got = number_to_egyptian_words(n, money=True)
        assert got == expected, (n, got, expected)


# ---------------------------------------------------------------- math
def test_math_answers_and_safety():
    ans = answer_direct("كام ٥ في ٦", now=NOW)
    assert ans.intent == "math" and ans.data["result"] == 30
    assert "تلاتين" in ans.text_ar
    assert answer_direct("احسب ١٢ زائد ٣", now=NOW).data["result"] == 15
    assert answer_direct("خمسة في ستة", now=NOW).data["result"] == 30
    assert answer_direct("١٠٠ على ٤", now=NOW).data["result"] == 25
    assert answer_direct("٢٠٪ من ٥٠٠", now=NOW).data["result"] == 100
    assert answer_direct("عشرين في المية من خمسميت", now=NOW).data["result"] == 100
    assert answer_direct("كام 7 + 8", now=NOW).data["result"] == 15
    div0 = answer_direct("احسب ٥ على ٠", now=NOW)
    assert "صفر" in div0.text_ar
    # Injection / code-like input must never be evaluated.
    for evil in ("احسب __import__('os').system('id')",
                 "احسب 1; import os", "كام eval(1+1)",
                 "احسب ().__class__", "احسب 9**9999"):
        assert answer_direct(evil, now=NOW) is None or \
            answer_direct(evil, now=NOW).intent != "math" or \
            "result" not in answer_direct(evil, now=NOW).data, evil


# ---------------------------------------------------------------- answers
def test_time_date_greeting_fixed_now():
    ans = answer_direct("الساعة كام", now=NOW)
    assert ans.text_ar == "الساعة سبعة ونص الصبح", ans.text_ar
    assert answer_direct("الساعة كام", now=datetime(2026, 12, 17, 19, 45)
                         ).text_ar == "الساعة تمانية إلا ربع المغرب"
    assert answer_direct("الساعة كام", now=datetime(2026, 12, 17, 12, 0)
                         ).text_ar == "الساعة اتناشر الضهر"
    ans = answer_direct("النهارده ايه", now=NOW)
    assert "الخميس" in ans.text_ar and "سبعتاشر ديسمبر" in ans.text_ar
    assert "ألفين وستة وعشرين" in ans.text_ar
    assert answer_direct("صباح الخير", now=NOW).text_ar.startswith("صباح النور")
    assert "الحمد لله" in answer_direct("ازيك", now=NOW).text_ar


def test_currency_online_honest_source():
    answers._mem_cache.clear()
    ans = answer_direct("سعر الدولار النهارده", now=NOW, fetchers=FETCHERS)
    assert ans.intent == "currency" and not ans.stale
    assert "أربعة وخمسين جنيه وعشرين قرش" in ans.text_ar, ans.text_ar
    assert "سعر السوق العالمي" in ans.text_ar
    assert "سعر البنك ممكن يختلف" in ans.text_ar
    assert "54.20" in ans.display_text and ans.source == "open.er-api.com"
    conv = answer_direct("١٠٠ دولار بكام جنيه", now=NOW, fetchers=FETCHERS)
    assert "خمسة آلاف وربعميه وعشرين جنيه" in conv.text_ar, conv.text_ar


def test_currency_offline_and_stale_cache():
    answers._mem_cache.clear()
    ans = answer_direct("سعر الدولار", now=NOW, fetchers=OFFLINE)
    assert ans.stale and "مش قادر أوصل للنت" in ans.text_ar
    assert "أفتحلك البحث" in ans.text_ar
    # Expired cache is used but flagged stale, never passed off as fresh.
    answers._mem_cache["USD"] = (time.time() - 7200, fake_currency("USD"))
    ans = answer_direct("سعر الدولار", now=NOW, fetchers=OFFLINE)
    assert ans.stale and "أربعة وخمسين" in ans.text_ar
    answers._mem_cache.clear()


def test_weather_fake_and_offline():
    ans = answer_direct("طقس القاهرة", now=NOW, fetchers=FETCHERS)
    assert ans.intent == "weather" and "القاهرة" in ans.text_ar
    assert "تمنتاشر درجة" in ans.text_ar and "صافي" in ans.text_ar
    assert ans.source == "Open-Meteo"
    ans = answer_direct("الجو عامل ايه في اسكندرية", now=NOW,
                        fetchers=OFFLINE)
    assert ans.stale and "مش قادر أوصل للنت" in ans.text_ar
    assert "اسكندرية" in ans.text_ar


def test_battery():
    ans = answer_direct("بطارية اللاب كام", now=NOW,
                        battery_fn=lambda: (82, True))
    assert "اتنين وتمانين في المية" in ans.text_ar and "بتتشحن" in ans.text_ar
    ans = answer_direct("بطارية اللاب كام", now=NOW, battery_fn=lambda: None)
    assert "مش قادر أعرف" in ans.text_ar and ans.stale


# ---------------------------------------------------------------- tts
def test_tts_null_backend_and_status():
    backend = tts.NullBackend()
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "out.wav")
        assert tts.synthesize_to_wav("الدولار بحوالي أربعة وخمسين جنيه",
                                     path, backend=backend) == path
        assert os.path.getsize(path) > 1000
    assert backend.last_text.startswith("الدولار")
    status = tts.tts_status()
    names = {b["name"]: b for b in status["backends"]}
    assert names["null"]["available"] and not names["null"]["online"]
    assert names["edge"]["online"] and not names["edge"]["available"]
    assert not names["namaa"]["available"]          # disabled by default
    if sys.platform != "win32":
        assert not names["sapi"]["available"]
    assert status["chosen"] in ("piper", "sapi", "null")


def test_tts_speaker_stop_and_echo_guard():
    backend = tts.NullBackend()
    speaker = tts.Speaker(backend=backend)
    assert speaker.speak("الدولار النهارده بحوالي أربعة وخمسين جنيه")
    deadline = time.time() + 2
    while not speaker.is_speaking and time.time() < deadline:
        time.sleep(0.02)
    assert speaker.is_speaking
    spoken, until = speaker.last_text, speaker.speaking_until
    # Our own voice coming back through the mic is ignored...
    assert tts.should_ignore_transcript(spoken, spoken, until)
    assert tts.should_ignore_transcript("الدولار النهارده بحوالي",
                                        spoken, until)
    # ...but «قف» is never ignored, and unrelated speech after we finish
    # is not ignored either.
    assert not tts.should_ignore_transcript("قف", spoken, until)
    assert not tts.should_ignore_transcript(
        "افتح يوتيوب", spoken, until - 100, now=until + 10)
    speaker.stop()
    assert not speaker.is_speaking and speaker.speaking_until == 0.0


def test_truncate_for_speech():
    long_text = " ".join(["كلمة"] * 40)
    assert len(tts.truncate_for_speech(long_text).split()) <= 25
    assert tts.truncate_for_speech("جملة قصيرة") == "جملة قصيرة"


# ---------------------------------------------------------------- e2e
def test_end_to_end_dollar_no_browser():
    # Transcript as heard; wake word stripped manually (wake.py's job).
    transcript = "يا مساعد سعر الدولار النهارده"
    command = transcript.replace("يا مساعد", "").strip()
    answers._mem_cache.clear()
    ans = answer_direct(command, now=NOW, fetchers=FETCHERS)
    assert ans is not None and ans.intent == "currency"
    backend = tts.NullBackend()
    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "reply.wav")
        assert tts.synthesize_to_wav(ans.text_ar, wav, backend=backend)
        assert os.path.isfile(wav)
    assert backend.last_text == ans.text_ar
    # No browser involved: neither module imports the executor/planner.
    for mod in (answers, tts):
        src = open(mod.__file__, encoding="utf-8").read()
        assert "executor" not in src and "playwright" not in src.lower()
        assert "google.com/search" not in src


if __name__ == "__main__":
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("PASS", name)
        except Exception as exc:                       # noqa: BLE001
            failed += 1
            print("FAIL", name, "->", repr(exc))
    print("%d/%d passed" % (len(tests) - failed, len(tests)))
    sys.exit(1 if failed else 0)
