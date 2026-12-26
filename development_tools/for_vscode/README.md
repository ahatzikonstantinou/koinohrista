# PROGRESS.md Autopilot

An automated sequential step runner for **VS Code (Codex)** and **Antigravity** that executes `PROGRESS.md` plans end-to-end with fresh context and optimal model/effort selection per step.

## Features

- **Dual IDE Support (Codex & Antigravity):** Automatically detects whether it is running inside **VS Code (`Code.exe`)** or **Antigravity (`Antigravity.exe`)** and applies the corresponding UI automation sequence (`auto_step.ahk`).
- **Auto-Model Discovery & Value-for-Tokens Assignment:** Discovers available models in the active environment and invokes `/choose-model-effort` to assign the most cost-effective sufficient `Model (Effort)` pair to every `- [ ] Βήμα X` based on its difficulty level.
- **1-Click Execution:** Start, pause, or stop automated step execution directly from the bottom-left status bar (`Autopilot: Idle` / `Autopilot: Running`).
- **Fresh Context Per Step:** Automatically opens a clean conversation (`Ctrl+Alt+N` in Codex, `Ctrl+Shift+L` in Antigravity) before each step so previous context never pollutes subsequent tasks.
- **Dynamic Model & Thinking Effort Selection:** Parses `- [ ] Βήμα X ... [Model: <Name> (<Effort>)]` from `PROGRESS.md` and configures both the model (all 9 GPT-5.6/6.x Codex models or Gemini 4 Antigravity models) and thinking effort (`Low`, `Medium`, `High`, `Extra High`) via AutoHotkey v2.
- **Live `PROGRESS.md` File Watcher:** Monitors `PROGRESS.md` for newly checked `- [x]` items (with a 5-second debounce) and automatically triggers the next pending step.
- **Auto-Accept & Automatic Cleanup:** Periodically approves edits in Antigravity (`antigravity.acceptAllChanges`) and automatically runs `/clean-progress` once all checklist items are completed.

## Requirements

- **AutoHotkey v2** installed at `%LOCALAPPDATA%\Programs\AutoHotkey\v2\AutoHotkey64.exe`
- **Helper Script** located at `development_tools\for_vscode\auto_step.ahk` inside the workspace
- **Skills Installed:** `create-plan`, `choose-model-effort`, and `step` inside `.agents/skills/`
- **Unattended Execution Permissions:**
  - **Codex (VS Code):** Set approval mode to **Full Auto / Agent** so file edits and terminal commands run without manual prompts.
  - **Antigravity:** Set permissions to **Turbo** mode during unattended runs.

## Workflow & Usage

1. **Create a Generic Plan:** Run `/discuss` and `/create-plan` to populate `PROGRESS.md` with atomic steps tagged with `[Δυσκολία: Low | Medium | Medium-High | High | Very High]`.
2. **Assign Models & Efforts (Required First):** Open the Command Palette (`Ctrl+Shift+P`) and run **`PROGRESS Autopilot: Choose Models & Efforts`** (or run `/choose-model-effort` manually). Wait until every `- [ ] Βήμα X` in `PROGRESS.md` has a `[Model: <Name> (<Effort>)]` tag.
3. **Start Autopilot:** Click **`▶ Autopilot: Idle`** in the bottom-left status bar (or run **`PROGRESS Autopilot: Start / Resume`** from the Command Palette).
4. **Stop Anytime:** Click **`Autopilot: Running`** in the status bar (or run **`PROGRESS Autopilot: Stop`**) to halt execution.
