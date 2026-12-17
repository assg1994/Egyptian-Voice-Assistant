"""Installed-app index, fuzzy Arabic/English matching, launch and close.

Ahmed (2026-12-17): «يسجل اسماء التطبيقات اللي فالجهاز ولو قولتله افتح
كذا يفتحه او يقولي تقصد كذا اختيارات» + «وقف تطبيق كذا».

Index sources (Windows): Get-StartApps (UWP + desktop), Start Menu and
Desktop shortcuts (.lnk), registry uninstall entries with a real exe.
Cached in logs/apps-index.json (refreshed when older than a day).
Arabic aliases (كروم=Chrome, واتساب=WhatsApp, اكسل=Excel...) plus fuzzy
matching; ambiguous matches become spoken choices, never a guess.
Close is graceful first (WM_CLOSE); force-kill only after an explicit
second confirmation in the wake service.  System-critical processes and
the assistant itself are never closed silently.
"""
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "logs" / "apps-index.json"
CACHE_MAX_AGE_S = 24 * 3600

# Arabic spoken name -> English name fragments to look for in the index.
ALIASES = {
    "كروم": ["chrome"], "ادوبي": ["adobe"],
    "مايكروسوفت": ["microsoft"], "جوجل": ["google"], "جوجل كروم": ["chrome"], "كرووم": ["chrome"],
    "واتساب": ["whatsapp"], "واتس": ["whatsapp"], "واتس اب": ["whatsapp"],
    "تليجرام": ["telegram"], "تيليجرام": ["telegram"],
    "اكسل": ["excel"], "اكسيل": ["excel"], "وورد": ["word"],
    "باور بوينت": ["powerpoint"], "بوربوينت": ["powerpoint"],
    "اوت لوك": ["outlook"], "اوتلوك": ["outlook"],
    "فيجوال ستوديو كود": ["visual studio code", "vs code"],
    "في اس كود": ["visual studio code"], "كود": ["visual studio code"],
    "فايرفوكس": ["firefox"], "ايدج": ["edge"], "اوبرا": ["opera"],
    "سبوتيفاي": ["spotify"], "ديسكورد": ["discord"], "زووم": ["zoom"],
    "تيمز": ["teams"], "سلاك": ["slack"], "نوتشن": ["notion"],
    "فوتوشوب": ["photoshop"], "اليستريتور": ["illustrator"],
    "بريميير": ["premiere"], "افتر افكتس": ["after effects"],
    "بلندر": ["blender"], "اوبسيديان": ["obsidian"],
    "نوت باد": ["notepad"], "المفكره": ["notepad"], "مفكره": ["notepad"],
    "الحاسبه": ["calculator"], "حاسبه": ["calculator"],
    "الاله الحاسبه": ["calculator"],
    "الاعدادات": ["settings"], "اعدادات": ["settings"],
    "مستكشف الملفات": ["file explorer", "explorer"],
    "الملفات": ["file explorer"], "فايل اكسبلورر": ["file explorer"],
    "مدير المهام": ["task manager"], "التاسك مانجر": ["task manager"],
    "الترمينال": ["terminal", "windows terminal"],
    "التيرمينال": ["terminal", "windows terminal"],
    "باور شيل": ["powershell"], "الباورشيل": ["powershell"],
    "ستيم": ["steam"], "ايبيك": ["epic"], "في ال سي": ["vlc"],
    "الميديا بلاير": ["media player"], "الصور": ["photos"],
    "الكاميرا": ["camera"], "المتجر": ["microsoft store", "store"],
    "ون نوت": ["onenote"], "اكسس": ["access"],
    "بايثون": ["python"], "اناكوندا": ["anaconda"],
    "باور بي اي": ["power bi"], "تابلو": ["tableau"],
    "جيتهاب ديسكتوب": ["github desktop"],
    "انيديسك": ["anydesk"], "تيم فيور": ["teamviewer"],
    "وينرار": ["winrar"], "سيفن زيب": ["7-zip"],
    "ايدي ام": ["internet download manager", "idm"],
    "داونلود مانجر": ["internet download manager"],
    "كاب كات": ["capcut"], "كانفا": ["canva"],
    "الرسام": ["paint"], "بينت": ["paint"],
    "الكنترول بانل": ["control panel"], "لوحه التحكم": ["control panel"],
    "الطقس": ["weather"], "الخرائط": ["maps"], "الخرايط": ["maps"],
    "البريد": ["mail", "outlook"], "الايميل": ["mail", "outlook"],
    "التقويم": ["calendar"], "الساعه": ["clock"],
    "مسجل الصوت": ["sound recorder", "voice recorder"],
    "المتصفح": ["chrome", "edge", "firefox"],
}

