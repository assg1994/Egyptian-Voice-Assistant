"""CLI: python -m voice_assistant.cli --text "افتح جوجل" | --wav file.wav | --recipe name
واجهة الاستخدام."""
import argparse, json, sys
from pathlib import Path
from .core import make_plan, save_recipe, load_recipe
from .executor import BrowserExecutor, DesktopExecutor, run_plan
from .wake import WakeWordDetector

CFG = json.loads((Path(__file__).parent.parent / "config.json").read_text(encoding="utf-8"))

def _force_utf8():
    # Windows consoles default to cp1252 and crash printing Arabic.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

def main():
    _force_utf8()
    ap = argparse.ArgumentParser(description="المساعد الصوتي — Voice Assistant")
    ap.add_argument("--text"); ap.add_argument("--wav"); ap.add_argument("--recipe")
    ap.add_argument("--save-recipe"); ap.add_argument("--yes", action="store_true",
                    help="auto-confirm yellow actions (testing only)")
    ap.add_argument("--desktop", action="store_true"); ap.add_argument("--headed", action="store_true")
    ap.add_argument("--mode", choices=["guide", "dry-run", "live"], default="dry-run",
                    help="default dry-run; pass --mode live to actually execute (confirm gate still applies)")
    ap.add_argument("--wake-word", help="override the configured wake phrase")
    ap.add_argument("--no-wake-check", action="store_true",
                    help="do not detect/strip the configured wake phrase")
    a = ap.parse_args()
    if a.recipe:
        plan = load_recipe(a.recipe)
    else:
        cmd = a.text
        if a.wav:
            from .stt import transcribe
            r = transcribe(a.wav, CFG["whisper_model"])
            print("🎙️ سمعت:", r["text"], f"({r['language']} {r['language_probability']})")
            cmd = r["text"]
        if not cmd:
            ap.error("--text or --wav or --recipe required")
        if CFG.get("wake_word_enabled", True) and not a.no_wake_check:
            cfg = dict(CFG)
            if a.wake_word:
                cfg["wake_word"] = a.wake_word
                cfg["wake_word_aliases"] = [a.wake_word]
            wake = WakeWordDetector.from_config(cfg).process_transcript(cmd)
            if wake.detected:
                print("✨ سمعت كلمة التنبيه:", wake.phrase)
                if not wake.command:
                    print("👂 أنا سامعك، قول الأمر اللي عاوزه.")
                    return 0
                cmd = wake.command
        plan = make_plan(cmd, CFG)
    print("📋 الخطة:", [(x.kind, x.target, x.risk) for x in plan.actions], "via", plan.source)
    if a.mode in ("guide", "dry-run"):
        ex = DesktopExecutor(dry_run=True)  # never launch browser/desktop in dry modes
    else:
        ex = DesktopExecutor(dry_run=not a.desktop) if a.desktop else BrowserExecutor(headless=not a.headed)
    try:
        results = run_plan(plan, ex, auto_yes=a.yes, mode=a.mode)
    finally:
        if hasattr(ex, "close"): ex.close()
    print(json.dumps(results, ensure_ascii=False, indent=2))
    if a.save_recipe and all(r["ok"] for r in results):
        print("💾 recipe:", save_recipe(a.save_recipe, plan))
    return 0 if all(r["ok"] for r in results) else 1

if __name__ == "__main__":
    sys.exit(main())
