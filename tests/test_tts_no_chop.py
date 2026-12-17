"""Regression: no choppy gaps («تقطيع فالصوت الروبوتي», 2026-12-17).

Piper pads each call with ~0.17s lead + ~0.07s trail silence; 12-word
chunks concatenated into holes every 12 words. Whole utterance = one
call; concat trims padding and inserts one controlled pause.
"""
import os, struct, sys, tempfile, wave
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from voice_assistant import tts

RATE = 22050
def make_wav(path, lead_s, tone_s, trail_s):
    n = int(RATE * (lead_s + tone_s + trail_s))
    samples = [0] * int(RATE * lead_s) + [8000] * int(RATE * tone_s) \
        + [0] * int(RATE * trail_s)
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(struct.pack("<%dh" % len(samples), *samples))

def silence_runs(path, min_s=0.08):
    with wave.open(path) as w:
        n, rate = w.getnframes(), w.getframerate()
        data = struct.unpack("<%dh" % n, w.readframes(n))
    runs, start = [], None
    for i, s in enumerate(data):
        if abs(s) < 328:
            if start is None: start = i
        else:
            if start is not None and (i - start) / rate > min_s:
                runs.append((i - start) / rate)
            start = None
    return runs, n / rate

def main():
    # 25-word reply = ONE chunk (one Piper call, no seams)
    text = " ".join(["كلمة"] * 25)
    assert len(tts.chunk_text(text)) == 1, tts.chunk_text(text)
    # Long text splits at sentences only
    long_text = "الجملة الأولى هنا. " + " ".join(["كلمة"] * 45) + ". خلاص."
    assert len(tts.chunk_text(long_text)) >= 2
    with tempfile.TemporaryDirectory() as d:
        pieces = []
        for i in range(3):
            p = os.path.join(d, "p%d.wav" % i)
            make_wav(p, 0.17, 1.0, 0.07)   # Piper-style padding
            pieces.append(p)
        out = os.path.join(d, "out.wav")
        assert tts._concat_wavs(pieces, out)
        runs, dur = silence_runs(out)
        # Only the two controlled 120ms pauses (+30ms pads), no 0.24s holes
        assert all(r < 0.20 for r in runs), runs
        assert dur < 3.6, dur   # was 3.72 untrimmed
        # Single piece: lead trimmed, starts promptly
        out1 = os.path.join(d, "out1.wav")
        assert tts._concat_wavs(pieces[:1], out1)
        runs1, dur1 = silence_runs(out1)
        assert dur1 < 1.1, dur1
    print("test_tts_no_chop PASS")

if __name__ == "__main__":
    main()
