# Test report — 2026-12-15 (VM, LOQ untouched/hibernated)

| Component | Result | Evidence |
|---|---|---|
| Planner (Egyptian commands) | ✅ PASS | «افتح جوجل»→google.com, «دور عن سعر الدولار»→search, screenshot green |
| Safety gate | ✅ PASS | red (ابعت/احذف) never auto-yes, needs typed «تمام»; yellow confirm/deny works |
| Recipe learn/replay | ✅ PASS | demo recipe saved, replay 0.24s total, 2/2 actions ok |
| Browser executor (real Chromium) | ✅ PASS local | open demo page 0.16s, screenshot 0.11s, title correct |
| Browser external sites | ⚠️ BLOCKED on VM | google.com ERR_TUNNEL_CONNECTION_FAILED (VM proxy), not code — retest on LOQ |
| STT small model | ⚠️ WEAK | Egyptian text garbled («أعلم بك في قناة بتاع اللي إياي…») |
| STT large-v3-turbo | ✅ GOOD | «أهلاً بك في قناة الإي آي، سنجرب أداة جديدة مثل ما ندفع ولا جنيه» — near-correct; ~46s/clip CPU VM, GPU needed |
| Secret scan | ✅ CLEAN | no keys/passwords in repo |
| Desktop/mic/vision | 🔜 LOQ | pyautogui/UIA, mic, Qwen3-VL — needs LOQ awake |

Action success: 4/4 local browser actions. Speed honest: actions fast, voice+planning slow on CPU.
Publish readiness: NOT yet — needs LOQ external-site test, mic test, desktop test, Ahmed «تمام».
