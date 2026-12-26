const vscode = require('vscode');
const fs = require('fs');
const path = require('path');
const { execFile } = require('child_process');

const AHK_EXE = path.join(process.env.LOCALAPPDATA, 'Programs', 'AutoHotkey', 'v2', 'AutoHotkey64.exe');
const AHK_SCRIPT = 'C:\\Users\\antonis\\OneDrive\\Projects\\koinohrista\\development_tools\\for_vscode\\auto_step.ahk';

let isRunning = false;
let cleanupSent = false;
let lastCompletedCount = -1;
let debounceTimer = null;
let autoAcceptTimer = null;
let statusBarItem = null;

function activate(context) {
    statusBarItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
    statusBarItem.command = 'progressAutopilot.start';
    statusBarItem.text = '$(play) Autopilot: Idle';
    statusBarItem.tooltip = 'Click to Start/Resume PROGRESS.md Autopilot';
    statusBarItem.show();
    context.subscriptions.push(statusBarItem);

    context.subscriptions.push(
        vscode.commands.registerCommand('progressAutopilot.start', async () => {
            if (isRunning) {
                vscode.window.showInformationMessage('PROGRESS Autopilot is already running.');
                return;
            }
            const progressPath = findProgressFile();
            if (!progressPath) {
                vscode.window.showErrorMessage('PROGRESS.md not found in workspace.');
                return;
            }
            isRunning = true;
            cleanupSent = false;
            lastCompletedCount = countCompletedSteps(fs.readFileSync(progressPath, 'utf8'));
            statusBarItem.text = '$(sync~spin) Autopilot: Running';
            statusBarItem.command = 'progressAutopilot.stop';

            startAutoAcceptLoop();
            await triggerNextStep(progressPath);
        }),

        vscode.commands.registerCommand('progressAutopilot.stop', () => {
            stopAutopilot('$(play) Autopilot: Stopped', 'PROGRESS Autopilot Stopped.');
        })
    );

    const watcher = vscode.workspace.createFileSystemWatcher('**/PROGRESS.md');
    watcher.onDidChange((uri) => {
        if (!isRunning) return;
        if (debounceTimer) clearTimeout(debounceTimer);

        debounceTimer = setTimeout(async () => {
            if (!isRunning) return;
            try {
                const content = fs.readFileSync(uri.fsPath, 'utf8');
                const currentCompleted = countCompletedSteps(content);

                if (currentCompleted > lastCompletedCount) {
                    lastCompletedCount = currentCompleted;
                    await triggerNextStep(uri.fsPath);
                }
            } catch (err) {
                console.error('Autopilot watcher error:', err);
            }
        }, 5000);
    });

    context.subscriptions.push(watcher);
}

function startAutoAcceptLoop() {
    if (autoAcceptTimer) clearInterval(autoAcceptTimer);
    autoAcceptTimer = setInterval(async () => {
        if (!isRunning) return;
        try {
            await vscode.commands.executeCommand('antigravity.acceptAllChanges');
        } catch (_) {}
    }, 3000);
}

function stopAutopilot(statusText, message) {
    isRunning = false;
    if (debounceTimer) clearTimeout(debounceTimer);
    if (autoAcceptTimer) clearInterval(autoAcceptTimer);
    statusBarItem.text = statusText;
    statusBarItem.command = 'progressAutopilot.start';
    if (message) vscode.window.showInformationMessage(message);
}

function findProgressFile() {
    const folders = vscode.workspace.workspaceFolders;
    if (!folders || folders.length === 0) return null;
    const candidate = path.join(folders[0].uri.fsPath, 'PROGRESS.md');
    return fs.existsSync(candidate) ? candidate : null;
}

function countCompletedSteps(content) {
    const matches = content.match(/\[x\]\s*\**\s*Βήμα\s+\d+/gim);
    return matches ? matches.length : 0;
}

function parseNextStep(content) {
    const lines = content.split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
        const stepMatch = lines[i].match(/\[\s\]\s*\**\s*Βήμα\s+(\d+)/i);
        if (stepMatch) {
            const stepNumber = stepMatch[1].trim();
            // Search this line and up to 15 following lines for Model: <Name> (<Effort>)
            const block = lines.slice(i, i + 16).join('\n');
            const modelMatch = block.match(/Model:\s*([^(|\]]+)\(([^)]+)\)/i);
            if (modelMatch) {
                return {
                    stepNumber,
                    model: modelMatch[1].trim(),
                    effort: modelMatch[2].trim()
                };
            }
            // Fallback if Model tag is missing on a step
            return {
                stepNumber,
                model: 'Gemini 4 Hydrogen',
                effort: 'High'
            };
        }
    }
    return null;
}

async function triggerNextStep(progressPath) {
    if (!isRunning) return;

    const content = fs.readFileSync(progressPath, 'utf8');
    const nextStep = parseNextStep(content);

    if (nextStep) {
        statusBarItem.text = `$(sync~spin) Autopilot: Βήμα ${nextStep.stepNumber} (${nextStep.model} - ${nextStep.effort})`;
        vscode.window.showInformationMessage(`Autopilot starting Βήμα ${nextStep.stepNumber}: ${nextStep.model} (${nextStep.effort})`);
        runAhk(nextStep.model, nextStep.effort, '/step');
    } else if (!cleanupSent) {
        cleanupSent = true;
        statusBarItem.text = '$(sync~spin) Autopilot: /clean-progress';
        vscode.window.showInformationMessage('All steps checked! Running /clean-progress...');
        runAhk('Gemini 4 Hydrogen', 'Low', '/clean-progress');

        setTimeout(() => {
            stopAutopilot('$(check) Autopilot: Done!', 'All PROGRESS.md steps & /clean-progress completed!');
        }, 15000);
    }
}

function runAhk(model, effort, command) {
    const folders = vscode.workspace.workspaceFolders;
    if (!folders || folders.length === 0) return;

    const ahkScript = path.join(folders[0].uri.fsPath, 'development_tools', 'for_vscode', 'auto_step.ahk');
    execFile(AHK_EXE, [ahkScript, model, effort, command], (err) => {
        if (err) {
            stopAutopilot('$(error) Autopilot: Error', `AHK Error: ${err.message}`);
        }
    });
}


function deactivate() {
    if (debounceTimer) clearTimeout(debounceTimer);
    if (autoAcceptTimer) clearInterval(autoAcceptTimer);
}

module.exports = { activate, deactivate };