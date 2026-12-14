# PROGRESS.md Autopilot

An automated sequential step runner for **Antigravity** that executes `PROGRESS.md` plans end-to-end with zero manual intervention.

## Features

- **1-Click Execution:** Start, pause, or resume automated step execution directly from the bottom-left status bar (`Autopilot: Idle` / `Autopilot: Running`).
- **Fresh Context Per Step:** Automatically opens a clean conversation (`Ctrl+Shift+L`) before each step so previous context never pollutes subsequent tasks.
- **Dynamic Model & Thinking Effort Selection:** Parses `- [ ] ÃŽâ€™ÃŽÂ®ÃŽÂ¼ÃŽÂ± X ... [Model: <Name> (<Effort>)]` from `PROGRESS.md` and automatically configures both the model (`Gemini 4 Neon`, `Gemini 4 Carbon`, `Gemini 4 Hydrogen`) and thinking effort (`Low`, `Medium`, `High`, `Extra High`) via AutoHotkey v2.
- **Live `PROGRESS.md` File Watcher:** Monitors `PROGRESS.md` for newly checked `- [x]` items (with a 5-second debounce) and automatically triggers the next pending step.
- **Auto-Accept File Edits:** Periodically runs `antigravity.acceptAllChanges` in the background while active so file modifications are approved seamlessly.
- **Automatic Cleanup:** Automatically invokes `/clean-progress` with `Gemini 4 Hydrogen (Low)` once all checklist items are completed.

## Requirements

- **AutoHotkey v2** installed at `%LOCALAPPDATA%\Programs\AutoHotkey\v2\AutoHotkey64.exe`
- **Helper Script** located at `C:\Users\HaAnt_Admin\OneDrive\Projects\koinohrista\development_tools\auto_step.ahk`
- **Antigravity Permissions:** Set to **Turbo** mode during unattended runs so terminal commands execute without blocking prompts.

## Usage

1. Open a workspace containing a `PROGRESS.md` file.
2. Click **`Ã¢â€“Â¶ Autopilot: Idle`** in the bottom-left status bar (or run `PROGRESS Autopilot: Start / Resume` from the Command Palette).
3. Click **`Autopilot: Running`** in the status bar at any time to stop the automation.