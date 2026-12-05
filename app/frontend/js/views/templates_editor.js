const PLACEHOLDERS = [
  '{{owner_name}}', '{{salutation_accusative}}', '{{issue_date}}',
  '{{monthly_rent}}', '{{rent_paid_amount}}', '{{rent_paid_amount_clean}}', '{{currency_name}}',
  '{{rent_paid_amount_words}}', '{{rent_payment_purpose}}', '{{rent_prev_line}}',
  '{{rent_balance_line}}', '{{apartment_name}}', '{{building_name}}',
  '{{building_city}}', '{{rent_period_text}}', '{{signature_html}}',
  '{{utilities_summary}}', '{{utilities_payment_status}}', '{{utilities_next_balance_line}}',
  '{{utilities_bills_table}}', '{{oil_payments_table}}', '{{oil_settlement_table}}',
  '{{utilities_section}}', '{{oil_notice_block}}','{{rent_current_label}}',
  '{{rent_reference_code}}', '{{notice_reference_code}}', '{{notice_ref_block}}'
];

async function request(url, options = {}) {
  const response = await fetch(url, options);
  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try { message = (await response.json()).detail || message; } catch (_) {}
    throw new Error(message);
  }
  if (response.status === 204) return null;
  const contentType = response.headers.get('content-type') || '';
  return contentType.includes('application/json') ? response.json() : response;
}

function period() {
  const s = window.appState || window.AppState || {};
  return { year: Number(s.year || new Date().getFullYear()), month: Number(s.month || new Date().getMonth() + 1) };
}

function addStyles() {
  if (document.querySelector('#templates-editor-styles')) return;
  const style = document.createElement('style');
  style.id = 'templates-editor-styles';
  style.textContent = `
    .template-editor-layout{display:grid;grid-template-columns:minmax(300px,1fr) minmax(320px,1fr);gap:16px}
    .template-editor-layout textarea{width:100%;min-height:480px;resize:vertical;font-family:Consolas,"Courier New",monospace;font-size:.82rem;line-height:1.45;padding:12px;border:1px solid var(--border);border-radius:8px}
    .template-chip-bar{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}
    .template-chip{min-height:30px;border:1px solid var(--border);border-radius:999px;padding:4px 9px;background:#eef5f4;color:var(--primary);cursor:pointer;font-size:.76rem}
    .template-preview{width:100%;min-height:540px;border:1px solid var(--border);border-radius:8px;background:#fff}
    .template-toolbar{display:flex;flex-wrap:wrap;align-items:end;gap:10px;margin-bottom:12px}
    .template-toolbar label{display:grid;gap:5px;min-width:190px}.template-toolbar select{min-height:40px;border:1px solid var(--border);border-radius:8px;padding:6px 10px}
    .template-status{min-height:22px;color:var(--muted);font-size:.86rem}
    @media(max-width:900px){.template-editor-layout{grid-template-columns:1fr}}
  `;
  document.head.append(style);
}

