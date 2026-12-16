# 🎙️ المساعد الصوتي — Egyptian Arabic Voice Computer Assistant

**Free, open-source alternative to voice computer-use agents (like OpenAI Skydive) — built for Egyptian Arabic, runs locally, confirms before every action.**
**بديل مجاني ومفتوح المصدر للتحكم في الكمبيوتر بالصوت، بالعامية المصرية، بيشتغل محلياً وبيأكد قبل كل خطوة.**

## Honest status / الحالة بصراحة
- ✅ Working MVP tested 2026-12-15: Arabic voice → text (faster-whisper large-v3-turbo), Egyptian command planner, real Playwright browser actions, confirm gate, kill switch, action log, learn-once recipes with fast replay.
- ⚠️ Speed: supervised assistant, not Skydive. Browser actions ~0.1–0.2s each once planned; planning/voice is the bottleneck (CPU transcription ~40s/clip on a small VM, GPU on a laptop is far faster). Skydive claims 300 clicks/min; we claim safety and Arabic.
- 🔜 Desktop control (pyautogui/UIA), live microphone, vision model (Qwen3-VL on Ollama) — LOQ/Windows stage.

## Quick start / التشغيل
```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
.venv/bin/python -m voice_assistant.cli --text "افتح جوجل"
.venv/bin/python -m voice_assistant.cli --wav command.wav
.venv/bin/python -m voice_assistant.cli --recipe demo
```

## Modes / الأوضاع (adapted idea from Freefall, MIT, macOS-only — idea adapted, no code copied)
- `--mode guide` شرح بس، مفيش تنفيذ. `--mode dry-run` (default) بيوريك الخطة من غير ما ينفذ. `--mode live` تنفيذ فعلي وبوابة التأكيد شغالة دايماً.
- Fast decision lane + change-gated screen frames + `vendor:model` config + MCP server (`python -m voice_assistant.mcp_server`, dry-run planning only).

## Safety / الأمان
- 🟢 Read-only actions run. 🟡 Click/type/open need your «تمام». 🔴 Send/delete/pay/password always manual — never auto, passwords never handled.
- Kill switch: create a `STOP` file. Every action is logged to `logs/actions.jsonl`.

## Architecture / المعمارية
Voice (faster-whisper, Egyptian prompt) → Planner (offline rules, optional local Ollama qwen2.5:7b or Gemini free key) → Confirm gate → Playwright (web) / pyautogui+UIA (Windows desktop) → Log + Recipe learning.

## License
MIT — see LICENSE. Built by Ahmed El-Baroodi («بتاع الـ AI»).
