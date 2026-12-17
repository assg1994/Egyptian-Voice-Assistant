"""CLI: python -m voice_assistant.cli --text "..." | --wav file.wav | --recipe name

Output is an ASCII summary by default (HEARD / WAKE / PLAN / TARGET / MODE):
Windows Terminal has no bidi shaping, so raw Arabic lines render reversed
there. Pass --show-arabic in a terminal with proper RTL support to also see
the Arabic transcript, command and query.
"""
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
    ap = argparse.ArgumentParser(description="Voice Assistant")
    ap.add_argument("--text"); ap.add_argument("--wav"); ap.add_argument("--recipe")
    ap.add_argument("--save-recipe"); ap.add_argument("--yes", action="store_true",
                    help="auto-confirm yellow actions (testing only)")
    ap.add_argument("--desktop", action="store_true"); ap.add_argument("--headed", action="store_true")
    ap.add_argument("--mode", choices=["guide", "dry-run", "live"], default="dry-run",
                    help="default dry-run; pass --mode live to actually execute (confirm gate still applies)")
    ap.add_argument("--wake-word", help="override the configured wake phrase")
    ap.add_argument("--no-wake-check", action="store_true",
                    help="do not detect/strip the configured wake phrase")
    ap.add_argument("--show-arabic", action="store_true",
                    help="also print Arabic transcript/command/query (needs an RTL-capable terminal; reversed in Windows Terminal)")
    a = ap.parse_args()
    transcript = ""
    cmd = ""
    if a.recipe:
        plan = load_recipe(a.recipe)
        cmd = plan.command
    else:
        cmd = a.text
        if a.wav:
            from .stt import transcribe
            r = transcribe(a.wav, CFG["whisper_model"])
            print(f"HEARD: language={r['language']} confidence={r['language_probability']}")
            transcript = r["text"]
            cmd = r["text"]
        if not cmd:
            ap.error("--text or --wav or --recipe required")
        if CFG.get("wake_word_enabled", True) and not a.no_wake_check:
            cfg = dict(CFG)
            if a.wake_word:
                cfg["wake_word"] = a.wake_word
                cfg["wake_word_aliases"] = [a.wake_word]
            wake = WakeWordDetector.from_config(cfg).process_transcript(cmd)
            print(f"WAKE: {'yes' if wake.detected else 'no'}")
            if wake.detected:
                if not wake.command:
                    print("LISTENING: wake phrase only, say the command.")
                    if a.show_arabic and transcript:
                        print("TRANSCRIPT (Arabic):", transcript)
                    return 0
                cmd = wake.command
        plan = make_plan(cmd, CFG)
    kinds = ", ".join(f"{x.kind}/{x.risk}" for x in plan.actions) or "none"
    print(f"PLAN: {kinds} via {plan.source}")
    for x in plan.actions:
        if x.target:
            print(f"TARGET: {x.target}")
    print(f"MODE: {a.mode}" + (" (nothing executed)" if a.mode != "live" else ""))
    if a.show_arabic:
        if transcript:
            print("TRANSCRIPT (Arabic):", transcript)
        print("COMMAND (Arabic):", cmd)
        for x in plan.actions:
            if x.value:
                print(f"QUERY/VALUE (Arabic): {x.value}")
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
        print("RECIPE SAVED:", save_recipe(a.save_recipe, plan))
    return 0 if all(r["ok"] for r in results) else 1

if __name__ == "__main__":
    sys.exit(main())
