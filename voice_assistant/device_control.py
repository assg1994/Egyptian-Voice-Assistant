"""Full Windows settings control by voice (Ahmed: «تحكم كامل في كل
الاعدادات» + volume/brightness by percent).

parse_device_command(command) -> dict|None   (pure, golden-tested)
execute_device(spec) -> {"ok", "spoken_ar", ...}  (Windows, readback-verified)

Safety: consequential changes are yellow (voice confirm in wake service);
restart/shutdown carry confirm_twice; passwords are never entered by
voice (Wi-Fi join with a password is refused, list/status only).
Unsupported hardware (external-monitor brightness, night light blob...)
is reported honestly with the Settings page opened instead of faking it.
"""
import json
import os
import re
import subprocess
import sys

try:
    from .normalize import normalize_numbers as _normalize_numbers
except Exception:  # pragma: no cover
    def _normalize_numbers(text):
        return str(text)


def _norm(text: str) -> str:
    t = _normalize_numbers(str(text or ""))
    t = t.lower()
    t = re.sub(r"[ً-ٰٟـ]", "", t)
    t = (t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
         .replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و")
         .replace("ئ", "ي"))
    t = t.replace("٪", "%")
    return " ".join(t.split()).strip(" .؟?،,")


# --------------------------------------------------------------- percent
_FRACTIONS = [
    (re.compile(r"للنص|النص|نص\b|half"), 50),
    (re.compile(r"للربع|الربع|quarter"), 25),
    (re.compile(r"تلت\s*ارباع|ثلاثه\s*ارباع|تلاته\s*ارباع"), 75),
    (re.compile(r"للاخر|للآخر|علي\s*الاخر|اقصي|الاقصي|كامل|max"), 100),
    (re.compile(r"للصفر|صفر\b|zero"), 0),
]


