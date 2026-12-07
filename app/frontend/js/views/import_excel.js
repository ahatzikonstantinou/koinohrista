/* Εισαγωγή & Εξαγωγή δεδομένων — Vanilla JS ES module */

async function postFile(file, dryRun) {
  const form = new FormData();
  form.append('file', file, file.name);
  form.append('dry_run', dryRun ? 'true' : 'false');

  const response = await fetch('/api/import/excel', { method: 'POST', body: form });
  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try {
      const body = await response.json();
      message = body.detail || body.message || message;
    } catch (_) {
      try { message = (await response.text()) || message; } catch (_) {}
    }
    throw new Error(message);
  }
  return response.status === 204 ? null : response.json();
}

function escapeText(value) {
  const element = document.createElement('span');
  element.textContent = String(value ?? '');
  return element.innerHTML;
}

function renderValue(value) {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'boolean') return value ? 'Ναι' : 'Όχι';
  if (typeof value === 'object') return `<pre style="white-space:pre-wrap;margin:0">${escapeText(JSON.stringify(value, null, 2))}</pre>`;
  return escapeText(value);
}

function renderResults(container, result, dryRun) {
  container.replaceChildren();

  const summary = document.createElement('div');
  summary.className = 'panel';
  summary.innerHTML = `<h2>${dryRun ? 'Αποτέλεσμα προεπισκόπησης (Dry Run)' : 'Αποτέλεσμα εισαγωγής'}</h2>`;

  if (!result || typeof result !== 'object') {
    summary.append(Object.assign(document.createElement('p'), { textContent: 'Η εισαγωγή ολοκληρώθηκε.' }));
    container.append(summary);
    return;
  }

  const preferredKeys = ['success', 'dry_run', 'preview', 'mode', 'filename', 'sheets', 'total_rows', 'inserted', 'updated', 'skipped', 'created', 'errors', 'warnings'];
  const keys = [...preferredKeys.filter(key => key in result), ...Object.keys(result).filter(key => !preferredKeys.includes(key))];
  const summaryTable = document.createElement('table');
  summaryTable.className = 'responsive-table';
  summaryTable.innerHTML = '<thead><tr><th>Στοιχείο</th><th>Αποτέλεσμα</th></tr></thead><tbody></tbody>';
  keys.forEach((key) => {
    const value = result[key];
    if (Array.isArray(value) || (value && typeof value === 'object')) return;
    const tr = document.createElement('tr');
    const label = document.createElement('td'); label.dataset.label = 'Στοιχείο'; label.textContent = key;
    const resultCell = document.createElement('td'); resultCell.dataset.label = 'Αποτέλεσμα'; resultCell.innerHTML = renderValue(value);
    tr.append(label, resultCell); summaryTable.tBodies[0].append(tr);
  });
  summary.append(summaryTable);
  container.append(summary);

  ['sheets', 'rows', 'details', 'errors', 'warnings', 'created', 'updated', 'skipped'].forEach((key) => {
    const value = result[key];
    if (!Array.isArray(value) || value.length === 0) return;

    const section = document.createElement('section');
    section.className = 'panel';
    section.innerHTML = `<h2>${key === 'errors' ? 'Σφάλματα' : key === 'warnings' ? 'Προειδοποιήσεις' : key}</h2>`;

    if (typeof value[0] !== 'object') {
      const list = document.createElement('ul');
      value.forEach(item => { const li = document.createElement('li'); li.textContent = String(item); list.append(li); });
      section.append(list);
    } else {
      const columns = [...new Set(value.flatMap(item => Object.keys(item || {})))];
      const table = document.createElement('table');
      table.className = 'responsive-table';
      table.innerHTML = `<thead><tr>${columns.map(column => `<th>${escapeText(column)}</th>`).join('')}</tr></thead><tbody></tbody>`;
      value.forEach(item => {
        const tr = document.createElement('tr');
        columns.forEach(column => {
          const td = document.createElement('td'); td.dataset.label = column; td.innerHTML = renderValue(item?.[column]); tr.append(td);
        });
        table.tBodies[0].append(tr);
      });
      section.append(table);
    }
    container.append(section);
  });
}

