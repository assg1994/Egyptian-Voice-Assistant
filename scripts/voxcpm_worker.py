#!/usr/bin/env python3
"""Persistent VoxCPM2 G-voice worker: load once, synthesize many.

Run by the venv that has voxcpm (on the LOQ: the NAMAA venv), spawned
and owned by voice_assistant.tts.VoxCpmBackend.  JSON-lines protocol:

    stdin   {"text": "...", "out": "C:\\\\path\\\\reply.wav"}
            {"cmd": "ping"} / {"cmd": "shutdown"}
    stdout  {"ready": true, "warmup_s": ..., "load_s": ..., "sr": ...}
            {"ok": true, "seconds": ..., "gen_s": ...}
            {"ok": false, "error": "<ExceptionType>"}

stdout carries ONLY protocol lines; everything else (library prints,
torch.compile noise) goes to stderr, which the parent logs to
logs/voxcpm-worker.log.

Compile route (proven on the LOQ RTX 4060 8 GB, 2026-12-17, with
triton-windows in the NAMAA venv; warm RTF 0.56, first audio 0.30 s,
GPU total 7440 MiB including the resident Whisper):
  * PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True (before torch)
  * load with optimize=False, shrink both KV caches 8192 -> 1024 via
    setup_cache(), THEN tts_model.optimize() (torch.compile)
  * load_denoiser=False, inference_timesteps=10, cfg_value=2.0
  * prompt = d-ref.wav (generic designed voice D) + its transcript,
    exactly the candidate-G recipe from scripts/pregen_voice_cache.py
First-config compile warmup took 335-510 s in trials (the inductor
cache may shorten later starts); the parent never blocks speech on
it -- Piper speaks until this worker reports ready.
"""
import argparse
import json
import os
import sys
import time
import wave

# Must be set before torch/voxcpm import.
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
os.environ.setdefault("HF_HUB_OFFLINE", "1")   # weights already local
os.environ.setdefault("PYTHONUTF8", "1")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DEFAULT_MODEL = "openbmb/VoxCPM2"
DEFAULT_REF = r"D:\muse-tools\va-test\voice-candidates\d-ref.wav"
# Transcript of d-ref.wav; identical to pregen_voice_cache.REF_TEXT.
REF_TEXT = "تمام يا ريس، سعر الدولار النهارده تمانية وأربعين جنيه ونص تقريبًا."
# Realistic dynamic reply (confirm prompt shape) so compile shapes and
# the prompt path are warm before the first real request.
WARMUP_TEXT = "تمام يا ريّس، هفتح كروم دلوقتي وبعدين أقولّك النتيجة على طول."


