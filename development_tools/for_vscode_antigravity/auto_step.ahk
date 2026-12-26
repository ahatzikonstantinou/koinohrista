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

hwnd := 0
if WinExist("ahk_exe Antigravity.exe") {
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

Sleep(300)
Send("^+l") ; New Chat
Sleep(800)

Send("^/") ; Open Model Selector
Sleep(450)

modelDownCount := 3 ; Hydrogen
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

; Open Effort submenu
Send("{Right}")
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

; Confirm Model + Effort selection
Send("{Enter}")
Sleep(300)

; Send("{Escape}")
; Sleep(300)

 Loop 2 {
	Send("+{Tab}")
	Sleep(250)
 }

; Paste command WITH a trailing space so the skills dropdown closes automatically
savedClip := A_Clipboard
A_Clipboard := ""
A_Clipboard := chatCommand . " "
ClipWait(1)
Send("^v")
Sleep(250)

; Dismiss any remaining popup and submit
;Send("{Escape}")
;Sleep(250)
Send("{Enter}")

Sleep(200)
A_Clipboard := savedClip
ExitApp(0)
