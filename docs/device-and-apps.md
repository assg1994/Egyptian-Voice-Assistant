# Device settings + apps by voice / التحكم في الجهاز والتطبيقات

Ahmed (2026-12-17): «يسجل اسماء التطبيقات اللي فالجهاز ولو قولتله افتح
كذا يفتحه او يقولي تقصد كذا اختيارات ولو قولتله علي الصوت او قلل
الاضائة للنص او بنسبه او كذا %» + «تحكم كامل في كل الاعدادات» +
«وقف تطبيق كذا».

## Apps (`voice_assistant/apps.py`)
- Index: Get-StartApps (UWP+desktop), taskbar pinned + Start Menu +
  Desktop shortcuts (targets resolved), running processes, portable
  exes (`D:\muse-tools`, AppData\Programs), registry uninstall
  entries with a real exe. Cached 24h in `logs/apps-index.json`
  (1,857 entries on the LOQ after the 2026-12-17 streamtube fix: it
  existed only as a taskbar pin to `D:\muse-tools\tools\
  stream-tube-desktop\streamtube.exe` and was missed before).
  Alias ستريم تيوب/استريم تيوب = streamtube.
- Arabic aliases (كروم، واتساب، اكسل، في اس كود...) + fuzzy matching.
- «افتح كروم» -> yellow voice confirm -> launch. Ambiguous («افتح
  ادوبي» with several Adobe apps) -> spoken choices «تقصد أفتح واحد
  كذا، اتنين كذا؟» and it listens for the number or the name.
- «اقفل/وقف كروم» -> yellow confirm -> graceful WM_CLOSE (unsaved-work
  dialogs stay the user's) -> if still running, force-kill only after a
  second explicit «تمام». System-critical processes and the assistant
  itself are refused. Not running is reported honestly.

## Volume / brightness (`voice_assistant/device_control.py`)
- «علي الصوت» +10، «وطي الصوت» -10، «علي الصوت للنص» = 50%،
  «خلي الصوت 80%»، «زود الصوت بنسبة 20%»، «قلل الإضاءة 20%» (relative),
  «اكتم/شغل الصوت»، «الصوت كام؟». Digits, Arabic-Indic digits and
  number words all parse. Green (reversible) with spoken readback.
- Volume/mic-mute via Core Audio COM (IAudioEndpointVolume), no pycaw.
- Brightness via WMI `WmiMonitorBrightnessMethods`; external monitors
  without WMI support get an honest spoken refusal.

## Full settings
Yellow voice-confirm for consequential changes; restart/shutdown/
update-install confirm **twice**, never silent. Wi-Fi join passwords
are never entered by voice (list/status only, page opened instead).

Working with readback: Wi-Fi on/off + network list + status, Bluetooth
on/off/status, dark/light mode, notifications, camera privacy,
mic mute, mouse speed, keyboard language switch, lock, sleep,
resolution list/set, storage/battery spoken status, Windows Update
check (COM) + install, open any Settings page by Arabic/English name.

Honest limits (Settings page opened, not faked): airplane-mode toggle,
night light, focus/do-not-disturb and battery-saver toggles live in
undocumented Windows blobs; display scale needs sign-out to apply.
Wi-Fi/Bluetooth toggles may need admin rights — failure is reported,
never claimed as success.

## Tests
`tests/test_device_apps.py` — golden Egyptian variants for every family
above, plus LOQ live checks (index build, Chrome/Excel match, volume
100->97->100, brightness read/restore, Wi-Fi list/status, storage,
battery, mouse, Bluetooth/airplane status, close-not-running honesty).
Destructive toggles (Wi-Fi off, lock, sleep, restart) were NOT executed
in testing; only their parsing/confirmation paths are verified.
