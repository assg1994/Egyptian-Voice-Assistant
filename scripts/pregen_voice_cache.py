#!/usr/bin/env python3
"""Pre-generate the G-voice phrase cache (VoxCPM2, offline, on the LOQ).

Ahmed approved candidate G (VoxCPM2 controlled clone of the generic
designed voice D, Apache-2.0 -- not anybody's real voice) on
2026-12-17, but live RTF 4.5-6 on the RTX 4060 is too slow for
replies.  Hybrid: fixed phrases are generated ONCE here into
voice_cache/ and tts.speak() plays them instantly; anything dynamic
still goes to Piper.  Piper output is never cached.

Run on the LOQ with the venv that has voxcpm (the NAMAA venv):
    D:\\muse-tools\\trials-2026-12-15\\namaa-egyptian-tts\\.venv\\Scripts\\python.exe ^
        scripts\\pregen_voice_cache.py ^
        --qc-python D:\\muse-tools\\va-test\\venv\\Scripts\\python.exe

Phases (default all): gen runs in a subprocess so VoxCPM2's ~5.5 GB
VRAM is freed before the faster-whisper QC subprocess loads; the
resident wake-service Whisper (~2.2 GB) coexists with either, never
both.  QC keeps only intelligible phrases: failures move to
voice_cache/rejected/ (kept for inspection, never played) and are
listed in voice_cache/manifest.json with their transcripts.

Re-run is incremental: phrases already cached are skipped unless
--force.  --only TEXT (repeatable) regenerates matching phrases,
e.g. after tweaking a respelling for a QC failure.
"""
import argparse
import difflib
import json
import os
import subprocess
import sys
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from voice_assistant import tts  # noqa: E402

# G recipe (candidate G, 2026-12-17): VoxCPM2 + d-ref.wav (the generic
# designed voice D) + Egyptian respelling with shadda/harakat where
# the plain spelling misleads (ريّس / نُص / هيبحّث / أقولّك).
DEFAULT_MODEL = "openbmb/VoxCPM2"
DEFAULT_REF = r"D:\muse-tools\va-test\voice-candidates\d-ref.wav"
REF_TEXT = "تمام يا ريس، سعر الدولار النهارده تمانية وأربعين جنيه ونص تقريبًا."