export async function initTemplatesEditor(container = document.querySelector('#mainContent, main')) {
  if (!container) return;
  addStyles();

  container.innerHTML = `
    <header class="page-header">
      <div><h1>Σχεδιαστής Εντύπων (HTML)</h1><span class="period-label" data-period-label></span></div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button type="button" id="tpl-export-file" class="btn btn-secondary">Αποθήκευση σε Αρχείο (.html)</button>
        <button type="button" id="tpl-import-file" class="btn btn-secondary">Φόρτωση από Αρχείο (.html)</button>
        <input type="file" id="tpl-file-input" accept=".html,.htm,text/html" hidden>
      </div>
    </header>
    <section class="panel">
      <div class="template-toolbar">
        <label>Τύπος εγγράφου
          <select id="tpl-type">
            <option value="receipt">Απόδειξη Είσπραξης</option>
            <option value="notice">Ειδοποίηση Κοινοχρήστων</option>
          </select>
        </label>
        <label>Διαμέρισμα προεπισκόπησης (με πραγματικά στοιχεία περιόδου)
          <select id="tpl-apt"></select>
        </label>
        <button type="button" id="tpl-refresh-preview" class="btn btn-secondary">Ανανέωση Προεπισκόπησης</button>
        <div style="display:flex;gap:6px;align-items:center">
          <button type="button" id="tpl-sig-upload" class="btn btn-secondary">Ανέβασμα Υπογραφής</button>
          <button type="button" id="tpl-sig-delete" class="btn btn-danger" hidden>Διαγραφή Υπογραφής</button>
          <input type="file" id="tpl-sig-input" accept="image/png,image/jpeg,image/webp" hidden>
        </div>
      </div>
      <div id="tpl-chips" class="template-chip-bar" aria-label="Προσθήκη placeholder"></div>
      <div class="template-editor-layout">
        <article class="card">
          <h2 style="margin-top:0">Κώδικας HTML</h2>
          <p class="template-status">Κάντε κλικ σε ένα placeholder για εισαγωγή στον κέρσορα.</p>
          <textarea id="tpl-editor" spellcheck="false"></textarea>
        </article>
        <article class="card">
          <h2 style="margin-top:0">Ζωντανή Προεπισκόπηση</h2>
          <p class="template-status">Αποδίδεται με τα πραγματικά δεδομένα του επιλεγμένου διαμερίσματος &amp; μήνα.</p>
          <iframe id="tpl-preview" class="template-preview" title="Προεπισκόπηση εντύπου"></iframe>
        </article>
      </div>
      <div class="actions" style="margin-top:14px;display:flex;gap:10px;flex-wrap:wrap">
        <button type="button" id="tpl-save" class="btn">Αποθήκευση στη Βάση</button>
        <button type="button" id="tpl-reset" class="btn btn-secondary">Επαναφορά Προεπιλογής (Σχέδιο Excel)</button>
        <button type="button" id="tpl-pdf" class="btn btn-secondary">Άνοιγμα PDF</button>
      </div>
      <p id="tpl-status" class="template-status" role="status"></p>
    </section>`;

  const typeSelect = container.querySelector('#tpl-type');
  const aptSelect = container.querySelector('#tpl-apt');
  const chipBar = container.querySelector('#tpl-chips');
  const editor = container.querySelector('#tpl-editor');
  const preview = container.querySelector('#tpl-preview');
  const status = container.querySelector('#tpl-status');
  const fileInput = container.querySelector('#tpl-file-input');
  let previewUrl = null;

  PLACEHOLDERS.forEach((ph) => {
    const chip = document.createElement('button');
    chip.type = 'button'; chip.className = 'template-chip'; chip.textContent = ph;
    chip.addEventListener('click', () => {
      const start = editor.selectionStart ?? editor.value.length;
      const end = editor.selectionEnd ?? start;
      editor.setRangeText(ph, start, end, 'end');
      editor.focus();
    });
    chipBar.append(chip);
  });

  const [buildings, apartments] = await Promise.all([request('/api/buildings'), request('/api/apartments')]);
  const bMap = Object.fromEntries(buildings.map((b) => [b.id, b.name]));
  apartments.forEach((a) => aptSelect.add(new Option(`${bMap[a.building_id] || ''} — ${a.name}`, String(a.id))));
  const savedType = sessionStorage.getItem('tpl_selected_type');
  if (savedType && [...typeSelect.options].some((o) => o.value === savedType)) {
    typeSelect.value = savedType;
  }
  const savedApt = sessionStorage.getItem('tpl_selected_apt');
  if (savedApt && [...aptSelect.options].some((o) => o.value === savedApt)) {
    aptSelect.value = savedApt;
  }

  async function renderLivePdfPreview(openNewTab = false) {
    const p = period();
    status.textContent = 'Δημιουργία προεπισκόπησης…';
    const payload = JSON.stringify({
      template_body: editor.value,
      context: { apartment_id: Number(aptSelect.value), year: p.year, month: p.month },
    });
    try {
      if (!openNewTab) {
        const res = await fetch(`/api/templates/${typeSelect.value}/preview-html`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: payload,
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        preview.srcdoc = await res.text();
        status.textContent = 'Η ζωντανή προεπισκόπηση ενημερώθηκε.';
        return;
      }
      const res = await fetch(`/api/templates/${typeSelect.value}/preview`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: payload,
      });
      if (res.ok) {
        const blob = await res.blob();
        if (previewUrl) URL.revokeObjectURL(previewUrl);
        previewUrl = URL.createObjectURL(blob);
        window.open(previewUrl, '_blank', 'noopener');
        status.textContent = 'Το PDF άνοιξε σε νέο παράθυρο.';
      } else {
        const htmlRes = await fetch(`/api/templates/${typeSelect.value}/preview-html`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: payload,
        });
        const win = window.open('', '_blank');
        if (win) { win.document.write(await htmlRes.text()); win.document.close(); }
        status.textContent = 'Άνοιξε εκτυπώσιμη προεπισκόπηση (Ctrl+P για αποθήκευση PDF).';
      }
    } catch (err) { status.textContent = `Σφάλμα προεπισκόπησης: ${err.message}`; }
  }


  async function loadTemplate() {
    status.textContent = 'Φόρτωση προτύπου…';
    const tpl = await request(`/api/templates/${typeSelect.value}`);
    editor.value = tpl.template_body || '';
    await renderLivePdfPreview(false);
  }

  typeSelect.addEventListener('change', () => {
    sessionStorage.setItem('tpl_selected_type', typeSelect.value);
    loadTemplate();
  });
  aptSelect.addEventListener('change', () => {
    sessionStorage.setItem('tpl_selected_apt', aptSelect.value);
    renderLivePdfPreview(false);
  });

  container.querySelector('#tpl-refresh-preview').addEventListener('click', () => renderLivePdfPreview(false));
  container.querySelector('#tpl-pdf').addEventListener('click', () => renderLivePdfPreview(true));

  container.querySelector('#tpl-export-file').addEventListener('click', () => {
    const blob = new Blob([editor.value], { type: 'text/html;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `template_${typeSelect.value}.html`;
    a.click();
    URL.revokeObjectURL(a.href);
    status.textContent = `Το αρχείο template_${typeSelect.value}.html αποθηκεύτηκε.`;
  });

  container.querySelector('#tpl-import-file').addEventListener('click', () => fileInput.click());
  fileInput.addEventListener('change', async () => {
    const file = fileInput.files?.[0];
    if (!file) return;
    editor.value = await file.text();
    fileInput.value = '';
    await renderLivePdfPreview(false);
    status.textContent = `Φορτώθηκε το αρχείο ${file.name}. Πατήστε «Αποθήκευση στη Βάση» για να εφαρμοστεί μόνιμα.`;
  });

  container.querySelector('#tpl-save').addEventListener('click', async () => {
    await request(`/api/templates/${typeSelect.value}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ template_body: editor.value }),
    });
    await renderLivePdfPreview(false);
    status.textContent = 'Το πρότυπο αποθηκεύτηκε στη βάση.';
  });

  container.querySelector('#tpl-reset').addEventListener('click', async () => {
    if (!confirm('Να επανέλθει το πρότυπο στο προεπιλεγμένο σχέδιο Excel (με καμπύλες γωνίες);')) return;
    const tpl = await request(`/api/templates/${typeSelect.value}/reset`, { method: 'POST' });
    editor.value = tpl.template_body || '';
    await renderLivePdfPreview(false);
    status.textContent = 'Έγινε επαναφορά του προεπιλεγμένου προτύπου.';
  });

  const sigInput = container.querySelector('#tpl-sig-input');
  const sigDelBtn = container.querySelector('#tpl-sig-delete');

  async function refreshSigStatus() {
    const st = await request('/api/templates/signature/status').catch(() => ({ exists: false }));
    sigDelBtn.hidden = !st.exists;
  }

  container.querySelector('#tpl-sig-upload').addEventListener('click', () => sigInput.click());
  sigInput.addEventListener('change', async () => {
    const file = sigInput.files?.[0];
    if (!file) return;
    const fd = new FormData();
    fd.append('file', file);
    const res = await fetch('/api/templates/signature', { method: 'POST', body: fd });
    sigInput.value = '';
    if (!res.ok) { status.textContent = 'Σφάλμα ανεβάσματος υπογραφής.'; return; }
    await refreshSigStatus();
    await renderLivePdfPreview(false);
    status.textContent = 'Η εικόνα υπογραφής αποθηκεύτηκε και εμφανίζεται κάτω από το ΕΛΑΒΕ Ο.';
  });

  sigDelBtn.addEventListener('click', async () => {
    if (!confirm('Να διαγραφεί η αποθηκευμένη υπογραφή;')) return;
    await fetch('/api/templates/signature', { method: 'DELETE' });
    await refreshSigStatus();
    await renderLivePdfPreview(false);
    status.textContent = 'Η υπογραφή διαγράφηκε.';
  });

  await refreshSigStatus();

  await loadTemplate();
}
export default initTemplatesEditor;

document.addEventListener('periodChanged', () => {
  if (!location.hash.startsWith('#/schediasths')) return;
  document.querySelector('#tpl-refresh-preview')?.click();
});
