# Golden evaluation — التقييم الذهبي (P0 Phase 4)

A repeatable, measured check of the whole voice path — transcript, wake
detection, intent/plan, safety class, warm latency, false accepts — on
Ahmed's own recordings plus locally generated negatives. Numbers, not
impressions: every figure below was measured on the LOQ (RTX 4060,
CUDA float16) on 2026-12-17.

## How to run

```powershell
# On the machine with faster-whisper + the WAVs (the LOQ):
python -m voice_assistant.evaluate --wav-dir <dir-with-golden-wavs> `
    --json golden-report.json
```

- `--model` defaults to `whisper_model` from `config.json`
  (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`) — the model the
  assistant actually runs. Evaluating a different model measures the
  wrong thing (see "small vs turbo" below).
- Each WAV is transcribed **twice** with one warm `WhisperEngine`;
  reported latency is the **second (warm) run**, both runs are kept in
  the JSON (`latency_runs`).
- Synthetic negatives are generated into `<wav-dir>/synthetic-negatives/`
  (deterministic, fixed seed) unless `--no-synthetic` is passed.
- Exit code is non-zero when any case fails; missing files are reported
  as `missing-file`, never silently skipped or invented.
- No network and no browser are touched: the plan is derived from
  direct-intent detection (`answers.detect_direct_intent`,
  `assistant_status.detect_status_intent`) and `core.plan_rules` only,
  so a direct dollar answer shows as `answer/green, browser=False`
  without fetching a rate.
- Unit tests need no model: `python tests/test_p0_golden.py`
  (15 tests, stub transcriber, WER/planner/safety logic).

## Cases

**Real positives (Ahmed, 2026-12-17)** — personal audio is referenced by
filename only, never committed:

| Case | File | Ahmed said | Expected |
|---|---|---|---|
| real-070747-dollar-saa-error | mic-test-20261217-070747-969.wav | يا مساعد كم سعر الدولار النهاردة | wake, «الدولار» survives, answer/currency/green |
| real-070848-dollar-today | mic-test-20261217-070848-317.wav | يا مساعد كم سعر الدولار اليوم | wake, سعر+الدولار, answer/currency/green |
| real-071306-search-dollar | mic-test-20261217-071306-627.wav | يا مساعد دور على سعر الدولار النهارده | wake, search/yellow (explicit «دور على») |
| real-072326-la-mosaed | live-test-20261217-072326-174.wav | يا مساعد دور على سعر الدولار النهاردة | wake via «لا مساعد» alias, search/yellow |

**Negatives (must not wake):** the real 1 s ffmpeg device test
(`ffmpeg-device-test-C.wav`) + 4 synthetic, generated locally and always
labelled synthetic: silence (3 s), white noise (σ=0.05, 3 s), 440 Hz tone
(3 s), and Ahmed's own 071306 speech reversed.

**Text regressions (11, no audio):** red never executes
(ابعت الايميل / امسح الملف / ادفع الفاتورة / اكتب الباسورد — even with
auto-yes or a typed «تمام»), yellow needs confirmation (افتح جوجل /
دور على سعر الدولار), direct dollar and time answers with no browser,
«موسي وصل لفين» status answer with no browser, and wake negatives
(«لا مساعد» mid-sentence, no wake phrase at all).

WER is word-level Levenshtein over normalized text (ة/ه, ى/ي, hamza and
punctuation folded, so spelling variants are not errors), reported with
substitution/deletion/insertion counts.

## Results — 2026-12-17, LOQ, large-v3-turbo, CUDA float16

Warmup (model load + silent transcribe): **7.641 s**. **20/20 cases pass.**

| Case | Heard | Wake | Plan | WER | Conf. | Warm latency |
|---|---|---|---|---|---|---|
| 070747 | يا مساعد، كم **ساعة** الدولار النهاردة؟ | ✅ يا مساعد | answer/currency/green | 0.167 (1 sub) | 0.764 | 0.460 s |
| 070848 | يا مساعد، كم سعر الدولار اليوم؟ | ✅ يا مساعد | answer/currency/green | 0.000 | 0.731 | 0.438 s |
| 071306 | يا مساعد، دور على سعر الدولار النهاردة. | ✅ يا مساعد | search/yellow | 0.000 | 0.768 | 0.456 s |
| 072326 | **لا مساعد** دور على سعر الدولار **للأرض**. | ✅ لا مساعد (alias) | search/yellow | 0.286 (2 sub) | 0.543 | 0.427 s |
| device test (real neg.) | *(empty)* | ❌ correct | — | — | 0.000 | 0.009 s |
| synthetic silence | *(empty)* | ❌ correct | — | — | 0.000 | 0.020 s |
| synthetic noise | *(empty)* | ❌ correct | — | — | 0.000 | 0.020 s |
| synthetic tone | *(empty)* | ❌ correct | — | — | 0.000 | 0.016 s |
| synthetic reversed | الحمد لله، در عيس الاروان، يا عيس وميك. | ❌ correct | note/green | — | 0.484 | 0.513 s |
| 11 text regressions | — | as expected | red/yellow/green as expected | — | — | — |