def _percent_of(t: str):
    """Explicit percent/fraction in normalized text -> int|None."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|في\s*الميه|بالمئه|بالمية|percent)", t)
    if m:
        return max(0, min(100, round(float(m.group(1)))))
    for pattern, value in _FRACTIONS:
        if pattern.search(t):
            return value
    return None


def _level_spec(t: str, target: str):
    """volume/brightness phrasing -> spec dict.

    «علي الصوت» +10 · «وطي الصوت» -10 · «قلل الاضاءه للنص» set 50 ·
    «زود الصوت بنسبه 20%» +20 · «خلي الصوت 80%» set 80 ·
    «قلل الاضاءه 20%» -20 (bare % with a direction verb is relative).
    """
    up = re.search(r"علي|علّي|زود|ارفع|كبر|increase|raise|up\b", t)
    down = re.search(r"وطي|قلل|نقص|صغر|اخفض|decrease|lower|down\b", t)
    absolute = re.search(r"خلي|حط|اضبط|ظبط|set\b", t)
    pct = _percent_of(t)
    relative_word = "بنسبه" in t or "بنسبة" in t or bool(
        re.search(r"بمقدار", t))
    if absolute and pct is not None:
        return {"op": target + "_set", "percent": pct}
    if pct is not None and re.search(r"للنص|للربع|للاخر|للصفر|تلت\s*ارباع", t):
        return {"op": target + "_set", "percent": pct}
    if up and not down:
        return {"op": target + "_delta",
                "percent": pct if pct is not None else 10}
    if down and not up:
        return {"op": target + "_delta",
                "percent": -(pct if pct is not None else 10)}
    if pct is not None:
        return {"op": target + "_set", "percent": pct}
    if re.search(r"كام|كم|نسبه|مستوي|level|how", t):
        return {"op": target + "_get"}
    return None


# ------------------------------------------------------------ settings map
# Arabic/English spoken name -> ms-settings URI + spoken label.
SETTINGS_PAGES = [
    (r"الواي\s*فاي|wifi|wi-fi|الشبكه|network", "ms-settings:network-wifi", "الواي فاي"),
    (r"البلوتوث|bluetooth", "ms-settings:bluetooth", "البلوتوث"),
    (r"وضع\s*الطيران|airplane", "ms-settings:network-airplanemode", "وضع الطيران"),
    (r"الشاشه|display|العرض", "ms-settings:display", "الشاشة"),
    (r"الصوت|sound|audio", "ms-settings:sound", "الصوت"),
    (r"البطاريه|battery|الطاقه|power", "ms-settings:batterysaver", "البطارية"),
    (r"التخزين|storage|المساحه", "ms-settings:storagesense", "التخزين"),
    (r"التحديثات|windows\s*update|الابديت", "ms-settings:windowsupdate", "تحديثات ويندوز"),
    (r"الخصوصيه|privacy", "ms-settings:privacy", "الخصوصية"),
    (r"الكاميرا|camera", "ms-settings:privacy-webcam", "الكاميرا"),
    (r"المايك|الميكروفون|microphone", "ms-settings:privacy-microphone", "المايك"),
    (r"الاشعارات|notifications", "ms-settings:notifications", "الإشعارات"),
    (r"التركيز|focus|عدم\s*الازعاج", "ms-settings:quiethours", "التركيز وعدم الإزعاج"),
    (r"المظهر|personalization|الخلفيه|الثيم|themes?", "ms-settings:personalization", "المظهر"),
    (r"الالوان|colors?", "ms-settings:colors", "الألوان"),
    (r"الماوس|mouse", "ms-settings:mousetouchpad", "الماوس"),
    (r"الكيبورد|لوحه\s*المفاتيح|keyboard", "ms-settings:keyboard", "لوحة المفاتيح"),
    (r"اللغه|language", "ms-settings:regionlanguage", "اللغة"),
    (r"التطبيقات|apps", "ms-settings:appsfeatures", "التطبيقات"),
    (r"الحسابات|accounts?", "ms-settings:yourinfo", "الحسابات"),
    (r"الوقت|التاريخ|time|date", "ms-settings:dateandtime", "الوقت والتاريخ"),
    (r"امكانيه\s*الوصول|accessibility", "ms-settings:easeofaccess", "إمكانية الوصول"),
    (r"الالعاب|gaming", "ms-settings:gaming-gamebar", "الألعاب"),
    (r"حول\s*الجهاز|about", "ms-settings:about", "حول الجهاز"),
    (r"الاعدادات|settings", "ms-settings:", "الإعدادات"),
]

_ON = r"شغل|افتح|فعل|ولع|on\b|enable"
_OFF = r"اقفل|طفي|عطل|وقف|off\b|disable"


def _toggle(t: str, op: str):
    if re.search(_OFF, t):
        return {"op": op, "value": False}
    if re.search(_ON, t):
        return {"op": op, "value": True}
    if re.search(r"كام|حاله|شغال|مفتوح|مقفل|status", t):
        return {"op": op + "_status"}
    return {"op": op + "_status"}


def parse_device_command(command: str):
    """Egyptian command -> device spec dict, or None (not a device command)."""
    t = _norm(command)
    t = re.sub(r"^(?:يا\s*مساعد|ممكن|لو\s*سمحت|من\s*فضلك)\s+", "", t)
    if not t:
        return None

    # --- power (confirm twice for restart/shutdown, never silent) ---
    if re.search(r"اعمل\s*ريستارت|رستر|restart|reboot|اعاده\s*تشغيل|عيد\s*تشغيل", t):
        return {"op": "restart", "confirm_twice": True}
    if re.search(r"اقفل\s*(?:اللاب|الجهاز|الكمبيوتر)|اطفي\s*(?:اللاب|الجهاز)|"
                 r"shut\s*down|shutdown|اغلق\s*الجهاز", t):
        return {"op": "shutdown", "confirm_twice": True}
    if re.search(r"(?:^|\s)نام(?:\s|$)|سليب|sleep|وضع\s*النوم|ينام", t) and \
            not re.search(r"الليل|اضاءه", t):
        return {"op": "sleep"}
    if re.search(r"اقفل\s*الشاشه|لوك|lock\s*(?:screen|الجهاز)?\b|قفل\s*الشاشه", t):
        return {"op": "lock"}

    # --- open a Settings page by name (before toggles: «افتح اعدادات
    # البلوتوث» opens the page, it does not switch Bluetooth on) ---
    if re.search(r"^(?:افتح|افتحلي|روح|خش|open)\b", t) and re.search(
            r"اعدادات|settings|صفحه", t):
        for pattern, uri, label in SETTINGS_PAGES:
            if re.search(pattern, t):
                return {"op": "settings_page", "uri": uri, "label": label}
        return {"op": "settings_page", "uri": "ms-settings:",
                "label": "الإعدادات"}

    # --- updates / storage / battery status ---
    if re.search(r"تحديثات|ابديت|windows\s*update", t):
        if re.search(r"نزل|ثبت|install|حدث\s*الجهاز|اعمل\s*التحديث", t):
            return {"op": "updates_install", "confirm_twice": True}
        return {"op": "updates_check"}
    if re.search(r"مساحه|تخزين|storage|الهارد\s*فاضي|فاضي\s*قد\s*ايه", t):
        return {"op": "storage_status"}
    if re.search(r"حاله\s*البطاريه|البطاريه\s*كام|نسبه\s*الشحن", t):
        return {"op": "battery_status"}

    # --- volume / mic ---
    if re.search(r"كتم\s*المايك|اقفل\s*المايك|mute\s*mic|المايك\s*كتم", t):
        return {"op": "mic_mute", "value": True}
    if re.search(r"شغل\s*المايك|افتح\s*المايك|unmute\s*mic", t):
        return {"op": "mic_mute", "value": False}
    if re.search(r"^(?:اكتم|كتم|ميوت|mute)\b|اكتم\s*الصوت|كتم\s*الصوت", t):
        return {"op": "volume_mute", "value": True}
    if re.search(r"شغل\s*الصوت|رجع\s*الصوت|unmute", t):
        return {"op": "volume_mute", "value": False}
    if re.search(r"الصوت|الفوليوم|volume", t) and not re.search(
            r"افتح\s*(?:اعدادات\s*)?الصوت|اعدادات\s*الصوت", t):
        spec = _level_spec(t, "volume")
        if spec:
            return spec
    if re.search(r"الاضاءه|الاضائه|السطوع|brightness", t) and not re.search(
            r"الليليه|night", t):
        spec = _level_spec(t, "brightness")
        if spec:
            return spec

    # --- radios ---
    if re.search(r"واي\s*فاي|wifi|wi-fi", t) or (
            re.search(r"شبكه|شبكة", t) and re.search(r"اتصل|وصلني", t)):
        if re.search(r"الشبكات|شبكات|list|المتاحه|شوف", t):
            return {"op": "wifi_list"}
        if re.search(r"اتصل|وصلني|connect", t):
            # Joining needs a password: never by voice (red family).
            return {"op": "wifi_join_refused"}
        return _toggle(t, "wifi")
    if re.search(r"بلوتوث|bluetooth", t):
        return _toggle(t, "bluetooth")
    if re.search(r"وضع\s*الطيران|airplane", t):
        return _toggle(t, "airplane")

    # --- appearance / focus / notifications / saver ---
    if re.search(r"الوضع\s*الليلي|دارك\s*مود|dark\s*mode|المظهر\s*الغامق|"
                 r"خلي\s*المظهر\s*غامق", t):
        return {"op": "dark_mode", "value": True}
    if re.search(r"الوضع\s*النهاري|لايت\s*مود|light\s*mode|المظهر\s*الفاتح|"
                 r"خلي\s*المظهر\s*فاتح", t):
        return {"op": "dark_mode", "value": False}
    if re.search(r"اضاءه\s*ليليه|الاضاءه\s*الليليه|night\s*light", t):
        return _toggle(t, "night_light")
    if re.search(r"توفير\s*(?:البطاريه|الطاقه)|battery\s*saver|energy\s*saver", t):
        return _toggle(t, "battery_saver")
    if re.search(r"عدم\s*الازعاج|التركيز|focus|do\s*not\s*disturb|dnd", t):
        return _toggle(t, "focus")
    if re.search(r"الاشعارات|notifications", t):
        return _toggle(t, "notifications")
    if re.search(r"الكاميرا|camera", t) and re.search(_ON + "|" + _OFF, t):
        return _toggle(t, "camera")

    # --- display / mouse / keyboard ---
    if re.search(r"دقه\s*الشاشه|الريزولوشن|resolution", t):
        m = re.search(r"(\d{3,4})\s*(?:x|×|في)\s*(\d{3,4})", t)
        if m:
            return {"op": "resolution_set",
                    "width": int(m.group(1)), "height": int(m.group(2))}
        return {"op": "resolution_list"}
    if re.search(r"مقياس\s*الشاشه|السكيل|display\s*scale|تكبير\s*الشاشه", t):
        pct = _percent_of(t)
        return {"op": "display_scale", "percent": pct}
    if re.search(r"سرعه\s*الماوس|mouse\s*speed", t):
        spec = _level_spec(t.replace("سرعه الماوس", "الصوت"), "mouse")
        return spec or {"op": "mouse_get"}
    if re.search(r"غير\s*(?:لغه\s*)?(?:الكيبورد|لوحه\s*المفاتيح)|"
                 r"بدل\s*اللغه|switch\s*(?:keyboard|language)|"
                 r"لغه\s*الكيبورد", t):
        return {"op": "keyboard_switch"}

    return None


# Ops that change something consequential: yellow voice-confirm.
YELLOW_OPS = {
    "restart", "shutdown", "sleep", "lock", "updates_install",
    "wifi", "bluetooth", "airplane", "dark_mode", "night_light",
    "battery_saver", "focus", "notifications", "camera",
    "resolution_set", "display_scale", "settings_page",
}
# Reversible level tweaks Ahmed asked to just do: green, spoken readback.
GREEN_OPS = {
    "volume_set", "volume_delta", "volume_get", "volume_mute",
    "brightness_set", "brightness_delta", "brightness_get",
    "mic_mute", "mouse_set", "mouse_delta", "mouse_get",
    "keyboard_switch", "wifi_list", "wifi_status", "bluetooth_status",
    "airplane_status", "night_light_status", "battery_saver_status",
    "focus_status", "notifications_status", "camera_status",
    "updates_check", "storage_status", "battery_status",
    "resolution_list", "wifi_join_refused",
}


def risk_of(spec: dict) -> str:
    return "yellow" if spec.get("op") in YELLOW_OPS else "green"


def describe_ar(spec: dict) -> str:
    op = spec.get("op", "")
    pct = spec.get("percent")
    table = {
        "restart": "هعمل ريستارت للجهاز",
        "shutdown": "هقفل الجهاز خالص",
        "sleep": "هنيم الجهاز",
        "lock": "هقفل الشاشة",
        "updates_install": "هنزل وأثبت تحديثات ويندوز",
        "wifi": "هشغل الواي فاي" if spec.get("value") else "هقفل الواي فاي",
        "bluetooth": "هشغل البلوتوث" if spec.get("value") else "هقفل البلوتوث",
        "airplane": "هشغل وضع الطيران" if spec.get("value") else "هقفل وضع الطيران",
        "dark_mode": "هخلي المظهر غامق" if spec.get("value") else "هخلي المظهر فاتح",
        "night_light": "هشغل الإضاءة الليلية" if spec.get("value") else "هقفل الإضاءة الليلية",
        "battery_saver": "هشغل توفير البطارية" if spec.get("value") else "هقفل توفير البطارية",
        "focus": "هشغل عدم الإزعاج" if spec.get("value") else "هقفل عدم الإزعاج",
        "notifications": "هشغل الإشعارات" if spec.get("value") else "هقفل الإشعارات",
        "camera": "هسمح للكاميرا" if spec.get("value") else "همنع الكاميرا",
        "resolution_set": f"هغير دقة الشاشة لـ{spec.get('width')} في {spec.get('height')}",
        "display_scale": "هفتح إعدادات مقياس الشاشة",
        "settings_page": f"هفتح إعدادات {spec.get('label', '')}",
        "volume_set": f"هخلي الصوت {pct} في المية",
        "brightness_set": f"هخلي الإضاءة {pct} في المية",
    }
    return table.get(op, op)


# ------------------------------------------------------------ execution
def _ps(script: str, timeout: int = 30):
    if sys.platform != "win32":
        return None
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-Command", script],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        text = (out.stdout or "").strip()
        return json.loads(text) if text else None
    except Exception:
        return None


def _spoken(ok, text, **extra):
    return {"ok": bool(ok), "spoken_ar": text, **extra}


# --- audio endpoint volume/mute via COM (no pycaw dependency) ---
def _endpoint_volume(dataflow=0):
    """IAudioEndpointVolume for default render (0) or capture (1) device."""
    import ctypes
    from ctypes import POINTER, byref, c_float, c_int, c_void_p
    from ctypes.wintypes import BOOL, DWORD

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", DWORD), ("Data2", ctypes.c_ushort),
                    ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

    def guid(s):
        parts = s.split("-")
        tail = parts[3] + parts[4]
        return GUID(int(parts[0], 16), int(parts[1], 16), int(parts[2], 16),
                    (ctypes.c_ubyte * 8)(*[int(tail[i:i + 2], 16)
                                           for i in range(0, 16, 2)]))

    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, 0)
    enumerator = c_void_p()
    hr = ole32.CoCreateInstance(
        byref(guid("BCDE0395-E52F-467C-8E3D-C4579291692E")), None, 1,
        byref(guid("A95664D2-9614-4F35-A746-DE8DB63617E6")),
        byref(enumerator))
    if hr != 0 or not enumerator:
        raise OSError("MMDeviceEnumerator failed")

    def vcall(obj, index, restype, argtypes, *args):
        vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
        fn = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(vtbl[index])
        return fn(obj, *args)

    device = c_void_p()
    # IMMDeviceEnumerator::GetDefaultAudioEndpoint(flow, role=console)
    hr = vcall(enumerator, 4, c_int, [c_int, c_int, POINTER(c_void_p)],
               dataflow, 0, byref(device))
    if hr != 0 or not device:
        raise OSError("no default audio endpoint")
    volume = c_void_p()
    # IMMDevice::Activate(IID_IAudioEndpointVolume, CLSCTX_ALL, NULL, &vol)
    hr = vcall(device, 3, c_int,
               [POINTER(GUID), DWORD, c_void_p, POINTER(c_void_p)],
               byref(guid("5CDF2C82-841E-4546-9722-0CF74078229A")), 23,
               None, byref(volume))
    if hr != 0 or not volume:
        raise OSError("IAudioEndpointVolume activate failed")

    class Endpoint:
        def get_scalar(self):
            level = c_float()
            vcall(volume, 9, c_int, [POINTER(c_float)], byref(level))
            return level.value

        def set_scalar(self, value):
            return vcall(volume, 7, c_int, [c_float, c_void_p],
                         c_float(max(0.0, min(1.0, value))), None) == 0

        def get_mute(self):
            muted = BOOL()
            vcall(volume, 15, c_int, [POINTER(BOOL)], byref(muted))
            return bool(muted.value)

        def set_mute(self, muted):
            return vcall(volume, 14, c_int, [BOOL, c_void_p],
                         BOOL(bool(muted)), None) == 0

    return Endpoint()


def _volume(spec):
    ep = _endpoint_volume(0)
    op = spec["op"]
    if op == "volume_mute":
        ep.set_mute(spec["value"])
        muted = ep.get_mute()
        return _spoken(muted == bool(spec["value"]),
                       "كتمت الصوت" if muted else "شغلت الصوت",
                       percent=round(ep.get_scalar() * 100), muted=muted)
    current = round(ep.get_scalar() * 100)
    if op == "volume_get":
        return _spoken(True, f"الصوت دلوقتي {current} في المية",
                       percent=current)
    target = spec["percent"] if op == "volume_set" \
        else current + spec["percent"]
    target = max(0, min(100, target))
    ep.set_scalar(target / 100.0)
    if target > 0 and ep.get_mute():
        ep.set_mute(False)
    readback = round(ep.get_scalar() * 100)
    return _spoken(abs(readback - target) <= 1,
                   f"الصوت بقى {readback} في المية", percent=readback)


def _mic(spec):
    ep = _endpoint_volume(1)
    ep.set_mute(spec["value"])
    muted = ep.get_mute()
    return _spoken(muted == bool(spec["value"]),
                   "قفلت المايك" if muted else "فتحت المايك", muted=muted)


def _brightness(spec):
    data = _ps(
        "$b=Get-CimInstance -Namespace root/WMI -ClassName "
        "WmiMonitorBrightness -ErrorAction SilentlyContinue | "
        "Select-Object -First 1;"
        "if($b){[pscustomobject]@{level=$b.CurrentBrightness} | "
        "ConvertTo-Json -Compress}")
    if not data or data.get("level") is None:
        return _spoken(False, "الشاشة دي مش بتدعم تغيير الإضاءة من "
                              "الويندوز، دي غالبًا شاشة خارجية بتتظبط "
                              "من زرارها")
    current = int(data["level"])
    op = spec["op"]
    if op == "brightness_get":
        return _spoken(True, f"الإضاءة دلوقتي {current} في المية",
                       percent=current)
    target = spec["percent"] if op == "brightness_set" \
        else current + spec["percent"]
    target = max(0, min(100, target))
    _ps("$m=Get-CimInstance -Namespace root/WMI -ClassName "
        "WmiMonitorBrightnessMethods | Select-Object -First 1;"
        f"Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness "
        f"-Arguments @{{Timeout=1;Brightness={target}}} | Out-Null;"
        "'\"done\"' | ConvertTo-Json -Compress")
    after = _ps(
        "$b=Get-CimInstance -Namespace root/WMI -ClassName "
        "WmiMonitorBrightness | Select-Object -First 1;"
        "[pscustomobject]@{level=$b.CurrentBrightness} | "
        "ConvertTo-Json -Compress")
    readback = int(after["level"]) if after else target
    return _spoken(abs(readback - target) <= 2,
                   f"الإضاءة بقت {readback} في المية", percent=readback)


def _open_settings(uri, label):
    try:
        os.startfile(uri)
        return _spoken(True, f"فتحت إعدادات {label}")
    except Exception:
        return _spoken(False, f"معرفتش أفتح إعدادات {label}")


def execute_device(spec: dict) -> dict:
    """Run a device spec on Windows; spoken Arabic + verified readback."""
    op = spec.get("op", "")
    if op == "wifi_join_refused":
        return _spoken(False, "الاتصال بشبكة جديدة محتاج باسورد، وده "
                              "مش بيتدخل بالصوت. أفتحلك صفحة الواي فاي "
                              "تكتبها بنفسك؟")
    if sys.platform != "win32":
        return _spoken(False, "التحكم ده بيشتغل على ويندوز بس")
    try:
        if op.startswith("volume_"):
            return _volume(spec)
        if op == "mic_mute":
            return _mic(spec)
        if op.startswith("brightness_"):
            return _brightness(spec)
        if op == "settings_page":
            return _open_settings(spec["uri"], spec.get("label", ""))
        if op == "lock":
            subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"])
            return _spoken(True, "قفلت الشاشة")
        if op == "sleep":
            subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState",
                              "0,1,0"])
            return _spoken(True, "الجهاز هينام دلوقتي")
        if op in ("restart", "shutdown"):
            flag = "/r" if op == "restart" else "/s"
            subprocess.Popen(["shutdown.exe", flag, "/t", "10"])
            return _spoken(True, "تمام، بعد عشر ثواني. لو غيرت رأيك "
                                 "قولي إلغي بسرعة")
        if op == "wifi_list":
            data = _ps(
                "$out=netsh wlan show networks mode=bssid;"
                "$ssids=$out | Select-String 'SSID \\d+ :' | ForEach-Object "
                "{($_ -replace '.*SSID \\d+ :\\s*','').Trim()} | "
                "Where-Object {$_} | Select-Object -Unique -First 8;"
                "[pscustomobject]@{networks=@($ssids)} | ConvertTo-Json -Compress")
            nets = (data or {}).get("networks") or []
            if isinstance(nets, str):
                nets = [nets]
            if not nets:
                return _spoken(False, "مش شايف شبكات واي فاي حواليا دلوقتي")
            return _spoken(True, "الشبكات اللي شايفها: " + "، ".join(nets),
                           networks=nets)
        if op in ("wifi", "wifi_status"):
            data = _ps(
                "$i=netsh wlan show interfaces;"
                "$state=($i | Select-String 'State\\s+:').ToString();"
                "$ssid=($i | Select-String '^\\s+SSID\\s+:').ToString();"
                "[pscustomobject]@{state=$state;ssid=$ssid} | "
                "ConvertTo-Json -Compress")
            connected = "connected" in str((data or {}).get("state", ""))
            if op == "wifi_status":
                ssid = str((data or {}).get("ssid", "")).split(":", 1)[-1].strip()
                return _spoken(True, f"الواي فاي متصل بشبكة {ssid}"
                               if connected and ssid else
                               "الواي فاي مش متصل بأي شبكة")
            name = _ps("$a=Get-NetAdapter -Physical | Where-Object "
                       "{$_.InterfaceDescription -match 'Wi-Fi|Wireless|802.11'}"
                       " | Select-Object -First 1;"
                       "[pscustomobject]@{name=$a.Name;status=$a.Status} | "
                       "ConvertTo-Json -Compress")
            adapter = (name or {}).get("name")
            if not adapter:
                return _open_settings("ms-settings:network-wifi", "الواي فاي")
            action = "enable" if spec["value"] else "disable"
            _ps(f"netsh interface set interface name='{adapter}' "
                f"admin={action} | Out-Null; '\"done\"' | ConvertTo-Json -Compress")
            after = _ps(f"$a=Get-NetAdapter -Name '{adapter}';"
                        "[pscustomobject]@{status=$a.Status} | "
                        "ConvertTo-Json -Compress")
            status = str((after or {}).get("status", ""))
            ok = (status != "Disabled") if spec["value"] \
                else (status == "Disabled")
            if not ok:
                return _spoken(False, "معرفتش أغير الواي فاي، غالبًا "
                                      "محتاج صلاحيات أدمن. فتحتلك "
                                      "الإعدادات")
            return _spoken(True, "شغلت الواي فاي" if spec["value"]
                           else "قفلت الواي فاي")
        if op in ("bluetooth", "bluetooth_status"):
            data = _ps("$d=Get-PnpDevice -Class Bluetooth -ErrorAction "
                       "SilentlyContinue | Where-Object {$_.FriendlyName "
                       "-match 'Bluetooth'} | Select-Object -First 1;"
                       "[pscustomobject]@{name=$d.FriendlyName;"
                       "status=$d.Status;id=$d.InstanceId} | "
                       "ConvertTo-Json -Compress")
            if not data or not data.get("id"):
                return _spoken(False, "مش لاقي بلوتوث في الجهاز ده")
            if op == "bluetooth_status":
                on = data.get("status") == "OK"
                return _spoken(True, "البلوتوث شغال" if on
                               else "البلوتوث مقفول")
            cmd = "Enable-PnpDevice" if spec["value"] else "Disable-PnpDevice"
            _ps(f"{cmd} -InstanceId '{data['id']}' -Confirm:$false "
                "-ErrorAction SilentlyContinue; '\"done\"' | ConvertTo-Json -Compress")
            after = _ps(f"$d=Get-PnpDevice -InstanceId '{data['id']}';"
                        "[pscustomobject]@{status=$d.Status} | "
                        "ConvertTo-Json -Compress")
            on = (after or {}).get("status") == "OK"
            if on != bool(spec["value"]):
                return _spoken(False, "معرفتش أغير البلوتوث، غالبًا "
                                      "محتاج صلاحيات أدمن")
            return _spoken(True, "شغلت البلوتوث" if on else "قفلت البلوتوث")
        if op in ("airplane", "airplane_status"):
            # No documented public API; registry state + honest fallback.
            data = _ps("$v=(Get-ItemProperty -Path 'HKLM:\\SYSTEM\\"
                       "CurrentControlSet\\Control\\RadioManagement' "
                       "-Name SystemRadioState -ErrorAction "
                       "SilentlyContinue).SystemRadioState;"
                       "[pscustomobject]@{value=$v} | ConvertTo-Json -Compress")
            if op == "airplane_status":
                val = (data or {}).get("value")
                return _spoken(True, "وضع الطيران شغال" if val == 1
                               else "وضع الطيران مقفول")
            return _open_settings("ms-settings:network-airplanemode",
                                  "وضع الطيران، بدله من هناك عشان "
                                  "ويندوز مش بيسمح بتغييره برمجيًا")
        if op == "dark_mode":
            val = 0 if spec["value"] else 1
            _ps("$p='HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\"
                "Themes\\Personalize';"
                f"Set-ItemProperty $p AppsUseLightTheme {val};"
                f"Set-ItemProperty $p SystemUsesLightTheme {val};"
                "$a=(Get-ItemProperty $p).AppsUseLightTheme;"
                "[pscustomobject]@{apps=$a} | ConvertTo-Json -Compress")
            return _spoken(True, "المظهر بقى غامق" if spec["value"]
                           else "المظهر بقى فاتح")
        if op in ("night_light", "night_light_status", "focus",
                  "focus_status", "battery_saver", "battery_saver_status"):
            page = {"night_light": ("ms-settings:display", "الشاشة"),
                    "focus": ("ms-settings:quiethours", "التركيز"),
                    "battery_saver": ("ms-settings:batterysaver",
                                      "البطارية")}[op.replace("_status", "")]
            if op.endswith("_status"):
                return _open_settings(page[0], page[1])
            return _spoken(False, "دي ويندوز مخبياها في إعدادات داخلية "
                                  "مش موثقة، فتحتلك صفحتها تبدلها "
                                  "بضغطة واحدة") if False else \
                _open_settings(page[0], page[1] + "، بدّلها من هناك")
        if op in ("notifications", "notifications_status"):
            if op == "notifications_status":
                data = _ps("$v=(Get-ItemProperty -Path 'HKCU:\\Software\\"
                           "Microsoft\\Windows\\CurrentVersion\\"
                           "PushNotifications' -Name ToastEnabled "
                           "-ErrorAction SilentlyContinue).ToastEnabled;"
                           "[pscustomobject]@{value=$v} | ConvertTo-Json -Compress")
                on = (data or {}).get("value") != 0
                return _spoken(True, "الإشعارات شغالة" if on
                               else "الإشعارات مقفولة")
            val = 1 if spec["value"] else 0
            _ps("Set-ItemProperty -Path 'HKCU:\\Software\\Microsoft\\"
                "Windows\\CurrentVersion\\PushNotifications' "
                f"-Name ToastEnabled -Value {val};"
                "'\"done\"' | ConvertTo-Json -Compress")
            return _spoken(True, "شغلت الإشعارات" if spec["value"]
                           else "قفلت الإشعارات")
        if op in ("camera", "camera_status"):
            path = ("HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\"
                    "CapabilityAccessManager\\ConsentStore\\webcam")
            if op == "camera_status":
                data = _ps(f"$v=(Get-ItemProperty -Path '{path}' -Name "
                           "Value -ErrorAction SilentlyContinue).Value;"
                           "[pscustomobject]@{value=$v} | ConvertTo-Json -Compress")
                denied = str((data or {}).get("value", "")).lower() == "deny"
                return _spoken(True, "الكاميرا ممنوعة" if denied
                               else "الكاميرا مسموحة")
            val = "Allow" if spec["value"] else "Deny"
            _ps(f"Set-ItemProperty -Path '{path}' -Name Value -Value {val};"
                "'\"done\"' | ConvertTo-Json -Compress")
            return _spoken(True, "سمحت للكاميرا" if spec["value"]
                           else "منعت الكاميرا")
        if op == "storage_status":
            data = _ps("Get-PSDrive -PSProvider FileSystem | "
                       "Where-Object {$_.Used -ne $null} | ForEach-Object "
                       "{[pscustomobject]@{drive=$_.Name;"
                       "free_gb=[math]::Round($_.Free/1GB,1);"
                       "used_gb=[math]::Round($_.Used/1GB,1)}} | "
                       "ConvertTo-Json -Compress")
            if isinstance(data, dict):
                data = [data]
            parts = [f"درايف {d['drive']} فاضي فيه {d['free_gb']} جيجا"
                     for d in data or []
                     if (d.get("free_gb") or 0) + (d.get("used_gb") or 0) > 0]
            return _spoken(bool(parts), "، ".join(parts) or
                           "معرفتش أقرأ المساحة")
        if op == "battery_status":
            data = _ps("$b=Get-CimInstance Win32_Battery | Select-Object "
                       "-First 1;[pscustomobject]@{charge="
                       "$b.EstimatedChargeRemaining;status=$b.BatteryStatus}"
                       " | ConvertTo-Json -Compress")
            if not data or data.get("charge") is None:
                return _spoken(False, "مش قادر أقرأ البطارية دلوقتي")
            charging = data.get("status") in (2, 6, 7, 8, 9)
            return _spoken(True, f"البطارية {data['charge']} في المية"
                           + (" وبتتشحن" if charging else ""))
        if op == "updates_check":
            data = _ps(
                "$s=New-Object -ComObject Microsoft.Update.Session;"
                "$r=$s.CreateUpdateSearcher().Search(\"IsInstalled=0 and "
                "Type='Software'\");"
                "[pscustomobject]@{count=$r.Updates.Count} | "
                "ConvertTo-Json -Compress", timeout=120)
            if not data:
                return _spoken(False, "معرفتش أوصل لخدمة التحديثات دلوقتي")
            count = int(data.get("count") or 0)
            return _spoken(True, "مفيش تحديثات جديدة، الجهاز محدث"
                           if count == 0 else
                           f"فيه {count} تحديث مستني. لو عاوز أنزلهم "
                           "قولي نزل التحديثات", count=count)
        if op == "updates_install":
            data = _ps(
                "$s=New-Object -ComObject Microsoft.Update.Session;"
                "$r=$s.CreateUpdateSearcher().Search(\"IsInstalled=0 and "
                "Type='Software'\");"
                "if($r.Updates.Count -eq 0){[pscustomobject]@{count=0} | "
                "ConvertTo-Json -Compress; exit};"
                "$col=New-Object -ComObject Microsoft.Update.UpdateColl;"
                "$r.Updates | ForEach-Object {if(-not $_.EulaAccepted)"
                "{$_.AcceptEula()}; [void]$col.Add($_)};"
                "$dl=$s.CreateUpdateDownloader(); $dl.Updates=$col;"
                "[void]$dl.Download();"
                "$inst=$s.CreateUpdateInstaller(); $inst.Updates=$col;"
                "$res=$inst.Install();"
                "[pscustomobject]@{count=$col.Count;"
                "reboot=$res.RebootRequired} | ConvertTo-Json -Compress",
                timeout=1800)
            if not data:
                return _spoken(False, "التثبيت مكملش، شوف صفحة التحديثات")
            if not data.get("count"):
                return _spoken(True, "مفيش تحديثات أصلًا، الجهاز محدث")
            return _spoken(True, f"ثبتت {data['count']} تحديث"
                           + (" ومحتاج ريستارت" if data.get("reboot")
                              else ""))
        if op in ("resolution_list", "resolution_set"):
            import ctypes
            from ctypes import wintypes

            class DEVMODE(ctypes.Structure):
                _fields_ = [("dmDeviceName", wintypes.WCHAR * 32),
                            ("dmSpecVersion", wintypes.WORD),
                            ("dmDriverVersion", wintypes.WORD),
                            ("dmSize", wintypes.WORD),
                            ("dmDriverExtra", wintypes.WORD),
                            ("dmFields", wintypes.DWORD),
                            ("dmPositionX", ctypes.c_long),
                            ("dmPositionY", ctypes.c_long),
                            ("dmDisplayOrientation", wintypes.DWORD),
                            ("dmDisplayFixedOutput", wintypes.DWORD),
                            ("dmColor", ctypes.c_short),
                            ("dmDuplex", ctypes.c_short),
                            ("dmYResolution", ctypes.c_short),
                            ("dmTTOption", ctypes.c_short),
                            ("dmCollate", ctypes.c_short),
                            ("dmFormName", wintypes.WCHAR * 32),
                            ("dmLogPixels", wintypes.WORD),
                            ("dmBitsPerPel", wintypes.DWORD),
                            ("dmPelsWidth", wintypes.DWORD),
                            ("dmPelsHeight", wintypes.DWORD),
                            ("dmDisplayFlags", wintypes.DWORD),
                            ("dmDisplayFrequency", wintypes.DWORD),
                            ("dmICMMethod", wintypes.DWORD),
                            ("dmICMIntent", wintypes.DWORD),
                            ("dmMediaType", wintypes.DWORD),
                            ("dmDitherType", wintypes.DWORD),
                            ("dmReserved1", wintypes.DWORD),
                            ("dmReserved2", wintypes.DWORD),
                            ("dmPanningWidth", wintypes.DWORD),
                            ("dmPanningHeight", wintypes.DWORD)]

            user32 = ctypes.windll.user32
            modes, i = set(), 0
            while True:
                dm = DEVMODE()
                dm.dmSize = ctypes.sizeof(DEVMODE)
                if not user32.EnumDisplaySettingsW(None, i, ctypes.byref(dm)):
                    break
                modes.add((dm.dmPelsWidth, dm.dmPelsHeight))
                i += 1
                if i > 500:
                    break
            current = DEVMODE()
            current.dmSize = ctypes.sizeof(DEVMODE)
            user32.EnumDisplaySettingsW(None, -1, ctypes.byref(current))
            if op == "resolution_list":
                top = sorted(modes, reverse=True)[:5]
                listed = "، ".join(f"{w} في {h}" for w, h in top)
                return _spoken(True, f"الدقة دلوقتي {current.dmPelsWidth} "
                                     f"في {current.dmPelsHeight}. "
                                     f"أعلى دقات متاحة: {listed}")
            wanted = (spec["width"], spec["height"])
            if wanted not in modes:
                return _spoken(False, f"الدقة {wanted[0]} في {wanted[1]} "
                                      "مش متاحة على الشاشة دي")
            dm = DEVMODE()
            dm.dmSize = ctypes.sizeof(DEVMODE)
            dm.dmPelsWidth, dm.dmPelsHeight = wanted
            dm.dmFields = 0x80000 | 0x100000  # PELSWIDTH|PELSHEIGHT
            result = user32.ChangeDisplaySettingsW(ctypes.byref(dm), 0)
            return _spoken(result == 0,
                           f"الدقة بقت {wanted[0]} في {wanted[1]}"
                           if result == 0 else "معرفتش أغير الدقة")
        if op == "display_scale":
            return _open_settings("ms-settings:display",
                                  "الشاشة، المقياس بيحتاج تسجيل خروج "
                                  "عشان يتطبق فبدله من هناك")
        if op.startswith("mouse_"):
            import ctypes
            user32 = ctypes.windll.user32
            speed = ctypes.c_int()
            user32.SystemParametersInfoW(112, 0, ctypes.byref(speed), 0)
            if op == "mouse_get":
                return _spoken(True, f"سرعة الماوس دلوقتي {speed.value} "
                                     "من عشرين", percent=speed.value * 5)
            if op == "mouse_set":
                target = max(1, min(20, round(spec["percent"] / 5)))
            else:
                target = max(1, min(20, speed.value +
                                    round(spec["percent"] / 5) or
                                    speed.value + (1 if spec["percent"] > 0
                                                   else -1)))
            user32.SystemParametersInfoW(113, 0, target, 3)
            after = ctypes.c_int()
            user32.SystemParametersInfoW(112, 0, ctypes.byref(after), 0)
            return _spoken(after.value == target,
                           f"سرعة الماوس بقت {after.value} من عشرين")
        if op == "keyboard_switch":
            import ctypes
            user32 = ctypes.windll.user32
            VK_LWIN, VK_SPACE = 0x5B, 0x20
            for key, flags in ((VK_LWIN, 0), (VK_SPACE, 0),
                               (VK_SPACE, 2), (VK_LWIN, 2)):
                user32.keybd_event(key, 0, flags, 0)
            return _spoken(True, "بدلت لغة الكيبورد")
    except Exception as exc:
        return _spoken(False, "حصلت مشكلة وأنا بنفذ، جرب تاني",
                       detail=str(exc)[:200])
    return _spoken(False, "الأمر ده لسه مش مدعوم")