CRITICAL_PROCESSES = {
    "system", "registry", "smss", "csrss", "wininit", "winlogon",
    "services", "lsass", "svchost", "dwm", "explorer", "fontdrvhost",
    "sihost", "taskhostw", "ctfmon", "conhost", "dllhost", "spoolsv",
    "searchhost", "startmenuexperiencehost", "shellexperiencehost",
    "textinputhost", "runtimebroker", "audiodg", "wmiprvse",
}


def _norm(text: str) -> str:
    t = (text or "").lower()
    t = re.sub(r"[ً-ٰٟـ]", "", t)
    t = (t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
         .replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و")
         .replace("ئ", "ي"))
    t = re.sub(r"[^\w\s\-]", " ", t)
    return " ".join(t.split())


@dataclass
class AppEntry:
    name: str
    launch: str            # .lnk/.exe path or shell:AppsFolder\<AppID>
    source: str = ""       # startapps|shortcut|registry
    exe: str = ""          # process exe basename when known (for close)
    aliases: list = field(default_factory=list)


# ------------------------------------------------------------------ index
def _ps_json(script: str, timeout: int = 60):
    """Run a PowerShell snippet, parse its JSON stdout (None on failure)."""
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


def _index_windows() -> list:
    entries, seen = [], set()

    def add(name, launch, source, exe=""):
        name = (name or "").strip()
        launch = (launch or "").strip()
        if not name or not launch:
            return
        key = (_norm(name), launch.lower())
        if key in seen:
            return
        seen.add(key)
        entries.append(AppEntry(name, launch, source, exe))

    # Get-StartApps: UWP + most desktop apps, launchable via AppsFolder.
    data = _ps_json(
        "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress")
    if isinstance(data, dict):
        data = [data]
    for item in data or []:
        appid = item.get("AppID") or ""
        exe = ""
        if appid.lower().endswith(".exe"):
            exe = Path(appid).name
        add(item.get("Name"), "shell:AppsFolder\\" + appid, "startapps", exe)

    # Start Menu + Desktop shortcuts (real .lnk paths, best for close exe).
    roots = []
    for env in ("APPDATA", "PROGRAMDATA", "USERPROFILE", "PUBLIC"):
        base = os.environ.get(env)
        if base:
            roots.append(Path(base) / "Microsoft/Windows/Start Menu/Programs")
            roots.append(Path(base) / "Desktop")
    for root in roots:
        try:
            for lnk in root.rglob("*.lnk"):
                add(lnk.stem, str(lnk), "shortcut")
        except Exception:
            continue

    # Registry uninstall: name + a real exe from DisplayIcon/InstallLocation.
    data = _ps_json(
        "$paths=@('HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',"
        "'HKLM:\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',"
        "'HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*');"
        "Get-ItemProperty $paths -ErrorAction SilentlyContinue |"
        " Where-Object {$_.DisplayName} |"
        " Select-Object DisplayName,DisplayIcon,InstallLocation |"
        " ConvertTo-Json -Compress")
    if isinstance(data, dict):
        data = [data]
    for item in data or []:
        icon = (item.get("DisplayIcon") or "").split(",")[0].strip().strip('"')
        if icon.lower().endswith(".exe") and Path(icon).exists():
            add(item.get("DisplayName"), icon, "registry", Path(icon).name)
    return entries