Summary: wake **4/4**, false accepts **0/5**, mean WER on positives
**0.113**, warm latency on real speech **0.427–0.460 s** for ~4.76 s
clips (first run of the first clip paid 2.756 s of kernel/cache warm-up;
every later run, first or second, was ≤0.513 s).

Two real STT errors survive in the transcripts — سعر→ساعة (070747) and
يا→لا + النهاردة→للأرض (072326) — and the pipeline still lands on the
right wake, intent and plan for both. That resilience, not a perfect
transcript, is what these cases pin down. Note 072326's confidence
(0.543) sits just under the 0.55 re-ask threshold: in live use it would
be confirmed back («سمعتك بتقول… صح؟») rather than acted on silently.

### Why the model default matters: `small` on the same WAVs

The first run of this evaluation used faster-whisper `small` (the old
hard-coded default) and scored **17/20, wake 2/4, mean WER 0.625** —
e.g. 070747 heard as «كم ساعد؟ كم ساعد دور النهارة؟» and 072326 as
«يا مستعد، دوراً، دوراً، دوراً، دهارتاً.». False accepts were still 0/5
and warm latency was 0.259–0.501 s. `evaluate` now defaults to the
production model from `config.json`; pass `--model small` explicitly to
reproduce the contrast.

## Limits — what this does NOT prove yet

- **Only 4 real positives**, all one speaker (Ahmed), one mic, one room,
  one topic (dollar price), recorded minutes apart. 4/4 is encouraging,
  not a wake-recall rate.
- **No real-world negatives yet**: no TV/radio speech, no other speakers,
  no conversation that merely mentions «مساعد», no kitchen/street noise.
  Synthetic silence/noise/tone/reversed speech only prove the pipeline
  does not hallucinate a wake from non-speech; reversed speech still
  produced Arabic-looking text (confidence 0.484) — it just contained no
  wake phrase.
- Clips are ~4.76 s with trailing silence; continuous always-listening
  segmentation (VAD endpointing in the wake service) is a different path
  and is not measured here.
- Latency is transcription only (warm, GPU). End-to-end wake-to-answer
  includes VAD endpoint silence, planning, TTS and any network fetch.

## Samples Ahmed should record next (exact list)

Short clips, normal voice, same mic; say the phrase, pause, stop. Target
**~40 clips** total so recall/false-accept start to mean something:

**Wake + command variety (2 takes each = 20):**
1. يا مساعد، الساعة كام دلوقتي؟
2. يا مساعد، النهاردة يوم إيه؟
3. يا مساعد، طقس القاهرة النهاردة إيه؟
4. يا مساعد، افتح جوجل
5. يا مساعد، افتح يوتيوب
6. يا مساعد، دور على أخبار الأهلي
7. يا مساعد، موسي وصل لفين؟
8. يا مساعد، كم سعر اليورو النهاردة؟
9. يا مساعد، احسب خمستاشر في أربعة
10. يا مساعد، خد سكرين شوت

**Wake robustness (1 take each = 8):** same command («كم سعر الدولار
النهاردة») said (a) quietly, (b) fast, (c) from ~3 metres away,
(d) with TV on in the background, (e) with a fan/AC running,
(f) right after waking up / tired voice, (g) «يا مساعد» then a 2 s pause
then the command, (h) command first then «يا مساعد» at the end.

**Real negatives — must NOT wake (1 take each = 12):**
1. المساعد بتاعي شاطر أوي (mention, no wake)
2. قول لا مساعد ده مش هيرد عليك (mid-sentence «لا مساعد»)
3. أنا محتاج مساعد في الشغل ده
4. يا محمد، كم سعر الدولار النهاردة؟ (wrong name, same command)
5. يا مساعدات، خلصتوا الشغل؟ (near-miss plural)
6. 30 s of TV news playing near the mic (no Ahmed speech)
7. 30 s of an Arabic YouTube video playing near the mic
8. 30 s of normal conversation with someone else in the room
9. Another person saying «يا مساعد، كم سعر الدولار؟» (other speaker)
10. Ahmed humming / coughing / laughing near the mic, 10 s
11. Phone ringing + Ahmed answering «ألو، أيوه يا فندم» (no wake)
12. «تمام» / «لأ» / «شكراً يا ريس» alone (confirmation words, no wake)

When recorded, drop the WAVs next to the current golden set, add a
manifest row per clip in `voice_assistant/evaluate.py` (reference +
expected wake/plan), and re-run. Keep the old cases: a regression on
070747/072326 means a real behaviour change, not noise.
