# Always-listening wake service — «يا مساعد»

Say **«يا مساعد»** with nothing open: no terminal, no click. The ambient
cloud light appears around the screen edges, the assistant listens for the
command, answers simple questions directly by voice (dollar price, time,
math — no browser), and asks «تمام؟» in an Arabic dialog (or by voice)
before anything yellow executes. Red actions never execute.

## How it works

```
microphone (ffmpeg DirectShow pipe)
  -> energy VAD (numpy, ~0 idle CPU, adaptive noise floor)
  -> only speech segments are transcribed (warm faster-whisper
     large-v3-turbo, GPU float16, CPU int8 fallback, model kept loaded)
  -> wake match: «يا مساعد» + aliases + STT-confusion «لا مساعد»
     (start-anchored, so mid-sentence speech never triggers)
  -> ambient cloud glow (listening -> thinking -> done -> off)
  -> plan: answer (spoken) / search / open (yellow, confirm) / red (blocked)
```

Route choice, measured on the LOQ (RTX 4060) 2026-12-17: openWakeWord has
no Arabic pretrained model and custom training needs a synthetic-data
pipeline; sherpa-onnx keyword spotting ships English/Chinese models; Vosk
Arabic is a large download with unknown Egyptian accuracy. VAD + warm
Whisper was already installed, already hears Ahmed's «يا مساعد» (4/4 real
takes, 0.37 s warm transcribe), and costs ~0.4% of one CPU core idle,
~580 MB RAM and ~2.2 GB VRAM for the resident model. Latency from end of
speech to wake decision is about 0.7 s (endpoint silence) + 0.4 s (STT).
Zero false wakes on Arabic non-wake speech, English speech, silence and
noise in simulation. Long room/TV speech is checked on its first 5 s only.

Honest limits: this is segment transcription, not a tiny wake-word chip
model — every speech burst in the room gets transcribed locally (nothing
is saved or sent), and a TV saying something very close to «يا مساعد» at
the start of a sentence could wake it. The confirm gate still protects
every yellow action. A custom openWakeWord model trained on Ahmed's own
voice samples is the future low-power route.

## Install (Windows)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-wake-service.ps1 -Start
```

Creates a Startup shortcut, a desktop shortcut
(**Voice Assistant Always On**) and a scheduled task
(**Voice Assistant Wake Service**, at logon, user session, hidden).
Uninstall with `-Uninstall`. Tray icon: Pause/Resume listening, Quit.
Kill switches: tray Quit, Ctrl+Alt+Q, saying «قف», or creating the `STOP`
file in the app folder.

## Voice replies (G voice, live + cache)

Spoken replies use Ahmed's approved candidate-G voice (VoxCPM2,
generic designed reference, Apache-2.0) in this order:
**cache > live VoxCPM2 > Piper**. Fixed phrases are pre-generated
into `voice_cache/` (`scripts/pregen_voice_cache.py`, 50 phrases) and
play instantly. Dynamic replies go to a persistent worker
(`scripts/voxcpm_worker.py`, JSON-lines, spawned at service start by
the venv that has voxcpm; compile route: KV cache 8192->1024 before
`optimize()`, timesteps 10, cfg 2.0, no denoiser). Compile warmup
takes minutes, so Piper speaks until the worker reports ready
(`logs/voxcpm-status.json`); a worker crash restarts once, then
parks with Piper covering. Config: `voxcpm_enabled`,
`voxcpm_python`, `voxcpm_worker`, `voxcpm_ref`, `voxcpm_timeout_s`.

## Privacy

Audio is processed locally in a rolling in-memory buffer. No recordings
are saved by default and nothing leaves the machine (the model loads
offline from cache). The action log records event kinds only, not
transcripts. Pause from the tray stops microphone capture entirely.

## Simulate / test

```powershell
python -m voice_assistant.wake_service --simulate take1.wav take2.wav --auto-confirm yes
python tests\test_wake_service.py
```

Simulation streams WAV files through the same VAD -> wake -> plan pipeline
in dry-run; nothing executes.
