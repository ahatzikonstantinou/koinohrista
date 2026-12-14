#Requires AutoHotkey v2.0
#SingleInstance Force
SendMode("Event")
SetKeyDelay(70, 50)

; Automatically locates PROGRESS.md (2 folders up)
projectDir := ResolvePath(A_ScriptDir . "\..\..")
progressPath := projectDir . "\PROGRESS.md"

if !FileExist(progressPath) {
    MsgBox("PROGRESS.md was not found at:`n" . progressPath, "Autopilot Error", 16)
    ExitApp(1)
}

; --- Global State ---
global isRunning := false
global cleanupSent := false
global lastCompletedCount := 0
global lastModTime := ""
global guiVisible := false
global currentIsLight := IsSystemLightTheme()

; --- Create Floating UI Widget (Borderless & Rounded Corners) ---
global myGui := Gui("+AlwaysOnTop -Caption -Border +ToolWindow")
myGui.MarginX := 0
myGui.MarginY := 0

; Enable Windows 11 rounded corners (33 = DWMWA_WINDOW_CORNER_PREFERENCE, 3 = DWMWCP_ROUNDSMALL, 2 = DWMWCP_ROUND)
DllCall("dwmapi\DwmSetWindowAttribute", "Ptr", myGui.Hwnd, "Int", 33, "Int*", 2, "Int", 4)
; Prevent Windows 11 from drawing a 1px DWM border around the borderless GUI
DllCall("dwmapi\DwmSetWindowAttribute", "Ptr", myGui.Hwnd, "Int", 34, "Int*", 0xFFFFFFFE, "Int", 4)

; Borderless clickable Text controls (+0x200 = SS_CENTERIMAGE for vertical centering)
global statusBtn := myGui.Add("Text", "x0 y0 w305 h33 +0x200 Center", "▶ Autopilot: Idle (Κλικ για Start)")
statusBtn.OnEvent("Click", ToggleAutopilot)

global closeBtn := myGui.Add("Text", "x300 y0 w32 h33 +0x200 Center", "✕")
closeBtn.OnEvent("Click", (*) => ExitApp(0))

ApplySystemTheme(currentIsLight)

; Check window position & system theme changes every 250ms
SetTimer(SyncWidgetWithAntigravity, 250)

; Shortcut Ctrl+Alt+Q to completely close the widget
^!q::ExitApp(0)

; --- Detect Windows Light/Dark Mode ---
IsSystemLightTheme() {
    try {
        return RegRead("HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize", "AppsUseLightTheme") = 1
    } catch {
        return false
    }
}

; --- Apply Borderless System Theme & Modern Sans-Serif Font ---
ApplySystemTheme(isLight) {
    global myGui, statusBtn, closeBtn

    bgColor := isLight ? "EBEBEB" : "2a2a2a"
    txtColor := isLight ? "3A3A3A" : "e8e8e8"

    myGui.BackColor := bgColor
    statusBtn.Opt("Background" . bgColor)
    closeBtn.Opt("Background" . bgColor)

    ; Use modern UI font at fractional s11.5 (right between s11 and s12)
    fontName := "Segoe UI Variable Text"
    statusBtn.SetFont("s11.5 Norm c" . txtColor, fontName)
    closeBtn.SetFont("s10 Norm c" . txtColor, fontName)
}

; --- Sync Visibility, Position & Live Theme Changes ---
SyncWidgetWithAntigravity() {
    global myGui, guiVisible, currentIsLight

    newIsLight := IsSystemLightTheme()
    if (newIsLight != currentIsLight) {
        currentIsLight := newIsLight
        ApplySystemTheme(currentIsLight)
    }

    if WinActive("ahk_exe Antigravity.exe") || WinActive("ahk_id " . myGui.Hwnd) {
        if WinExist("ahk_exe Antigravity.exe") {
            WinGetPos(&winX, &winY, &winW, &winH, "ahk_exe Antigravity.exe")
            targetX := winX + winW - 750
            targetY := winY + 8

            if (!guiVisible) {
                myGui.Show("x" . targetX . " y" . targetY . " w337 h35 NoActivate")
                guiVisible := true
            } else {
                myGui.Move(targetX, targetY)
            }
        }
    } else {
        if (guiVisible) {
            myGui.Hide()
            guiVisible := false
        }
    }
}

; --- Start / Stop Button Logic ---
ToggleAutopilot(*) {
    global isRunning, cleanupSent, lastCompletedCount, lastModTime, progressPath

    if (isRunning) {
        isRunning := false
        SetTimer(WatchProgressFile, 0)
        UpdateButton("⏸ Autopilot: Stopped (Κλικ για Resume)")
        return
    }

    if !WinExist("ahk_exe Antigravity.exe") {
        MsgBox("Άνοιξε πρώτα το Antigravity Desktop app!", "Autopilot", 48)
        return
    }

    isRunning := true
    cleanupSent := false
    lastCompletedCount := CountCompletedSteps(FileRead(progressPath, "UTF-8"))
    lastModTime := FileGetTime(progressPath, "M")

    UpdateButton("⏳ Autopilot: Έλεγχος...")
    SetTimer(WatchProgressFile, 5000)
    TriggerNextStep()
}

