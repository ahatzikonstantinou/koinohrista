#Requires AutoHotkey v2.0
#SingleInstance Force
SendMode("Event")
SetKeyDelay(70, 50)

if (A_Args.Length < 3) {
    ExitApp(1)
}

modelName := Trim(A_Args[1])
effortLevel := Trim(A_Args[2])
chatCommand := Trim(A_Args[3])
targetMode := (A_Args.Length >= 4) ? StrLower(Trim(A_Args[4])) : "antigravity"

isAntigravity := (targetMode = "antigravity")
hwnd := 0

; Ενεργοποίηση παραθύρου (υποστηρίζει Antigravity μέσα στο VS Code αλλά και αυτόνομο Antigravity.exe)
if (isAntigravity && WinExist("ahk_exe Antigravity.exe")) {
    WinActivate("ahk_exe Antigravity.exe")
    hwnd := WinWaitActive("ahk_exe Antigravity.exe", , 3)
} else if WinExist("ahk_exe Code.exe") {
    WinActivate("ahk_exe Code.exe")
    hwnd := WinWaitActive("ahk_exe Code.exe", , 3)
} else {
    ExitApp(2)
}

; Force English (US) keyboard layout
if (hwnd) {
    PostMessage(0x0050, 0, 0x0409, , "ahk_id " . hwnd)
    Sleep(150)
}

; ============================================================================
; BRANCH 1: ANTIGRAVITY (Αυτόνομο ή Extension μέσα στο VS Code)
; ============================================================================
if (isAntigravity) {
    Sleep(300)
    Send("^+l") ; New Chat στο Antigravity
    Sleep(800)

    if (modelName != "CURRENT") {
        Send("^/") ; Open Model Selector
        Sleep(450)

        modelDownCount := 3 ; Hydrogen (default)
        if InStr(modelName, "Neon") {
            modelDownCount := 1
        } else if InStr(modelName, "Carbon") {
            modelDownCount := 2
        }

        Loop modelDownCount {
            Send("{Down}")
            Sleep(120)
        }
        Sleep(300)

        Send("{Right}") ; Open Effort submenu
        Sleep(350)

        effortDownCount := 0 ; Low
        if InStr(effortLevel, "Medium") {
            effortDownCount := 1
        } else if InStr(effortLevel, "Extra") || InStr(effortLevel, "Xhigh") {
            effortDownCount := 3
        } else if InStr(effortLevel, "High") {
            effortDownCount := 2
        }

        Loop effortDownCount {
            Send("{Down}")
            Sleep(120)
        }
        Sleep(250)

        Send("{Enter}")
        Sleep(300)
    }

    Loop 2 {
        Send("+{Tab}")
        Sleep(250)
    }
}
; ============================================================================
; BRANCH 2: CODEX (VS Code Codex Extension)
; ============================================================================
else {
    Send("^+f") ; CTRL+SHIFT+F: Focus in Codex Chat
    Sleep(300)
    Send("^!n") ; CTRL+ALT+N: New Chat
    Sleep(800)

    Send("^+f") ; CTRL+SHIFT+F: Focus in Codex Chat
    Sleep(450)

    ; Open Model Selector via /model slash command
    ; SendText("/model") in Codex plugin sometimes skips letters e.g. "/modl", so use SendEvent instead
    SetKeyDelay(50, 20)
    SendEvent("/model")
    Sleep(500)
    Send("{Enter}")
    Sleep(1000)

    ; Filter directly by model name (ignores previous chat selection)
    SendEvent(modelName)
    Sleep(300)
    Send("{Enter}")
    Sleep(1000)

    ; Τελικό ENTER: επιβεβαιώνει το μοντέλο
    Send("{Enter}")
    Sleep(1000)

    Send("^+m") ; CTRL+SHIFT+M: Focus in Choose Effort
    Sleep(450)

    ; Μηδενισμός Effort τέρμα αριστερά (Low) με 4x Left
    Loop 4 {
        Send("{Left}")
        Sleep(500)
    }
    Sleep(500)

    ; Right arrows για επιλογή Effort (0=Low, 1=Medium, 2=High, 3=Extra High)
    effortRightCount := 0
    if InStr(effortLevel, "Medium") {
        effortRightCount := 1
    } else if InStr(effortLevel, "Extra") || InStr(effortLevel, "Xhigh") {
        effortRightCount := 3
    } else if InStr(effortLevel, "High") {
        effortRightCount := 2
    }

    Loop effortRightCount {
        Send("{Right}")
        Sleep(500)
    }
    Sleep(500)

    Send("{Enter}")
    Sleep(500)

    Send("^+f") ; CTRL+SHIFT+F: Focus in Codex Chat
    Sleep(500)    
}

; ============================================================================
; ΕΠΙΚΟΛΛΗΣΗ ΕΝΤΟΛΗΣ & ΑΠΟΣΤΟΛΗ (Κοινό και για τα δύο)
; ============================================================================
if (!isAntigravity && SubStr(chatCommand, 1, 1) = "/") {
    chatCommand := "$" . SubStr(chatCommand, 2)
}

savedClip := A_Clipboard
A_Clipboard := ""
A_Clipboard := chatCommand . " "
ClipWait(1)
Send("^v")
Sleep(1500)
Send("{Enter}")
Sleep(1500)

A_Clipboard := savedClip
ExitApp(0)