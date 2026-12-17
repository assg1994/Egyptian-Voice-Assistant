# Assistant icon — Beta3 el AI robot

The assistant icon is the approved yellow «بتاع الـ AI» broke-robot logo,
cropped to the robot head so it stays recognizable at 16/32px tray size.
Original artwork and colors; no recolor or redesign.

- `bta3-el-ai-icon.ico` — multi-size Windows icon (16/24/32/48/64/128/256),
  used by the tray icon, desktop/Startup shortcuts, and confirm dialog.
- `bta3-el-ai-icon-<size>.png` — PNG per size; `beta3-robot.png` (256)
  is shown inside the confirm dialog / status pill.
- Regenerate with `python scripts/make-icon.py <robot-cutout.png> [logo.png]`.

Note: binary assets are deployed on the LOQ under
`D:\muse-tools\va-test\assets\` and each app copy's `assets\` folder.
