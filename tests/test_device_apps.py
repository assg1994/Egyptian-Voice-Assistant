"""Golden Arabic variants: volume/brightness %, full settings control,
open/close app by name with spoken choices (Ahmed 2026-12-17)."""
import json
import os
import sys
import tempfile

sys.path.insert(0, ".")

# Seed a fake app index before importing the planner.
_cache = tempfile.NamedTemporaryFile(
    "w", suffix=".json", delete=False, encoding="utf-8")
json.dump({"version": 2, "built_at": 9999999999, "apps": [
    {"name": "Google Chrome", "launch": "C:/Chrome/chrome.exe",
     "source": "registry", "exe": "chrome.exe", "aliases": []},
    {"name": "WhatsApp", "launch": "shell:AppsFolder\\WhatsApp",
     "source": "startapps", "exe": "", "aliases": []},
    {"name": "Microsoft Excel", "launch": "C:/Office/EXCEL.EXE",
     "source": "registry", "exe": "EXCEL.EXE", "aliases": []},
    {"name": "Visual Studio Code", "launch": "C:/VSCode/Code.exe",
     "source": "shortcut", "exe": "Code.exe", "aliases": []},
    {"name": "Adobe Photoshop 2025", "launch": "C:/Adobe/Photoshop.exe",
     "source": "registry", "exe": "Photoshop.exe", "aliases": []},
    {"name": "Adobe Premiere Pro", "launch": "C:/Adobe/Premiere.exe",
     "source": "registry", "exe": "Premiere.exe", "aliases": []},
    {"name": "Notepad", "launch": "C:/Windows/notepad.exe",
     "source": "startapps", "exe": "notepad.exe", "aliases": []},
    {"name": "streamtube",
     "launch": "C:/Users/x/AppData/Roaming/Microsoft/Internet Explorer"
               "/Quick Launch/User Pinned/TaskBar/streamtube.lnk",
     "source": "taskbar", "exe": "streamtube.exe", "aliases": []},
]}, _cache, ensure_ascii=False)
_cache.close()
os.environ["VA_APPS_INDEX"] = _cache.name

from voice_assistant.apps import match_app, AppEntry
from voice_assistant.core import plan_rules
from voice_assistant.device_control import parse_device_command, risk_of


def _only(command):
    plan = plan_rules(command)
    assert len(plan.actions) == 1, (command, plan.actions)
    return plan.actions[0]


def _spec(command):
    a = _only(command)
    assert a.kind == "device", (command, a)
    return a, json.loads(a.value)


def test_volume_variants():
    cases = [
        ("علي الصوت", {"op": "volume_delta", "percent": 10}),
        ("وطي الصوت", {"op": "volume_delta", "percent": -10}),
        ("علي الصوت للنص", {"op": "volume_set", "percent": 50}),
        ("خلي الصوت 80%", {"op": "volume_set", "percent": 80}),
        ("خلي الصوت تمانين في المية", {"op": "volume_set", "percent": 80}),
        ("زود الصوت بنسبة 20%", {"op": "volume_delta", "percent": 20}),
        ("قلل الصوت ٢٠٪", {"op": "volume_delta", "percent": -20}),
        ("اكتم الصوت", {"op": "volume_mute", "value": True}),
        ("شغل الصوت", {"op": "volume_mute", "value": False}),
        ("الصوت كام دلوقتي", {"op": "volume_get"}),
    ]
    for command, expected in cases:
        a, spec = _spec(command)
        assert spec == expected, (command, spec)
        assert a.risk == "green", (command, a)  # reversible: just do it


def test_brightness_variants():
    cases = [
        ("قلل الاضاءة للنص", {"op": "brightness_set", "percent": 50}),
        ("علي الاضاءة", {"op": "brightness_delta", "percent": 10}),
        ("قلل الإضاءة 30%", {"op": "brightness_delta", "percent": -30}),
        ("خلي السطوع ٧٥٪", {"op": "brightness_set", "percent": 75}),
        ("الاضاءة كام", {"op": "brightness_get"}),
    ]
    for command, expected in cases:
        _a, spec = _spec(command)
        assert spec == expected, (command, spec)


def test_settings_toggles_are_yellow():
    cases = [
        ("اقفل الواي فاي", {"op": "wifi", "value": False}),
        ("شغل البلوتوث", {"op": "bluetooth", "value": True}),
        ("شغل وضع الطيران", {"op": "airplane", "value": True}),
        ("خلي المظهر غامق", {"op": "dark_mode", "value": True}),
        ("الوضع النهاري", {"op": "dark_mode", "value": False}),
        ("شغل الاضاءة الليلية", {"op": "night_light", "value": True}),
        ("شغل توفير البطارية", {"op": "battery_saver", "value": True}),
        ("شغل عدم الازعاج", {"op": "focus", "value": True}),
        ("اقفل الاشعارات", {"op": "notifications", "value": False}),
        ("اقفل الكاميرا", {"op": "camera", "value": False}),
        ("اقفل الشاشة", {"op": "lock"}),
    ]
    for command, expected in cases:
        a, spec = _spec(command)
        assert spec == expected, (command, spec)
        assert a.risk == "yellow", (command, a)