export async function initImportExcel(container = document.querySelector('#mainContent, main')) {
  if (!container) return;

  container.replaceChildren();
  const header = document.createElement('header');
  header.className = 'page-header';
  header.innerHTML = '<div><h1>Εισαγωγή / Εξαγωγή Δεδομένων</h1><span class="period-label" data-period-label></span></div>';

  const exportPanel = document.createElement('section');
  exportPanel.className = 'panel';
  exportPanel.innerHTML = `
    <h2>Εξαγωγή & Αντίγραφο Ασφαλείας (Backup)</h2>
    <p data-i18n-html="export_desc">Κατεβάστε όλα τα δεδομένα σε αρχείο <strong>.xlsx</strong> (έτοιμο για επανεισαγωγή ανά πάσα στιγμή) ή πλήρες αντίγραφο της βάσης δεδομένων <strong>.db</strong>.</p>
    <div class="actions" style="display:flex; gap:10px; flex-wrap:wrap; margin-top:10px;">
      <a href="/api/export/excel" class="button primary" download>⬇ Εξαγωγή σε Excel (.xlsx)</a>
      <a href="/api/export/db" class="button secondary" download>⬇ Backup Βάσης SQLite (.db)</a>
    </div>
  `;

  const panel = document.createElement('section');
  panel.className = 'panel';
  panel.innerHTML = '<h2>Εισαγωγή από Excel / Spreadsheet</h2><p data-i18n-html="import_desc">Επιλέξτε αρχείο <strong>.xlsx</strong>, <strong>.ods</strong> ή <strong>.xls</strong>. <em>Προσοχή: η κανονική εισαγωγή αντικαθιστά τα υπάρχοντα δεδομένα (κρατώντας αυτόματο .bak).</em></p>';

  const form = document.createElement('form');
  const fileLabel = document.createElement('label');
  fileLabel.style.display = 'grid'; fileLabel.style.gap = '6px'; fileLabel.textContent = 'Αρχείο';
  const fileInput = document.createElement('input');
  fileInput.type = 'file'; fileInput.accept = '.xlsx,.ods,.xls,application/vnd.ms-excel,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/vnd.oasis.opendocument.spreadsheet';
  fileInput.required = true;
  fileLabel.append(fileInput);

  const modeFieldset = document.createElement('fieldset');
  modeFieldset.style.border = '0'; modeFieldset.style.padding = '10px 0';
  modeFieldset.innerHTML = '<legend>Τρόπος εκτέλεσης</legend>';
  const previewLabel = document.createElement('label'); previewLabel.style.marginRight = '16px';
  const previewRadio = document.createElement('input'); previewRadio.type = 'radio'; previewRadio.name = 'import-mode'; previewRadio.value = 'preview'; previewRadio.checked = true;
  previewLabel.append(previewRadio, document.createTextNode(' Προεπισκόπηση (Dry Run)'));
  const importLabel = document.createElement('label');
  const importRadio = document.createElement('input'); importRadio.type = 'radio'; importRadio.name = 'import-mode'; importRadio.value = 'import';
  importLabel.append(importRadio, document.createTextNode(' Κανονική Εισαγωγή'));
  modeFieldset.append(previewLabel, importLabel);

  const actions = document.createElement('div'); actions.className = 'actions';
  const submit = document.createElement('button'); submit.type = 'submit'; submit.className = 'button'; submit.textContent = 'Έναρξη προεπισκόπησης';
  actions.append(submit);

  const status = document.createElement('p'); status.className = 'empty'; status.setAttribute('role', 'status');
  const results = document.createElement('div');
  form.append(fileLabel, modeFieldset, actions);
  panel.append(form, status);
  container.append(header, exportPanel, panel, results);

  function updateButton() { submit.textContent = previewRadio.checked ? 'Έναρξη προεπισκόπησης' : 'Έναρξη εισαγωγής'; }
  previewRadio.addEventListener('change', updateButton);
  importRadio.addEventListener('change', updateButton);

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!fileInput.files?.[0]) { status.textContent = 'Επιλέξτε αρχείο για εισαγωγή.'; return; }

    submit.disabled = true;
    status.textContent = 'Ανάλυση αρχείου…';
    results.replaceChildren();
    try {
      const dryRun = previewRadio.checked;
      const result = await postFile(fileInput.files[0], dryRun);
      if (!dryRun) window.refreshHeaderKpis?.(true);
      renderResults(results, result, dryRun);
      status.textContent = dryRun ? 'Η προεπισκόπηση ολοκληρώθηκε.' : 'Η εισαγωγή ολοκληρώθηκε.';
    } catch (error) {
      status.textContent = `Αποτυχία: ${error.message}`;
    } finally {
      submit.disabled = false;
    }
  });
}

export default initImportExcel;
