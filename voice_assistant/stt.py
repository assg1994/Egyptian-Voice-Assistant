"""Speech-to-text: faster-whisper, Egyptian Arabic prompt. تحويل الصوت لنص."""
import subprocess
import numpy as np
EGYPTIAN_PROMPT = "كلام بالعامية المصرية: افتح جوجل، دور عن، تمام، لأ، شكراً يا ريس."

def _load_wav16k(path):
    raw = subprocess.run(["ffmpeg","-v","error","-i",path,"-f","f32le","-ac","1","-ar","16000","-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()

def transcribe(wav_path, model_size="small", language="ar"):
    from faster_whisper import WhisperModel
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments, info = model.transcribe(_load_wav16k(wav_path), language=language,
                                      initial_prompt=EGYPTIAN_PROMPT, vad_filter=True)
    text = " ".join(s.text.strip() for s in segments).strip()
    return {"text": text, "language": info.language,
            "language_probability": round(info.language_probability, 3)}
