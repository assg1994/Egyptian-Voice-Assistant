# 🎙️ المساعد الصوتي — Egyptian Arabic Voice Computer Assistant

**A free, open-source voice assistant that speaks Egyptian Arabic, runs on your own computer, and asks before it acts.**
**مساعد صوتي مجاني ومفتوح المصدر بيتكلم عامية مصرية، بيشتغل على جهازك، وبيسألك قبل ما ينفذ.**

Built for people for whom typing and reading screens are hard — including people with low vision — and for anyone who wants voice control without sending their voice to the cloud.
اتعمل للناس اللي الكتابة وقراءة الشاشة صعبة عليهم — منهم ضعاف البصر — ولأي حد عاوز تحكم بالصوت من غير ما صوته يروح للكلاود.

## Honest status / الحالة بصراحة (18 December 2026)

Working prototype, tested on a real Windows laptop (RTX 4060). No public users yet — user testing is the next step.
نموذج شغال ومتجرب على لاب ويندوز حقيقي. لسه مفيش مستخدمين عموميين — اختبار المستخدمين هو الخطوة الجاية.

- ✅ Wake phrase «يا مساعد» with an ambient edge-glow so you can see it heard you
- ✅ Egyptian Arabic speech recognition on GPU (faster-whisper), with a hotword dictionary for app/site names
- ✅ Low-confidence gate: if it is not sure what you said, it asks «سمعتك بتقول كذا، صح؟» instead of acting
- ✅ Spoken Arabic replies, session memory («كرر»، «قولها تاني»، «عملت ايه؟»، «تراجع»)
- ✅ App launching, settings control, screen reading (UIA/OCR) and dictation
- ✅ A plan stops at the first failure instead of carrying on wrong
- ⚠️ Voice naturalness is still being tuned; autostart is off by the owner's choice

### Measured on the test laptop, 18 Dec 2026
| Step | Time |
|---|---|
| End-of-speech detection (short commands) | ~390 ms |
| Speech-to-text on GPU | ~0.36 s |
| First spoken audio | ~1.18 s |
| Test suite on device | 18/18 passing |

Numbers are from that machine and date, not a promise for every device.
الأرقام دي من الجهاز والتاريخ ده، مش وعد لكل جهاز.

## Safety / الأمان

- 🟢 Read-only actions run. 🟡 Click/type/open need your «تمام». 🔴 Send/delete/pay/passwords are always manual — passwords are never handled by voice.
- Kill switch, full action log with automatic redaction of passwords, emails and phone numbers before logging.
- Local-first: recognition and planning can run fully offline on your machine.

## Quick start / التشغيل

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
.venv/bin/python -m voice_assistant.cli --text "افتح جوجل"
.venv/bin/python -m voice_assistant.cli --wav command.wav
.venv/bin/python -m voice_assistant.cli --recipe demo
```

Modes: `--mode guide` explains only · `--mode dry-run` (default) shows the plan · `--mode live` acts, confirm gate always on.

## Roadmap / اللي جاي

1. User testing with 5–10 people, including low-vision users, with informed consent
2. One-click Windows installer and an Arabic/English guide
3. A small open Egyptian Arabic voice-command dataset, collected with consent under an open licence
4. Published measurements: response time, command understanding, task completion

## License

MIT — see LICENSE. Built by Ahmed El-Baroodi («بتاع الـ AI»).
