# Test report — 2026-12-15

Local test run of the working MVP (CPU-only machine; no GPU). Results below
are what was actually exercised in that run — anything not tested is marked
as such rather than claimed.

| Component | Result | Evidence |
|---|---|---|
| Planner (Egyptian commands) | ✅ PASS | «افتح جوجل» → google.com, «دور عن سعر الدولار» → search, screenshot is green (read-only) |
| Safety gate | ✅ PASS | Red actions (send/delete) never auto-confirm and need a typed «تمام»; yellow confirm/deny works |
| Recipe learn/replay | ✅ PASS | Demo recipe saved and replayed in 0.24s total, 2/2 actions ok |
| Browser executor (real Chromium) | ✅ PASS (local page) | Bundled demo page opened in 0.16s, screenshot in 0.11s, page title correct |
| Browser external sites | ⚠️ NOT VERIFIED in this run | The test environment's network restrictions blocked external sites, so live-site browsing was not exercised here |
| Speech-to-text, small model | ⚠️ WEAK | Egyptian Arabic came out garbled — not recommended |
| Speech-to-text, `large-v3-turbo` | ✅ GOOD | Near-correct Egyptian Arabic transcription; ~46s/clip on CPU, so a GPU is recommended for comfortable use |
| Secret scan | ✅ CLEAN | No keys or passwords in the repository |
| Desktop control / live microphone / vision | 🔜 PLANNED | Not yet implemented or tested: Windows desktop control (pyautogui/UIA), live mic input, and a vision model are next steps |

Action success in this run: 4/4 local browser actions. Honest speed note:
browser actions are fast (~0.1–0.2s once planned); voice transcription and
planning on CPU are the bottleneck.

## Known limitations

- External websites were not verified in the 2026-12-15 run (see above).
- Desktop control, live microphone, and vision are planned, not shipped.
- CPU transcription is slow; use `large-v3-turbo` on a GPU where possible.