# (spoken text exactly as wake_service/answers/device/screen say it,
#  generation text with Egyptian respelling).  Dynamic prompts
#  («هفتح كروم، تمام؟», «فتحت {app}») cannot be cached whole and stay
#  on Piper; only genuinely fixed strings belong here.
PHRASES = [
    # wake_service confirmation flow
    ("خلاص، لغيت.", "خلاص، لغيت."),
    ("مش فاهم، قول تمام أو لأ.", "مش فاهم، قول تمام أو لأ."),
    ("خلاص، لغيت عشان مسمعتش تأكيد.", "خلاص، لغيت عشان ما سمعتش تأكيد."),
    ("خلاص، لغيت عشان مخترتش", "خلاص، لغيت عشان ما اخترتش."),
    ("تمام؟", "تمّام؟"),   # QC takes 1-2 heard «تمنى»
    ("تمام يا ريس", "تمام يا ريّس."),
    ("خلص", "خلص."),
    ("جوجل وقف البحث ده دلوقتي. أجرب أبحث في بينج؟",
     "جوجل وقّف البحث ده دلوقتي. أجرّب أبحّث في بينج؟"),
    ("الإجراء ده (إرسال/حذف/دفع/كلمة سر) مش بيتنفذ تلقائي أبداً.",
     "الإجراء ده، إرسال أو حذف أو دفع أو كلمة سر، مش بيتنفّذ تلقائي أبدًا."),
    ("ده لازم يتعمل يدوي", "ده لازم يتعمل يدوي."),
    # greetings (answers.py)
    ("صباح النور، عامل ايه؟", "صباح النور، عامل إيه؟"),
    ("مساء النور، عامل ايه؟", "مساء النور، عامل إيه؟"),
    ("وعليكم السلام، عامل ايه؟", "وعليكم السلام، عامل إيه؟"),
    ("الحمد لله تمام، انت عامل ايه؟", "الحمد لله تمام، إنت عامل إيه؟"),
    # fixed answers / errors
    ("حصلت مشكلة وأنا بنفذ، جرب تاني", "حصلت مشكلة وأنا بنفّذ، جرّب تاني."),
    ("الأمر ده لسه مش مدعوم", "الأمر ده لسه مش مدعوم."),
    ("مش فاهم الأمر ده", "مش فاهم الأمر ده."),
    ("مينفعش نقسم على صفر", "ما ينفعش نقسم على صفر."),
    ("مش قادر أعرف نسبة البطارية دلوقتي",
     "مش قادر أعرف نسبة البطارية دلوقتي."),
    ("لسه معنديش تقرير حالة جاهز، أول ما موسي يبعت تحديث هقولهولك",
     "لسه ما عنديش تقرير حالة جاهز، أول ما موسي يبعت تحديث هقولّهولك."),
    # screen control fixed results
    ("معرفتش أشوف الشاشة دلوقتي", "ما عرفتش أشوف الشاشة دلوقتي."),
    ("بعتها", "بعتّها."),
    ("الخانة فاضية، مفيش حاجة تتبعت", "الخانة فاضية، مفيش حاجة تتبعت."),
    ("معرفتش أبعت، الرسالة لسه في الخانة",
     "ما عرفتش أبعت، الرسالة لسه في الخانة."),
    ("معرفتش أكتب دلوقتي", "ما عرفتش أكتب دلوقتي."),
    # device control fixed results
    ("كتمت الصوت", "كتمت الصوت."),
    ("شغلت الصوت", "شغّلت الصوت."),
    ("قفلت المايك", "قفلت المايك."),
    ("فتحت المايك", "فتحت المايك."),
    ("قفلت الشاشة", "قفلت الشاشة."),
    ("الجهاز هينام دلوقتي", "الجهاز هينام دلوقتي."),
    ("بدلت لغة الكيبورد", "بدّلت لغة الكيبورد."),
    ("شغلت الواي فاي", "شغّلت الواي فاي."),
    ("قفلت الواي فاي", "قفلت الواي فاي."),
    ("الواي فاي مش متصل بأي شبكة", "الواي فاي مش متّصل بأي شبكة."),
    ("شغلت البلوتوث", "شغّلت البلوتوث."),
    ("قفلت البلوتوث", "قفلت البلوتوث."),
    ("البلوتوث شغال", "البلوتوث شغّال."),
    ("البلوتوث مقفول", "البلوتوث مقفول."),
    ("وضع الطيران شغال", "وضع الطيران شغّال."),
    ("وضع الطيران مقفول", "وضع الطيران مقفول."),
    ("الإشعارات شغالة", "الإشعارات شغّالة."),
    ("الإشعارات مقفولة", "الإشعارات مقفولة."),
    ("الكاميرا مسموحة", "الكاميرا مسموحة."),
    ("الكاميرا ممنوعة", "الكاميرا... ممنوعه."),  # QC take1 garbled
    ("المظهر بقى غامق", "المظهر بقى غامق."),
    ("المظهر بقى فاتح", "المظهر بقى فاتح."),
    ("مفيش تحديثات جديدة، الجهاز محدث",
     "مفيش تحديثات جديدة، الجهاز محدّث."),
    ("معرفتش أقرأ المساحة", "ما عرفتش أقرأ المساحة."),
    ("معرفتش أقرأ البطارية دلوقتي", "ما عرفتش أقرأ البطارية دلوقتي."),
]


def _selected(args):
    if not args.only:
        return PHRASES
    wanted = [tts.normalize_cache_text(o) for o in args.only]
    exact = [(s, g) for s, g in PHRASES
             if tts.normalize_cache_text(s) in wanted]
    if exact:
        return exact
    return [(s, g) for s, g in PHRASES
            if any(w in tts.normalize_cache_text(s) for w in wanted)]


def _manifest_path(cache_dir):
    return os.path.join(cache_dir, "manifest.json")


def _load_manifest(cache_dir):
    try:
        with open(_manifest_path(cache_dir), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"voice": "VoxCPM2 candidate G (generic designed ref)",
                "phrases": {}}


def _save_manifest(cache_dir, manifest):
    with open(_manifest_path(cache_dir), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=1)


def phase_gen(args):
    import numpy as np
    cache_dir = args.cache_dir
    os.makedirs(cache_dir, exist_ok=True)
    manifest = _load_manifest(cache_dir)
    todo = []
    for spoken, gen_text in _selected(args):
        path = os.path.join(cache_dir, tts.cache_filename(spoken))
        if os.path.isfile(path) and not args.force and not args.only:
            print("skip (cached): %s" % spoken, flush=True)
            continue
        todo.append((spoken, gen_text, path))
    if not todo:
        print("nothing to generate", flush=True)
        return 0
    if not os.path.isfile(args.ref):
        print("ERROR reference wav missing: %s" % args.ref, flush=True)
        return 2
    os.environ.setdefault("HF_HUB_OFFLINE", "1")  # weights already local
    t0 = time.time()
    from voxcpm import VoxCPM
    model = VoxCPM.from_pretrained(args.model, load_denoiser=False)
    sr = int(getattr(model, "sample_rate", None)
             or getattr(getattr(model, "tts_model", None),
                        "sample_rate", 44100))
    print("loaded %s in %.1fs sr=%d, %d phrases"
          % (args.model, time.time() - t0, sr, len(todo)), flush=True)
    for spoken, gen_text, path in todo:
        t0 = time.time()
        wav = model.generate(text=gen_text, prompt_wav_path=args.ref,
                             prompt_text=REF_TEXT,
                             inference_timesteps=args.timesteps)
        audio = np.asarray(wav, dtype=np.float32).flatten()
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        if peak > 0.98:            # G take peaked hot; normalize down
            audio = audio * (0.95 / peak)
        pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
        tmp = path + ".tmp.wav"
        with wave.open(tmp, "wb") as fh:
            fh.setnchannels(1)
            fh.setsampwidth(2)
            fh.setframerate(sr)
            fh.writeframes(pcm.tobytes())
        os.replace(tmp, path)
        gen_s = time.time() - t0
        dur = len(audio) / float(sr)
        manifest["phrases"][tts.normalize_cache_text(spoken)] = {
            "text": spoken, "gen_text": gen_text,
            "file": os.path.basename(path), "seconds": round(dur, 2),
            "gen_s": round(gen_s, 1), "rtf": round(gen_s / dur, 2)
            if dur else None, "qc": None}
        _save_manifest(cache_dir, manifest)
        print("gen %.1fs audio %.2fs rtf %.2f  %s"
              % (gen_s, dur, gen_s / dur if dur else 0, spoken),
              flush=True)
    return 0


