# Screen-aware desktop control

Ahmed, 2026-12-17: «عاوزه يشوف انا شايف ايه و ينفذ التعليمات جوا
البرنامج يعني هقوله اكتب لميوز / موسي كذا يكتب», plus the override
«يبعت بالامر ابعت او ارسل».

## Commands

- «يا مساعد، شوف انا شايف ايه» / «ايه اللي قدامي» — describes the
  foreground window by voice + bubble: app, title, focused control,
  visible texts and buttons.
- «اكتب لميوز كذا» / «اكتب لموسي كذا» / «اكتب كذا» — dictation.
  Preview is spoken and shown in the bubble; after «تمام» the text is
  typed into the named app window (focused first) or the focused
  field, via clipboard paste (reliable Arabic; old clipboard restored).
- «ابعت» / «ارسل» — sends the dictated message (UIA send button, else
  Enter). Only the bare command, only after a dictation preview in
  the last 10 minutes; otherwise the assistant asks first. It never
  auto-sends. «ابعت ايميل لاحمد» is not a bare send and stays
  red/manual, as do pay/delete/password.
- «دوس على زر كذا», «نزل لتحت» / «اطلع لفوق», «حدد الكل», «انسخ»,
  «الصق», «تراجع», «احفظ» — in-app control via UIA + physical keys.
  Clicking حذف/ادفع stays red/manual.

## How it sees (privacy)

Local only, nothing uploaded: Windows UI Automation accessibility
tree + screenshot OCR with Windows.Media.Ocr (Arabic + English).
No local vision model is installed (Ollama has a text model only);
if one is added later it can enrich the description behind the same
command, still on-device.

Implementation: `voice_assistant/screen_control.py` +
`scripts/screen-control.ps1` (ASCII; Arabic travels in a JSON spec).
Verified on the LOQ 2026-12-17: Arabic dictation into Notepad with
readback verification, send = Enter newline, second dictation,
select-all/copy readback exact, and a screen description of the
foreground window. The Muse window was located but not typed into
during the live chat test.
