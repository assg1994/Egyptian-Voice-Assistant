"""Speech-to-text: faster-whisper, Egyptian Arabic prompt. تحويل الصوت لنص."""
import subprocess
import numpy as np
EGYPTIAN_PROMPT = "كلام بالعامية المصرية: افتح جوجل، دور عن، تمام، لأ، شكراً يا ريس."

def _load_wav16k(path):
    raw = subprocess.run(["ffmpeg","-v","error","-i",path,"-f","f32le","-ac","1","-ar","16000","-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()

def _device_candidates():
    """GPU first when CUDA is really present, CPU as the safe fallback.

    On the LOQ (RTX 4060) forcing CPU made a 12s sample take 29.5s; on a
    machine without CUDA this still lands on CPU int8 exactly as before.
    """
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            return [("cuda", "float16"), ("cpu", "int8")]
    except Exception:
        pass
    return [("cpu", "int8")]

def transcribe(wav_path, model_size="small", language="ar"):
    from faster_whisper import WhisperModel
    model, last_error = None, None
    for device, compute_type in _device_candidates():
        try:
            model = WhisperModel(model_size, device=device, compute_type=compute_type)
            break
        except Exception as e:  # e.g. CUDA present but cuDNN missing -> CPU
            last_error = e
    if model is None:
        raise last_error
    segments, info = model.transcribe(_load_wav16k(wav_path), language=language,
                                      initial_prompt=EGYPTIAN_PROMPT, vad_filter=True)
    text = " ".join(s.text.strip() for s in segments).strip()
    return {"text": text, "language": info.language,
            "language_probability": round(info.language_probability, 3)}