def test_power_confirm_twice():
    for command, op in [("اعمل ريستارت", "restart"),
                        ("اقفل اللاب", "shutdown"),
                        ("نزل التحديثات", "updates_install")]:
        a, spec = _spec(command)
        assert spec["op"] == op and spec["confirm_twice"], (command, spec)
        assert a.risk == "yellow"
    a, spec = _spec("نام يا لاب")
    assert spec == {"op": "sleep"} and a.risk == "yellow"


def test_status_and_lists_are_green():
    cases = [
        ("شوف شبكات الواي فاي", "wifi_list"),
        ("الواي فاي شغال", "wifi_status"),
        ("فيه تحديثات", "updates_check"),
        ("المساحة الفاضية قد ايه", "storage_status"),
        ("حالة البطارية", "battery_status"),
        ("دقة الشاشة كام", "resolution_list"),
        ("اكتم المايك", "mic_mute"),
        ("غير لغة الكيبورد", "keyboard_switch"),
    ]
    for command, op in cases:
        a, spec = _spec(command)
        assert spec["op"] == op, (command, spec)
        assert a.risk == "green", (command, a)


def test_wifi_join_password_refused():
    a, spec = _spec("اتصل بشبكة البيت")
    assert spec["op"] == "wifi_join_refused"


def test_settings_page_by_name():
    a, spec = _spec("افتح اعدادات البلوتوث")
    assert spec["op"] == "settings_page"
    assert spec["uri"] == "ms-settings:bluetooth", spec
    _a, spec = _spec("افتح اعدادات الشاشة")
    assert spec["uri"] == "ms-settings:display", spec


def test_resolution_and_mouse():
    _a, spec = _spec("خلي دقة الشاشة 1920 في 1080")
    assert spec == {"op": "resolution_set", "width": 1920, "height": 1080}
    _a, spec = _spec("علي سرعة الماوس")
    assert spec["op"] == "mouse_delta" and spec["percent"] == 10, spec


def test_open_app_arabic_aliases():
    cases = [("افتح كروم", "Google Chrome"), ("افتح واتساب", "WhatsApp"),
             ("شغل اكسل", "Microsoft Excel"),
             ("افتح في اس كود", "Visual Studio Code"),
             ("افتح المفكرة", "Notepad")]
    for command, name in cases:
        a = _only(command)
        assert a.kind == "open_app" and a.value == name, (command, a)
        assert a.risk == "yellow", (command, a)


def test_streamtube_taskbar_pin_found():
    # Regression 2026-12-17: only a taskbar pin to a portable exe.
    for command in ("افتح ستريم تيوب", "افتح استريم تيوب",
                    "شغل ستريمتيوب"):
        a = _only(command)
        assert a.kind == "open_app" and a.value == "streamtube", (command, a)
    a = _only("اقفل ستريم تيوب")
    assert a.kind == "close_app" and a.value == "streamtube", a


def test_open_site_still_site():
    assert _only("افتح جوجل").kind == "open_url"
    assert _only("افتح يوتيوب").kind == "open_url"
    a = _only("افتح جوجل دور على سعر الدولار")
    assert a.kind == "search" and a.value == "سعر الدولار", a


def test_ambiguous_app_asks_choices():
    a = _only("افتح ادوبي")
    assert a.kind == "choose_app", a
    names = [e["name"] for e in json.loads(a.value)]
    assert len(names) >= 2, names
    assert a.risk == "green"  # asking executes nothing


def test_close_app():
    a = _only("اقفل كروم")
    assert a.kind == "close_app" and a.value == "Google Chrome", a
    assert a.risk == "yellow"
    a = _only("وقف تطبيق واتساب")
    assert a.kind == "close_app" and a.value == "WhatsApp", a
    a = _only("اقفل ادوبي")
    assert a.kind == "choose_close", a


def test_unknown_app_honest_answer():
    a = _only("افتح برنامج مش موجود خالص")
    assert a.kind == "answer" and "مش لاقي" in a.value, a


def test_match_app_units():
    entries = [AppEntry("Google Chrome", "x", "registry", "chrome.exe"),
               AppEntry("Chromium", "y", "registry", "chromium.exe")]
    best, _c, confident = match_app("كروم", entries)
    assert best.name == "Google Chrome" and confident
    assert parse_device_command("دور على سعر الدولار") is None
    assert parse_device_command("كم سعر الدولار") is None
    assert risk_of({"op": "restart"}) == "yellow"
    assert risk_of({"op": "volume_set"}) == "green"


if __name__ == "__main__":
    for name, fn in sorted(dict(globals()).items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("ALL DEVICE/APPS TESTS PASSED")