UpdateButton(text) {
    global statusBtn
    statusBtn.Text := text
}

WatchProgressFile() {
    global isRunning, progressPath, lastCompletedCount, lastModTime
    if (!isRunning || !FileExist(progressPath))
        return

    currentModTime := FileGetTime(progressPath, "M")
    if (currentModTime != lastModTime) {
        lastModTime := currentModTime
        Sleep(1000)
        content := FileRead(progressPath, "UTF-8")
        currentCompleted := CountCompletedSteps(content)

        if (currentCompleted > lastCompletedCount) {
            lastCompletedCount := currentCompleted
            TriggerNextStep()
        }
    }
}

CountCompletedSteps(content) {
    count := 0
    pos := 1
    while (pos := RegExMatch(content, "im)\[x\]\s*\**\s*Βήμα\s+\d+", &match, pos)) {
        count++
        pos += match.Len
    }
    return count
}

ParseNextStep(content) {
    lines := StrSplit(content, "`n", "`r")
    Loop lines.Length {
        i := A_Index
        if RegExMatch(lines[i], "i)\[\s\]\s*\**\s*Βήμα\s+(\d+)", &stepMatch) {
            stepNumber := Trim(stepMatch[1])
            block := ""
            maxLine := Min(lines.Length, i + 15)
            j := i
            while (j <= maxLine) {
                block .= lines[j] . "`n"
                j++
            }
            if RegExMatch(block, "i)Model:\s*([^(|\]]+)\(([^)]+)\)", &modelMatch) {
                return { stepNumber: stepNumber, model: Trim(modelMatch[1]), effort: Trim(modelMatch[2]) }
            }
            return { stepNumber: stepNumber, model: "Gemini 4 Hydrogen", effort: "High" }
        }
    }
    return ""
}

TriggerNextStep() {
    global isRunning, progressPath, cleanupSent
    if (!isRunning)
        return

    content := FileRead(progressPath, "UTF-8")
    nextStep := ParseNextStep(content)

    if IsObject(nextStep) {
        shortModel := StrReplace(nextStep.model, "Gemini 4 ", "")
        UpdateButton("🔄 Βήμα " . nextStep.stepNumber . " (" . shortModel . " - " . nextStep.effort . ")")
        SendCommandToAntigravity(nextStep.model, nextStep.effort, "/step")
    } else if (!cleanupSent) {
        cleanupSent := true
        UpdateButton("🧹 Εκτέλεση /clean-progress...")
        SendCommandToAntigravity("Gemini 4 Hydrogen", "Low", "/clean-progress")
        Sleep(15000)
        isRunning := false
        SetTimer(WatchProgressFile, 0)
        UpdateButton("✅ Autopilot: Done! (Κλικ για Restart)")
    }
}

SendCommandToAntigravity(modelName, effortLevel, chatCommand) {
    if WinExist("ahk_exe Antigravity.exe") {
        WinActivate("ahk_exe Antigravity.exe")
        hwnd := WinWaitActive("ahk_exe Antigravity.exe", , 3)
        SwitchToEnglish(hwnd)
    } else {
        isRunning := false
        SetTimer(WatchProgressFile, 0)
        UpdateButton("❌ Δεν βρέθηκε το Antigravity")
        return
    }

    Sleep(300)
    Send("{Ctrl down}{Shift down}l{Shift up}{Ctrl up}") ; New Chat
    Sleep(700)

    Send("^/") ; Model Selector
    Sleep(400)

    modelDownCount := 3 ; Hydrogen
    if InStr(modelName, "Neon")
        modelDownCount := 1
    else if InStr(modelName, "Carbon")
        modelDownCount := 2

    Loop modelDownCount {
        Send("{Down}")
        Sleep(120)
    }
    Sleep(300)

    Send("{Right}") ; Effort submenu
    Sleep(350)

    effortDownCount := 0 ; Low
    if InStr(effortLevel, "Medium")
        effortDownCount := 1
    else if InStr(effortLevel, "Extra") || InStr(effortLevel, "Xhigh")
        effortDownCount := 3
    else if InStr(effortLevel, "High")
        effortDownCount := 2

    Loop effortDownCount {
        Send("{Down}")
        Sleep(120)
    }
    Sleep(250)

    Send("{Enter}")
    Sleep(400)

    savedClip := A_Clipboard
    A_Clipboard := chatCommand
    ClipWait(1)
    Send("^v")
    Sleep(900)

    Send("{Escape}")
    Sleep(200)
    Send("{Enter}")

    Sleep(200)
    A_Clipboard := savedClip
}

SwitchToEnglish(hwnd) {
    if !hwnd
        return
    PostMessage(0x0050, 0, 0x0409, , "ahk_id " . hwnd)
    Sleep(150)
}

ResolvePath(relPath) {
    buf := Buffer(260 * 2)
    DllCall("GetFullPathNameW", "Str", relPath, "UInt", 260, "Ptr", buf, "Ptr", 0)
    return StrGet(buf)
}
