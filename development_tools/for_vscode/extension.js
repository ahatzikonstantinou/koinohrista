const vscode = require('vscode');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFile } = require('child_process');

const AHK_EXE = path.join(process.env.LOCALAPPDATA, 'Programs', 'AutoHotkey', 'v2', 'AutoHotkey64.exe');

let isRunning = false;
let cleanupSent = false;
let lastCompletedCount = -1;
let debounceTimer = null;
let autoAcceptTimer = null;
let statusBarItem = null;
let selectedTarget = null;

function activate(context) {
    statusBarItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
    statusBarItem.command = 'progressAutopilot.start';
    statusBarItem.text = '$(play) Autopilot: Idle';
    statusBarItem.tooltip = 'Click to Start/Resume PROGRESS.md Autopilot';
    statusBarItem.show();
    context.subscriptions.push(statusBarItem);

    context.subscriptions.push(
        vscode.commands.registerCommand('progressAutopilot.assignModels', async () => {
            const progressPath = findProgressFile();
            if (!progressPath) {
                vscode.window.showErrorMessage('PROGRESS.md not found in workspace.');
                return;
            }

            const target = selectedTarget || await promptTargetEnvironment();
            if (!target) return;

            const models = await discoverAvailableModels(target);
            const efforts = 'Low, Medium, High, Extra High';
            const cmd = `/choose-model-effort available_models="${models.join(', ')}" efforts="${efforts}"`;

            vscode.window.showInformationMessage(`[${target.toUpperCase()}] Discovered models: ${models.join(', ')}`);
            runAhk('CURRENT', 'High', cmd, target);
        }),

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

            if (!selectedTarget) {
                const target = await promptTargetEnvironment();
                if (!target) return;
                selectedTarget = target;
            }

            isRunning = true;
            cleanupSent = false;
            lastCompletedCount = countCompletedSteps(fs.readFileSync(progressPath, 'utf8'));
            statusBarItem.text = `$(sync~spin) Autopilot (${selectedTarget}): Running`;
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

async function promptTargetEnvironment() {
    const choice = await vscode.window.showQuickPick(
        [
            {
                label: '$(rocket) Antigravity',
                description: 'Εκτέλεση στο chat του Antigravity (εντολές /step)',
                target: 'antigravity'
            },
            {
                label: '$(terminal) Codex',
                description: 'Εκτέλεση στο secondary sidebar του Codex (εντολές $step)',
                target: 'codex'
            }
        ],
        {
            placeHolder: 'Επίλεξε πού θέλεις να τρέξει το PROGRESS Autopilot',
            ignoreFocusOut: true
        }
    );

    return choice ? choice.target : null;
}

async function discoverAvailableModels(target) {
    const found = new Set();
    const isAntigravity = target === 'antigravity';

    try {
        if (vscode.lm && typeof vscode.lm.selectChatModels === 'function') {
            const chatModels = await vscode.lm.selectChatModels();
            for (const m of chatModels) {
                if (m.name) found.add(m.name.trim());
                else if (m.id) found.add(m.id.trim());
            }
        }
    } catch (_) { }

    if (!isAntigravity) {
        try {
            const codexDir = path.join(os.homedir(), '.codex');
            const configToml = path.join(codexDir, 'config.toml');
            if (fs.existsSync(configToml)) {
                const raw = fs.readFileSync(configToml, 'utf8');
                const modelMatch = raw.match(/^\s*model\s*=\s*"([^"]+)"/m);
                if (modelMatch) found.add(modelMatch[1].trim());
            }
            const cacheJson = path.join(codexDir, 'models_cache.json');
            if (fs.existsSync(cacheJson)) {
                const parsed = JSON.parse(fs.readFileSync(cacheJson, 'utf8'));
                const list = Array.isArray(parsed) ? parsed : (parsed.models || []);
                for (const item of list) {
                    if (typeof item === 'string') found.add(item);
                    else if (item?.id || item?.name) found.add(item.name || item.id);
                }
            }
        } catch (_) { }
    }

    if (found.size === 0) {
        if (isAntigravity) {
            return ['Gemini 4 Hydrogen', 'Gemini 4 Neon', 'Gemini 4 Carbon'];
        }
        return [
            'GPT-6.3 Astra',
            'GPT-6.2 Astra',
            'GPT-6.2 Sol',
            'GPT-6.1 Terra',
            'GPT-6.1 Sol',
            'GPT-6 Astra',
            'GPT-6 Sol',
            'GPT-6 Luna',
            'GPT-5.6 Luna'
        ];
    }

    return Array.from(found);
}

function startAutoAcceptLoop() {
    if (autoAcceptTimer) clearInterval(autoAcceptTimer);
    autoAcceptTimer = setInterval(async () => {
        if (!isRunning) return;
        try {
            await vscode.commands.executeCommand('antigravity.acceptAllChanges');
        } catch (_) { }
    }, 3000);
}

function stopAutopilot(statusText, message) {
    isRunning = false;
    selectedTarget = null;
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
            const block = lines.slice(i, i + 16).join('\n');
            const modelMatch = block.match(/Model:\s*([^(|\]]+)\(([^)]+)\)/i);
            if (modelMatch) {
                return {
                    stepNumber,
                    model: modelMatch[1].trim(),
                    effort: modelMatch[2].trim()
                };
            }
            return {
                stepNumber,
                model: 'CURRENT',
                effort: 'Medium'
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
        statusBarItem.text = `$(sync~spin) Autopilot (${selectedTarget}): Βήμα ${nextStep.stepNumber} (${nextStep.model} - ${nextStep.effort})`;
        vscode.window.showInformationMessage(`[${selectedTarget.toUpperCase()}] Starting Βήμα ${nextStep.stepNumber}: ${nextStep.model} (${nextStep.effort})`);
        runAhk(nextStep.model, nextStep.effort, `/step ${nextStep.stepNumber}`, selectedTarget);
    } else if (!cleanupSent) {
        cleanupSent = true;
        statusBarItem.text = `$(sync~spin) Autopilot (${selectedTarget}): /clean-progress`;
        vscode.window.showInformationMessage('All steps checked! Running /clean-progress...');
        runAhk('CURRENT', 'Low', '/clean-progress', selectedTarget);

        setTimeout(() => {
            stopAutopilot('$(check) Autopilot: Done!', 'All PROGRESS.md steps & /clean-progress completed!');
        }, 15000);
    }
}

function runAhk(model, effort, command, target) {
    const folders = vscode.workspace.workspaceFolders;
    if (!folders || folders.length === 0) return;

    const ahkScript = path.join(folders[0].uri.fsPath, 'development_tools', 'for_vscode', 'auto_step.ahk');
    execFile(AHK_EXE, [ahkScript, model, effort, command, target || 'antigravity'], (err) => {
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