const vscode = require('vscode');
const fs = require('fs');
const path = require('path');

let isRunning = false;
let cleanupSent = false;
let lastCompletedCount = -1;
let debounceTimer = null;
let statusBarItem = null;

function activate(context) {
    statusBarItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
    statusBarItem.command = 'copilotAutopilot.start';
    statusBarItem.text = '$(play) Copilot Autopilot: Idle';
    statusBarItem.tooltip = 'Click to Start/Resume PROGRESS.md Copilot Autopilot';
    statusBarItem.show();
    context.subscriptions.push(statusBarItem);

    context.subscriptions.push(
        vscode.commands.registerCommand('copilotAutopilot.start', async () => {
            if (isRunning) {
                vscode.window.showInformationMessage('Copilot Autopilot is already running.');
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
            statusBarItem.text = '$(sync~spin) Copilot Autopilot: Running';
            statusBarItem.command = 'copilotAutopilot.stop';

            await triggerNextStep(progressPath);
        }),

        vscode.commands.registerCommand('copilotAutopilot.stop', () => {
            stopAutopilot('$(play) Copilot Autopilot: Stopped', 'Copilot Autopilot Stopped.');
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
                console.error('Copilot Autopilot watcher error:', err);
            }
        }, 5000);
    });

    context.subscriptions.push(watcher);
}

function stopAutopilot(statusText, message) {
    isRunning = false;
    if (debounceTimer) clearTimeout(debounceTimer);
    statusBarItem.text = statusText;
    statusBarItem.command = 'copilotAutopilot.start';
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

function parseNextStepNumber(content) {
    const lines = content.split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
        const stepMatch = lines[i].match(/\[\s\]\s*\**\s*Βήμα\s+(\d+)/i);
        if (stepMatch) {
            return stepMatch[1].trim();
        }
    }
    return null;
}

async function triggerNextStep(progressPath) {
    if (!isRunning) return;

    const content = fs.readFileSync(progressPath, 'utf8');
    const stepNumber = parseNextStepNumber(content);

    if (stepNumber) {
        statusBarItem.text = `$(sync~spin) Copilot: Βήμα ${stepNumber}`;
        await sendToCopilotChat('/step');
    } else if (!cleanupSent) {
        cleanupSent = true;
        statusBarItem.text = '$(sync~spin) Copilot: /clean-progress';
        await sendToCopilotChat('/clean-progress');

        setTimeout(() => {
            stopAutopilot('$(check) Copilot Autopilot: Done!', 'All PROGRESS.md steps & /clean-progress completed!');
        }, 15000);
    }
}

async function sendToCopilotChat(queryText) {
    // Ανοίγει νέο καθαρό Copilot Chat session και στέλνει αυτόματα την εντολή
    await vscode.commands.executeCommand('workbench.action.chat.newChat');
    await new Promise((resolve) => setTimeout(resolve, 400));
    await vscode.commands.executeCommand('workbench.action.chat.open', {
        query: queryText,
        isPartialQuery: false
    });
}

function deactivate() {
    if (debounceTimer) clearTimeout(debounceTimer);
}

module.exports = { activate, deactivate };