def _respell(text):
    """Exact pregen phrase respelling first, else the shared Egyptian
    word map in voice_assistant.tts (same rules the cache was built
    with: ريّس / تمّام / ما سمعتش / شغّلت ...)."""
    try:
        from voice_assistant import tts
    except Exception:
        return text
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "pregen_voice_cache",
            os.path.join(ROOT, "scripts", "pregen_voice_cache.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        key = tts.normalize_cache_text(text)
        for spoken, gen_text in module.PHRASES:
            if tts.normalize_cache_text(spoken) == key:
                return gen_text
    except Exception:
        pass
    return tts.respell_egyptian(text)


class Worker:
    def __init__(self, args, emit):
        self.args = args
        self.emit = emit
        self.model = None
        self.sr = 48000

    def load(self):
        t0 = time.time()
        from voxcpm import VoxCPM
        # optimize=False: we shrink the KV caches first, then compile.
        self.model = VoxCPM.from_pretrained(
            self.args.model, load_denoiser=False, optimize=False)
        tts_model = self.model.tts_model
        self.sr = int(getattr(tts_model, "sample_rate", None)
                      or getattr(self.model, "sample_rate", 48000))
        for lm in (tts_model.base_lm, tts_model.residual_lm):
            old = lm.kv_cache.kv_cache
            lm.setup_cache(1, self.args.kv_length, old.device, old.dtype)
            del old
        try:
            import torch
            torch.cuda.empty_cache()
        except Exception:
            pass
        tts_model.optimize()
        load_s = time.time() - t0
        # Warm up with the real prompt+ref path (first prompt pays any
        # remaining compile); discard the audio.
        t1 = time.time()
        self._generate(WARMUP_TEXT)
        warmup_s = time.time() - t1
        gpu_mib = None
        try:
            import torch
            free, total = torch.cuda.mem_get_info()
            gpu_mib = round((total - free) / 1048576)
        except Exception:
            pass
        self.emit({"ready": True, "load_s": round(load_s, 1),
                   "warmup_s": round(warmup_s, 1),
                   "total_s": round(time.time() - t0, 1),
                   "sr": self.sr, "gpu_used_mib": gpu_mib})

    def _generate(self, text):
        import numpy as np
        wav = self.model.generate(
            text=text, prompt_wav_path=self.args.ref,
            prompt_text=REF_TEXT,
            inference_timesteps=self.args.timesteps,
            cfg_value=self.args.cfg, max_len=512)
        audio = np.asarray(wav, dtype=np.float32).flatten()
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        if peak > 0.98:            # G take peaked hot; normalize down
            audio = audio * (0.95 / peak)
        return audio

    def synthesize(self, text, out_path):
        import numpy as np
        t0 = time.time()
        audio = self._generate(_respell(text))
        if not len(audio):
            raise ValueError("empty audio")
        pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
        tmp = out_path + ".tmp.wav"
        with wave.open(tmp, "wb") as fh:
            fh.setnchannels(1)
            fh.setsampwidth(2)
            fh.setframerate(self.sr)
            fh.writeframes(pcm.tobytes())
        os.replace(tmp, out_path)
        return {"ok": True, "seconds": round(len(audio) / float(self.sr), 2),
                "gen_s": round(time.time() - t0, 2)}


def _pid_alive(pid):
    if sys.platform == "win32":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong(0)
        ok = ctypes.windll.kernel32.GetExitCodeProcess(
            handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259      # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--ref", default=DEFAULT_REF)
    ap.add_argument("--timesteps", type=int, default=10)
    ap.add_argument("--cfg", type=float, default=2.0)
    ap.add_argument("--kv-length", type=int, default=1024)
    ap.add_argument("--parent-pid", type=int, default=0,
                    help="exit when this pid dies (no orphan GPU worker)")
    args = ap.parse_args()

    # Protocol on the real stdout; library chatter to stderr.
    proto = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr

    def emit(obj):
        try:
            proto.write(json.dumps(obj, ensure_ascii=False) + "\n")
            proto.flush()
        except OSError:
            os._exit(4)             # parent gone; do not linger on GPU

    if args.parent_pid:
        import threading

        def _watch_parent():
            while True:
                time.sleep(2)
                if not _pid_alive(args.parent_pid):
                    os._exit(4)
        threading.Thread(target=_watch_parent, daemon=True).start()

    if not os.path.isfile(args.ref):
        emit({"ready": False, "error": "ref_missing"})
        return 2
    worker = Worker(args, emit)
    try:
        worker.load()
    except Exception as exc:                       # noqa: BLE001
        print("voxcpm worker load failed: %r" % (exc,), file=sys.stderr,
              flush=True)
        emit({"ready": False, "error": type(exc).__name__})
        return 2

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            emit({"ok": False, "error": "bad_json"})
            continue
        if req.get("cmd") == "ping":
            emit({"ok": True, "ready": True})
            continue
        if req.get("cmd") == "shutdown":
            emit({"ok": True, "bye": True})
            return 0
        text, out = req.get("text") or "", req.get("out") or ""
        if not text or not out:
            emit({"ok": False, "error": "missing_text_or_out"})
            continue
        try:
            emit(worker.synthesize(text, out))
        except Exception as exc:                   # noqa: BLE001
            print("voxcpm worker synth failed: %r" % (exc,),
                  file=sys.stderr, flush=True)
            emit({"ok": False, "error": type(exc).__name__})
            if "out of memory" in str(exc).lower():
                # CUDA context is poisoned; exit so the parent restarts
                # us once with a clean context.  Piper covers meanwhile.
                return 3
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