def _qc_score(spoken, heard):
    a, b = tts.normalize_cache_text(spoken), tts.normalize_cache_text(heard)
    if not a or not b:
        return 0.0
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    aw, bw = set(a.split()), set(b.split())
    overlap = len(aw & bw) / float(len(aw)) if aw else 0.0
    return max(ratio, overlap)


def phase_qc(args):
    cache_dir = args.cache_dir
    manifest = _load_manifest(cache_dir)
    rejected = os.path.join(cache_dir, "rejected")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from faster_whisper import WhisperModel
    t0 = time.time()
    try:
        model = WhisperModel(args.whisper_model, device="cuda",
                             compute_type="float16")
        device = "cuda"
    except Exception:
        model = WhisperModel(args.whisper_model, device="cpu",
                             compute_type="int8")
        device = "cpu"
    print("whisper %s on %s loaded in %.1fs"
          % (args.whisper_model, device, time.time() - t0), flush=True)
    kept = failed = 0
    for spoken, _gen in _selected(args):
        key = tts.normalize_cache_text(spoken)
        entry = manifest["phrases"].get(key)
        path = os.path.join(cache_dir, tts.cache_filename(spoken))
        if entry is None or not os.path.isfile(path):
            continue
        if entry.get("qc") and not args.only and not args.force:
            kept += 1
            continue
        segments, _info = model.transcribe(
            path, language="ar", beam_size=1, vad_filter=True)
        heard = " ".join(s.text.strip() for s in segments).strip()
        score = _qc_score(spoken, heard)
        ok = score >= 0.55
        entry["qc"] = {"heard": heard, "score": round(score, 2),
                       "ok": ok, "ts": int(time.time())}
        print("qc %s score=%.2f heard=%r want=%r"
              % ("OK " if ok else "FAIL", score, heard, spoken),
              flush=True)
        if ok:
            kept += 1
        else:
            failed += 1
            os.makedirs(rejected, exist_ok=True)
            os.replace(path, os.path.join(
                rejected, os.path.basename(path)))
        _save_manifest(cache_dir, manifest)
    print("qc done: kept=%d failed=%d" % (kept, failed), flush=True)
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--phase", choices=("all", "gen", "qc"),
                    default="all")
    ap.add_argument("--cache-dir", default=tts.voice_cache_dir())
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--ref", default=DEFAULT_REF)
    ap.add_argument("--timesteps", type=int, default=10)
    ap.add_argument("--whisper-model",
                    default="mobiuslabsgmbh/faster-whisper-large-v3-turbo")
    ap.add_argument("--qc-python", default=sys.executable,
                    help="python with faster-whisper (va-test venv)")
    ap.add_argument("--only", action="append", default=[],
                    help="regenerate phrases containing this text")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    os.environ.setdefault("PYTHONUTF8", "1")
    if args.phase == "gen":
        return phase_gen(args)
    if args.phase == "qc":
        return phase_qc(args)
    # all: gen subprocess exits first (frees VoxCPM2 VRAM), then QC.
    base = [os.path.abspath(__file__), "--cache-dir", args.cache_dir,
            "--model", args.model, "--ref", args.ref,
            "--timesteps", str(args.timesteps),
            "--whisper-model", args.whisper_model]
    for only in args.only:
        base += ["--only", only]
    if args.force:
        base.append("--force")
    rc = subprocess.run([sys.executable] + base + ["--phase", "gen"]).returncode
    if rc != 0:
        print("gen phase failed rc=%d" % rc, flush=True)
        return rc
    return subprocess.run(
        [args.qc_python] + base + ["--phase", "qc"]).returncode


if __name__ == "__main__":
    sys.exit(main())
