<div align="center">

# 🎙️ Egyptian Voice Assistant

### المساعد الصوتي بالعامية المصرية

**Control your computer by voice — in Egyptian Arabic, locally, with confirmation before every action.**

**اتحكم في الكمبيوتر بصوتك، بالعامية المصرية، محليًا، وبتأكيد قبل كل خطوة.**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Status](https://img.shields.io/badge/Status-Working%20MVP-brightgreen.svg)](docs/test-report-2026-12-15.md)
[![Arabic](https://img.shields.io/badge/Language-Egyptian%20Arabic-orange.svg)](#-بالعربي)

[English](#-english) · [بالعربي](#-بالعربي) · [Test report](docs/test-report-2026-12-15.md) · [Contributing](CONTRIBUTING.md)

</div>

---

## 🇬🇧 English

A free, open-source voice computer-use assistant built for **Egyptian Arabic** speakers. Say what you want in your own dialect; it plans the steps, shows you the plan, and only acts after your confirmation. Speech recognition runs locally — your voice stays on your machine.

### ✨ Features

- 🗣️ **Egyptian Arabic first** — speech-to-text tuned for dialect, not formal Arabic (faster-whisper `large-v3-turbo`)
- 🔒 **Local & private** — offline planner by default; optional local Ollama model; no account, no card
- ✅ **Confirm before acting** — read-only actions run, clicks/typing need your «تمام», send/delete/pay/password are always manual
- 🛑 **Kill switch** — drop a `STOP` file and everything halts; every action is logged
- 🌐 **Real browser actions** — Playwright-driven web control, tested end to end
- 📖 **Learn-once recipes** — teach a task once, replay it fast
- 🔌 **MCP server** — planning-only mode for agent integrations (never executes by itself)
- ✨ **Wake phrase + edge glow** — configurable «يا مساعد» transcript trigger with a click-through ambient glow around the screen edges (listening/thinking/done states)

### 🚀 Quick start

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium

# Text command (dry-run by default — shows the plan, executes nothing)
.venv/bin/python -m voice_assistant.cli --text "افتح جوجل"

# Voice command from a WAV file
.venv/bin/python -m voice_assistant.cli --wav command.wav

# Replay a learned recipe
.venv/bin/python -m voice_assistant.cli --recipe demo
```

### 🎛️ Modes

| Mode | What it does |
|---|---|
| `--mode guide` | Explains only, never executes |
| `--mode dry-run` *(default)* | Shows the full plan, executes nothing |
| `--mode live` | Executes, with the confirmation gate always on |

### 🛡️ Safety model

| Level | Actions | Rule |
|---|---|---|
| 🟢 Green | Read-only | Runs automatically |
| 🟡 Yellow | Click, type, open | Needs your explicit «تمام» |
| 🔴 Red | Send, delete, pay, passwords | Always manual — never automated |

Every action is written to `logs/actions.jsonl`. Passwords are never handled.

### 🏗️ Architecture

```
Voice (faster-whisper, Egyptian prompt)
  → Planner (offline rules · optional local Ollama / free Gemini key)
    → Confirmation gate
      → Playwright (web) · pyautogui + UIA (Windows desktop, in progress)
        → Action log + recipe learning
```

### 📌 Honest status

- ✅ Working MVP, tested 2026-12-15 — see the [test report](docs/test-report-2026-12-15.md)
- ⚠️ A supervised assistant, not a speed demon: browser actions run in ~0.1–0.2s once planned; voice/planning is the bottleneck (CPU transcription ~40s/clip on a modest CPU, far faster on a GPU laptop)
- ✅ Always-listening wake service: say «يا مساعد» with nothing open — ambient cloud glow, spoken answers for simple questions, Arabic confirm dialog, tray Pause/Quit. See [docs/wake-service.md](docs/wake-service.md)
- 🔜 Next: Windows desktop control, vision model, custom low-power wake-word model trained on the owner's voice.

### 📄 License

MIT — see [LICENSE](LICENSE). Built by **Ahmed El-Baroodi** («بتاع الـ AI»).

---

## 🇪🇬 بالعربي

مساعد مجاني ومفتوح المصدر للتحكم في الكمبيوتر بالصوت، معمول مخصوص للي بيتكلموا **عامية مصرية**. قول اللي انت عاوزه بلهجتك، وهو يجهز الخطة ويوريهالك، ومينفذش غير بعد تأكيدك. التعرف على الصوت بيشتغل محليًا على جهازك، صوتك ما بيطلعش بره.

### ✨ المميزات

- 🗣️ **العامية أولًا** — تحويل الصوت لنص مضبوط على اللهجة المصرية مش الفصحى
- 🔒 **محلي وخاص** — بيشتغل أوفلاين افتراضيًا، من غير حساب ولا كارت
- ✅ **تأكيد قبل التنفيذ** — القراءة بس بتشتغل، الضغط والكتابة محتاجين «تمام» منك، والإرسال والحذف والدفع وكلمات السر يدوي دايمًا
- 🛑 **زرار إيقاف** — ملف `STOP` يوقف كل حاجة، وكل خطوة بتتسجل
- 🌐 **متصفح حقيقي** — تحكم فعلي في الويب بـ Playwright ومتجرب من الأول للآخر
- 📖 **وصفات تتعلم مرة** — علمه المهمة مرة ويعيدها بسرعة
- 🔌 **سيرفر MCP** — وضع تخطيط بس للتكامل مع الوكلاء، عمره ما ينفذ لوحده
- ✨ **كلمة تنبيه وتوهج حواف** — «يا مساعد» قابلة للتغيير من الإعدادات، مع نور حوالين حواف الشاشة بيعدي الضغطات وبيوضح حالة السمع والتفكير والانتهاء

### 🚀 التشغيل السريع

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium

# أمر مكتوب (وضع التجربة افتراضيًا — بيوريك الخطة ومبينفذش)
.venv/bin/python -m voice_assistant.cli --text "افتح جوجل"

# أمر صوتي من ملف WAV
.venv/bin/python -m voice_assistant.cli --wav command.wav

# إعادة وصفة متعلمة
.venv/bin/python -m voice_assistant.cli --recipe demo
```

### 🎛️ الأوضاع

| الوضع | بيعمل إيه |
|---|---|
| `--mode guide` | شرح بس، مفيش تنفيذ |
| `--mode dry-run` *(الافتراضي)* | بيوريك الخطة كاملة ومبينفذش |
| `--mode live` | تنفيذ فعلي وبوابة التأكيد شغالة دايمًا |

### 🛡️ نموذج الأمان

| المستوى | الأفعال | القاعدة |
|---|---|---|
| 🟢 أخضر | قراءة بس | بيشتغل تلقائيًا |
| 🟡 أصفر | ضغط، كتابة، فتح | محتاج «تمام» صريحة منك |
| 🔴 أحمر | إرسال، حذف، دفع، كلمات سر | يدوي دايمًا — عمره ما يبقى تلقائي |

كل خطوة بتتكتب في `logs/actions.jsonl`، وكلمات السر ما بتتلمسش أصلًا.

### 📌 الحالة بصراحة

- ✅ نسخة شغالة ومتجربة 15 ديسمبر 2026 — شوف [تقرير التجربة](docs/test-report-2026-12-15.md)
- ⚠️ مساعد تحت إشرافك مش وحش سرعة: خطوات المتصفح 0.1–0.2 ثانية بعد التخطيط، والصوت والتخطيط هما البطء (تفريغ الصوت على معالج صغير حوالي 40 ثانية للمقطع، وأسرع بكتير على كارت شاشة)
- 🔜 اللي جاي: تحكم في سطح مكتب ويندوز، محرك كلمة تنبيه شغال على طول، نموذج رؤية. الحالي بيكتشف «يا مساعد» من النص المتفرغ، ولسه مش موديل سمع دائم خفيف.

### 📄 الترخيص

MIT — شوف [LICENSE](LICENSE). عمله **أحمد البارودي** («بتاع الـ AI»).
