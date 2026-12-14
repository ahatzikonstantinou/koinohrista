#Requires AutoHotkey v2.0
#SingleInstance Force
SendMode("Event")
SetKeyDelay(70, 50)

; Βρίσκει αυτόματα το PROGRESS.md (2 φακέλους πάνω)
projectDir := ResolvePath(A_ScriptDir . "\..\..")
progressPath := projectDir . "\PROGRESS.md"

if !FileExist(progressPath) {
    MsgBox("Δεν βρέθηκε το PROGRESS.md στη διαδρομή:`n" . progressPath, "Autopilot Error", 16)
    ExitApp(1)
}

global lastCompletedCount := CountCompletedSteps(FileRead(progressPath, "UTF-8"))
global lastModTime := FileGetTime(progressPath, "M")
global cleanupSent := false

TrayTip("Autopilot Ξεκίνησε", "Ολοκληρωμένα βήματα: " . lastCompletedCount . "`nΠάτα Ctrl+Alt+Q για τερματισμό.", 1)

; Εκκίνηση πρώτου βήματος αμέσως
TriggerNextStep()

; Έλεγχος κάθε 5 δευτερόλεπτα για αλλαγές στο PROGRESS.md
SetTimer(WatchProgressFile, 5000)

; Συντόμευση Ctrl+Alt+Q για άμεση διακοπή του Autopilot
^!q:: {
    TrayTip("Autopilot", "Το Autopilot σταμάτησε.", 1)
    Sleep(1000)
    ExitApp(0)
}

WatchProgressFile() {
    global progressPath, lastCompletedCount, lastModTime
    if !FileExist(progressPath)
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
    global progressPath, cleanupSent
    content := FileRead(progressPath, "UTF-8")
    nextStep := ParseNextStep(content)

    if IsObject(nextStep) {
        TrayTip("Autopilot: Βήμα " . nextStep.stepNumber, nextStep.model . " (" . nextStep.effort . ")", 1)
        SendCommandToAntigravity(nextStep.model, nextStep.effort, "/step")
    } else if (!cleanupSent) {
        cleanupSent := true
        TrayTip("Autopilot", "Όλα τα βήματα ολοκληρώθηκαν! Εκτέλεση /clean-progress...", 1)
        SendCommandToAntigravity("Gemini 4 Hydrogen", "Low", "/clean-progress")
        Sleep(15000)
        TrayTip("Autopilot", "Ολοκληρώθηκε πλήρως!", 1)
        Sleep(2000)
        ExitApp(0)
    }
}

SendCommandToAntigravity(modelName, effortLevel, chatCommand) {
    if WinExist("ahk_exe Antigravity.exe") {
        WinActivate("ahk_exe Antigravity.exe")
        hwnd := WinWaitActive("ahk_exe Antigravity.exe", , 3)
        SwitchToEnglish(hwnd)
    } else {
        MsgBox("Το Antigravity Desktop app δεν βρέθηκε ανοιχτό!", "Autopilot Error", 16)
        ExitApp(2)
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

; Γυρίζει το ενεργό παράθυρο στα Αγγλικά (EN-US: 0x0409)
SwitchToEnglish(hwnd) {
    if !hwnd
        return
    PostMessage(0x0050, 0, 0x0409, , "ahk_id " . hwnd) ; WM_INPUTLANGCHANGEREQUEST
    Sleep(150)
}

ResolvePath(relPath) {
    buf := Buffer(260 * 2)
    DllCall("GetFullPathNameW", "Str", relPath, "UInt", 260, "Ptr", buf, "Ptr", 0)
    return StrGet(buf)
}
