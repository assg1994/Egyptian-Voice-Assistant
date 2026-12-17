# Assistant-status bridge — «موسي وصل لفين؟»

Ahmed asks the voice assistant **«يا مساعد، موسي وصل لفين؟»** (or «آخر
تقرير؟» / «إيه اللي شغال دلوقتي؟» / «وصلت لفين في الباك أب؟») and it
answers **by voice** with Muse's latest status and report — no browser,
no terminal.

## How it works

1. **Producer (Muse VM):** `~/workspace/voice-assistant-bridge/status_cli.py`
   writes `status.json` atomically to the bridge folder and to
   `~/workspace/second-brain/assistant-status/status.json`.
2. **Transport:** the existing Syncthing `second-brain` folder carries it
   VM → LOQ (`D:\muse-tools\second-brain\assistant-status\status.json`).
   Chosen over a Tailscale HTTP endpoint: sync already exists, so no
   server, no token, no open port; the assistant only ever reads.
3. **Consumer (this repo):** `voice_assistant/assistant_status.py`
   detects the intent, loads the file, and builds a short Egyptian
   spoken summary (headline + running tasks + latest report + blocker,
   ending «أقولك التفاصيل؟»). `core.plan_rules` wraps it in
   `Action(kind="answer", risk="green")`, which `wake_service` already
   speaks via `tts.speak` (or shows) and never opens a browser for.

Stale data is spoken honestly («آخر تحديث من موسي كان من ساعة» after
30 minutes); a missing/corrupt file answers «لسه موصلنيش أي تقرير من
موسي» instead of inventing a status.

## Schema (version 1, multiple assistants)

```json
{"schema_version": 1, "assistants": [{
  "name": "muse", "display_name_ar": "موسي",
  "updated_at": "2026-12-17T07:35:00+02:00",
  "headline_ar": "…",
  "running_tasks": [{"title": "…", "status": "running",
                     "progress_note": "…"}],
  "latest_reports": [{"title": "…", "summary_ar": "…",
                      "at": "…", "path": "…"}],
  "blockers": ["…"], "next_steps": ["…"]}]}
```

A future assistant registers with its own `name`/`display_name_ar`;
«فلان وصل لفين؟» then matches by display name with no code change.
Status file location can be overridden with `VA_STATUS_PATH` or
`assistant_status_path` in config.

Tests: `python tests/test_assistant_status.py` (intents, topic match,
stale/missing/corrupt fallbacks, multi-assistant, planner green answer
with no browser target).