def load_index(refresh: bool = False) -> list:
    """Cached app index; rebuilt on Windows when stale/missing."""
    cache = Path(os.environ.get("VA_APPS_INDEX") or CACHE)
    if not refresh:
        try:
            raw = json.loads(cache.read_text(encoding="utf-8"))
            if time.time() - raw.get("built_at", 0) < CACHE_MAX_AGE_S:
                return [AppEntry(**e) for e in raw.get("apps", [])]
        except Exception:
            pass
    if sys.platform != "win32":
        # Off Windows (tests): only a pre-seeded cache counts.
        try:
            raw = json.loads(cache.read_text(encoding="utf-8"))
            return [AppEntry(**e) for e in raw.get("apps", [])]
        except Exception:
            return []
    entries = _index_windows()
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(
            {"built_at": time.time(), "apps": [asdict(e) for e in entries]},
            ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return entries


# ---------------------------------------------------------------- matching
def _score(query_norm: str, entry: AppEntry) -> float:
    name = _norm(entry.name)
    if not name or not query_norm:
        return 0.0
    if name == query_norm:
        return 1.0
    best = SequenceMatcher(None, query_norm, name).ratio()
    if query_norm in name or name in query_norm:
        best = max(best, 0.92)
    q_tokens, n_tokens = set(query_norm.split()), set(name.split())
    if q_tokens and q_tokens <= n_tokens:
        best = max(best, 0.9)
    elif q_tokens & n_tokens:
        best = max(best, 0.75 * len(q_tokens & n_tokens) / len(q_tokens))
    return best


def match_app(query: str, entries: list | None = None):
    """(best_entry|None, candidates, confident_bool).

    Arabic alias hits are confident when a single app carries the alias
    fragment as a whole token.  Two close scores -> ambiguous choices.
    """
    entries = load_index() if entries is None else entries
    q = _norm(query)
    q = re.sub(r"^(?:تطبيق|برنامج|ال)\s+", "", q)
    if not q or not entries:
        return None, [], False
    alias_frags = ALIASES.get(q) or ALIASES.get("ال" + q) or []
    scored = []
    for entry in entries:
        score = _score(q, entry)
        name = _norm(entry.name)
        for frag in alias_frags:
            if frag == name:
                score = max(score, 1.0)
            elif frag in name.split() or name.startswith(frag + " "):
                score = max(score, 0.95)
            elif frag in name:
                score = max(score, 0.85)
        if score >= 0.55:
            scored.append((score, entry))
    if not scored:
        return None, [], False
    # De-duplicate same display name (StartApps + shortcut): keep best,
    # prefer a real .lnk/.exe launch over AppsFolder for close support.
    by_name = {}
    for score, entry in scored:
        key = _norm(entry.name)
        cur = by_name.get(key)
        rank = (score, 0 if entry.launch.startswith("shell:") else 1)
        if cur is None or rank > cur[0]:
            by_name[key] = (rank, entry)
    ranked = sorted(by_name.values(), key=lambda x: -x[0][0])
    top_score, top = ranked[0][0][0], ranked[0][1]
    candidates = [e for _r, e in ranked[:4]]
    if top_score >= 0.9 and (len(ranked) == 1
                             or ranked[1][0][0] < top_score - 0.08):
        return top, candidates, True
    if top_score >= 0.97:
        return top, candidates, True
    return top, candidates, False


# ------------------------------------------------------------------ launch
def launch_app(entry: AppEntry) -> dict:
    """Launch via shell; honest result, no fake verification."""
    if sys.platform != "win32":
        return {"ok": False, "detail": "not windows"}
    try:
        if entry.launch.startswith("shell:"):
            subprocess.Popen(["explorer.exe", entry.launch],
                             creationflags=getattr(
                                 subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.startfile(entry.launch)  # noqa: S606 - user-chosen app
        return {"ok": True, "detail": f"launched {entry.name}"}
    except Exception as exc:
        return {"ok": False, "detail": str(exc)[:200]}


# ------------------------------------------------------------------- close
def _process_names_for(entry: AppEntry) -> list:
    names = []
    if entry.exe:
        names.append(Path(entry.exe).stem.lower())
    if entry.launch.lower().endswith(".exe"):
        names.append(Path(entry.launch).stem.lower())
    # Name-derived guess: "Google Chrome" -> chrome, "WhatsApp" -> whatsapp.
    words = [w for w in _norm(entry.name).split() if w.isascii()]
    if words:
        names.append(words[-1])
        names.append("".join(words))
    return [n for n in dict.fromkeys(names) if n]


def running_pids(entry: AppEntry) -> list:
    """PIDs whose process name matches the app (Windows, via PowerShell)."""
    names = _process_names_for(entry)
    if sys.platform != "win32" or not names:
        return []
    quoted = ",".join("'%s'" % n.replace("'", "") for n in names)
    data = _ps_json(
        f"Get-Process -Name @({quoted}) -ErrorAction SilentlyContinue |"
        " Select-Object Id,ProcessName | ConvertTo-Json -Compress")
    if isinstance(data, dict):
        data = [data]
    return [int(d["Id"]) for d in data or []
            if str(d.get("ProcessName", "")).lower() not in CRITICAL_PROCESSES]


def is_protected(entry: AppEntry) -> bool:
    """System-critical or the assistant itself: never close silently."""
    names = set(_process_names_for(entry))
    if names & CRITICAL_PROCESSES:
        return True
    if entry.launch and str(ROOT).lower() in entry.launch.lower():
        return True
    return _norm(entry.name) in ("voice assistant", "egyptian voice assistant")


def close_app_graceful(entry: AppEntry, wait_s: float = 4.0) -> dict:
    """WM_CLOSE to the app's windows, then verify the process exited."""
    if sys.platform != "win32":
        return {"ok": False, "detail": "not windows", "running": False}
    pids = running_pids(entry)
    if not pids:
        return {"ok": False, "detail": "not running", "running": False}
    pid_list = ",".join(str(p) for p in pids)
    _ps_json(
        "$sig='[DllImport(\"user32.dll\")] public static extern bool "
        "PostMessage(IntPtr h,uint m,IntPtr w,IntPtr l);';"
        "$u=Add-Type -MemberDefinition $sig -Name U -Namespace W -PassThru;"
        f"Get-Process -Id @({pid_list}) -ErrorAction SilentlyContinue |"
        " ForEach-Object { if ($_.MainWindowHandle -ne 0) {"
        " [void]$u::PostMessage($_.MainWindowHandle,0x0010,[IntPtr]::Zero,"
        "[IntPtr]::Zero) } }; '\"closed\"' | ConvertTo-Json -Compress")
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if not running_pids(entry):
            return {"ok": True, "detail": "closed gracefully",
                    "running": False}
        time.sleep(0.5)
    return {"ok": False, "detail": "still running after WM_CLOSE",
            "running": True}


def close_app_force(entry: AppEntry) -> dict:
    """Force-kill. Caller must have an explicit second confirmation."""
    if sys.platform != "win32":
        return {"ok": False, "detail": "not windows", "running": False}
    pids = running_pids(entry)
    if not pids:
        return {"ok": False, "detail": "not running", "running": False}
    pid_list = ",".join(str(p) for p in pids)
    _ps_json(f"Stop-Process -Id @({pid_list}) -Force -ErrorAction "
             "SilentlyContinue; '\"killed\"' | ConvertTo-Json -Compress")
    time.sleep(0.7)
    still = bool(running_pids(entry))
    return {"ok": not still, "detail": "force closed" if not still
            else "still running", "running": still}
