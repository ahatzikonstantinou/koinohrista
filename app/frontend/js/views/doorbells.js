async function api(url, options) {
  const r = await fetch(url, options);
  if (!r.ok) {
    let msg = await r.text();
    try { const j = JSON.parse(msg); if (j.detail) msg = j.detail; } catch (_) {}
    throw new Error(msg || `HTTP ${r.status}`);
  }
  return r.status === 204 ? null : r.json();
}

function period(detail = {}) {
  return {
    year: Number(detail.year ?? window.appState?.year ?? new Date().getFullYear()),
    month: Number(detail.month ?? window.appState?.month ?? new Date().getMonth() + 1),
  };
}

function escapeHtml(s) {
  return String(s ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
}

function addDoorbellStyles() {
  if (document.querySelector('#doorbells-excel-styles')) return;
  const s = document.createElement('style');
  s.id = 'doorbells-excel-styles';
  s.textContent = `
    .db-controls { display:grid; grid-template-columns:repeat(auto-fit, minmax(160px, 1fr)); gap:12px 16px; align-items:end; margin-bottom:14px; }
    .db-controls label { display:flex; flex-direction:column; gap:4px; font-size:0.85rem; }
    .db-controls input[type="number"], .db-controls select { width:100%; box-sizing:border-box; }
    .db-chk-wrap { flex-direction:row !important; align-items:center !important; gap:8px !important; padding-bottom:6px; cursor:pointer; }
    .db-table { border-collapse:collapse; width:100%; font-size:0.85rem; }
    .db-table th, .db-table td { border:1px solid #cbd5e1; padding:6px 8px; vertical-align:middle; }
    .db-table thead th { background:#2a6099; color:#fff; font-weight:600; }
    .db-readonly { background:#e2e8f0; color:#1e293b; }
    .db-style-cell { display:flex; gap:6px; align-items:center; white-space:nowrap; }
    .db-style-cell select { width:125px; padding:4px 6px; font-size:0.82rem; }
    .db-style-cell input[type="number"] { width:62px; padding:4px 6px; font-size:0.82rem; }
    .db-preview-box { background:#fff; padding:16px; border:1px solid #cbd5e1; border-radius:8px; margin-top:16px; overflow-x:auto; }
    .db-sheet { display:flex; flex-wrap:wrap; gap:0; }
    .db-label-cell { box-sizing:border-box; border:1px solid #111; background:#fff; color:#000; display:flex; align-items:center; justify-content:center; text-align:center; line-height:1.22; padding:1mm 1.5mm; overflow:hidden; }
    @media print {
      body * { visibility: hidden !important; }
      #db-print-area, #db-print-area * { visibility: visible !important; }
      #db-print-area { position: fixed; left: 10mm; top: 10mm; border: none !important; padding: 0 !important; }
    }
  `;
  document.head.append(s);
}

export async function initDoorbells(container = document.querySelector('#mainContent, main'), detail = {}) {
  if (!container) return;
  addDoorbellStyles();

  const buildings = await api('/api/buildings');
  let selectedBuildingId = buildings[0]?.id || 1;
  let widthMm = Number(localStorage.getItem('db_width_mm') || 58);
  let heightMm = Number(localStorage.getItem('db_height_mm') || 22);
  let defFont = localStorage.getItem('db_font_family') || 'DejaVu Sans';
  let defPt = Number(localStorage.getItem('db_font_pt') || 9);
  let defBold = localStorage.getItem('db_font_bold') === '1';
  let includeEmpty = localStorage.getItem('db_include_empty') === '1';
  const perLabelStyles = JSON.parse(localStorage.getItem('db_per_label_styles') || '{}');

  const fonts = ['DejaVu Sans', 'Arial', 'Calibri', 'Liberation Sans', 'Times New Roman', 'Georgia', 'Verdana'];

  container.innerHTML = `
    <section class="page doorbells-page">
      <div class="page-header">
        <div><p class="eyebrow">Έντυπα</p><h1>Ετικέτες Κουδουνιών</h1><span class="period-label" data-period-label></span></div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" id="db-print-html" class="btn btn-secondary">Εκτύπωση Browser (HTML)</button>
          <button type="button" id="db-print-pdf" class="btn">Εκτύπωση Ετικετών PDF</button>
        </div>
      </div>

      <div class="card db-controls">
        <label>Κτήριο<select id="db-building">${buildings.map((b) => `<option value="${b.id}">${b.name}</option>`).join('')}</select></label>
        <label>Πλάτος (mm)<input id="db-w" type="number" min="20" max="180" step="0.5" value="${widthMm}"></label>
        <label>Ύψος (mm)<input id="db-h" type="number" min="10" max="120" step="0.5" value="${heightMm}"></label>
        <label>Προεπιλ. Γραμματοσειρά<select id="db-ff">${fonts.map((f) => `<option value="${f}" ${f === defFont ? 'selected' : ''}>${f}</option>`).join('')}</select></label>
        <label>Προεπιλ. Μέγεθος (pt)<input id="db-f" type="number" min="5" max="24" step="0.5" value="${defPt}"></label>
        <label>Προεπιλ. Στυλ<select id="db-bold"><option value="0" ${!defBold ? 'selected' : ''}>Κανονικά</option><option value="1" ${defBold ? 'selected' : ''}>Bold</option></select></label>
        <label class="db-chk-wrap"><input id="db-empty" type="checkbox" ${includeEmpty ? 'checked' : ''}> Και κενές (κλειστά)</label>
      </div>

      <div style="overflow-x:auto">
        <table class="responsive-table db-table" id="db-table">
          <thead><tr>
            <th style="width:74px;text-align:center"><label style="cursor:pointer;display:inline-flex;align-items:center;gap:4px;margin:0"><input type="checkbox" id="db-check-all" checked> Εκτύπωση</label></th>
            <th>Όνομα</th><th>Επιπλέον όνομα</th><th>Συνολικό όνομα</th><th>Όροφος</th>
            <th>Μορφοποίηση Ετικέτας (Font / pt / Bold)</th><th>Ετικέτα κουδουνιού</th>
          </tr></thead>
          <tbody></tbody>
        </table>
      </div>

      <div class="db-preview-box">
        <h3 style="margin-top:0">Προεπισκόπηση Εκτύπωσης (${widthMm}mm × ${heightMm}mm)</h3>
        <div id="db-print-area"><div id="db-sheet" class="db-sheet"></div></div>
      </div>
    </section>`;

  let rowsCache = [];
  const savedExcluded = JSON.parse(localStorage.getItem('db_excluded_ids') || 'null');
  const excludedIds = new Set(Array.isArray(savedExcluded) ? savedExcluded.map(Number) : []);
  const hasSavedPref = Array.isArray(savedExcluded);

  function saveState() {
    localStorage.setItem('db_excluded_ids', JSON.stringify([...excludedIds]));
    localStorage.setItem('db_per_label_styles', JSON.stringify(perLabelStyles));
  }

  function isRowSelected(r) {
    if (excludedIds.has(Number(r.id))) return false;
    if (!hasSavedPref && /γκαρ[αά]ζ|garage|αποθ[ηή]κ/i.test(r.apartment_name || '')) {
      excludedIds.add(Number(r.id)); saveState(); return false;
    }
    return true;
  }

  function getRowStyle(id) {
    const custom = perLabelStyles[String(id)] || {};
    return {
      font_family: custom.font_family ?? defFont,
      font_pt: custom.font_pt ?? defPt,
      font_bold: custom.font_bold ?? defBold,
    };
  }

  function renderPreviewOnly() {
    widthMm = Number(container.querySelector('#db-w').value || 58);
    heightMm = Number(container.querySelector('#db-h').value || 22);
    defFont = container.querySelector('#db-ff').value || 'DejaVu Sans';
    defPt = Number(container.querySelector('#db-f').value || 9);
    defBold = container.querySelector('#db-bold').value === '1';
    includeEmpty = container.querySelector('#db-empty').checked;
    localStorage.setItem('db_width_mm', String(widthMm)); localStorage.setItem('db_height_mm', String(heightMm));
    localStorage.setItem('db_font_family', defFont); localStorage.setItem('db_font_pt', String(defPt));
    localStorage.setItem('db_font_bold', defBold ? '1' : '0'); localStorage.setItem('db_include_empty', includeEmpty ? '1' : '0');

    rowsCache.forEach((r) => {
      const st = getRowStyle(r.id);
      const td = container.querySelector(`.db-label-preview-cell[data-id="${r.id}"]`);
      if (td) { td.style.fontFamily = `'${st.font_family}', sans-serif`; td.style.fontWeight = st.font_bold ? '700' : '400'; td.style.fontSize = `${st.font_pt}pt`; }
    });

    const printable = rowsCache.filter((r) => isRowSelected(r) && (includeEmpty || r.label_text));
    container.querySelector('.db-preview-box h3').textContent = `Προεπισκόπηση Εκτύπωσης (${widthMm}mm × ${heightMm}mm — ${printable.length} ετικέτες)`;
    container.querySelector('#db-sheet').innerHTML = printable.map((r) => {
      const st = getRowStyle(r.id);
      return `<div class="db-label-cell" style="width:${widthMm}mm;height:${heightMm}mm;font-family:'${st.font_family}',sans-serif;font-size:${st.font_pt}pt;font-weight:${st.font_bold ? '700' : '400'};">
        ${escapeHtml(r.label_text).replaceAll('\n', '<br>')}
      </div>`;
    }).join('');
  }

  async function refresh() {
    const p = period(detail);
    rowsCache = await api(`/api/doorbells?building_id=${selectedBuildingId}&year=${p.year}&month=${p.month}`);
    const tbody = container.querySelector('#db-table tbody');
    tbody.innerHTML = rowsCache.map((r) => {
      const checked = isRowSelected(r), st = getRowStyle(r.id);
      return `<tr data-id="${r.id}" style="${checked ? '' : 'opacity:0.55'}">
        <td style="text-align:center"><input type="checkbox" class="db-row-chk" data-id="${r.id}" ${checked ? 'checked' : ''}></td>
        <td class="db-readonly">${escapeHtml(r.primary_name) || '<span class="muted">(Κλειστό)</span>'}</td>
        <td><input type="text" class="db-extra-input" data-id="${r.id}" value="${escapeHtml(r.extra_doorbell_name)}" placeholder="π.χ. 2ο όνομα..."></td>
        <td class="db-readonly">${escapeHtml(r.full_name).replaceAll('\n', '<br>')}</td>
        <td class="db-readonly">${escapeHtml(r.apartment_name)}</td>
        <td><div class="db-style-cell">
          <select class="db-row-ff" data-id="${r.id}">${fonts.map((f) => `<option value="${f}" ${f === st.font_family ? 'selected' : ''}>${f}</option>`).join('')}</select>
          <input type="number" class="db-row-pt" data-id="${r.id}" min="5" max="24" step="0.5" value="${st.font_pt}">
          <label style="display:inline-flex;align-items:center;gap:3px;cursor:pointer;margin:0"><input type="checkbox" class="db-row-bold" data-id="${r.id}" ${st.font_bold ? 'checked' : ''}> <strong>B</strong></label>
        </div></td>
        <td class="db-label-preview-cell" data-id="${r.id}" style="text-align:center">${escapeHtml(r.label_text).replaceAll('\n', '<br>')}</td>
      </tr>`;
    }).join('');

    const allChk = container.querySelector('#db-check-all'), rowChks = [...tbody.querySelectorAll('.db-row-chk')];
    allChk.checked = rowChks.length > 0 && rowChks.every((c) => c.checked);
    allChk.onchange = () => {
      rowChks.forEach((c) => { c.checked = allChk.checked; const id = Number(c.dataset.id); allChk.checked ? excludedIds.delete(id) : excludedIds.add(id); c.closest('tr').style.opacity = allChk.checked ? '1' : '0.55'; });
      saveState(); renderPreviewOnly();
    };
    rowChks.forEach((c) => c.addEventListener('change', () => {
      const id = Number(c.dataset.id); c.checked ? excludedIds.delete(id) : excludedIds.add(id); c.closest('tr').style.opacity = c.checked ? '1' : '0.55';
      allChk.checked = rowChks.every((x) => x.checked); saveState(); renderPreviewOnly();
    }));

    tbody.querySelectorAll('.db-row-ff, .db-row-pt, .db-row-bold').forEach((el) => {
      const handler = () => {
        const id = el.dataset.id, tr = el.closest('tr');
        perLabelStyles[id] = {
          font_family: tr.querySelector('.db-row-ff').value,
          font_pt: Number(tr.querySelector('.db-row-pt').value || defPt),
          font_bold: tr.querySelector('.db-row-bold').checked,
        };
        saveState(); renderPreviewOnly();
      };
      el.addEventListener('input', handler); el.addEventListener('change', handler);
    });

    tbody.querySelectorAll('.db-extra-input').forEach((inp) => inp.addEventListener('change', async () => {
      await api(`/api/doorbells/${inp.dataset.id}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ extra_doorbell_name: inp.value }) });
      await refresh();
    }));
    renderPreviewOnly();
  }

  container.querySelector('#db-building').addEventListener('change', (e) => { selectedBuildingId = Number(e.target.value); refresh(); });
  ['#db-w', '#db-h', '#db-ff', '#db-f', '#db-bold'].forEach((sel) => {
    const syncDefaults = () => {
      defFont = container.querySelector('#db-ff').value; defPt = Number(container.querySelector('#db-f').value || 9); defBold = container.querySelector('#db-bold').value === '1';
      rowsCache.forEach((r) => {
        if (!perLabelStyles[String(r.id)]) {
          const tr = container.querySelector(`#db-table tbody tr[data-id="${r.id}"]`);
          if (tr) { tr.querySelector('.db-row-ff').value = defFont; tr.querySelector('.db-row-pt').value = defPt; tr.querySelector('.db-row-bold').checked = defBold; }
        }
      });
      renderPreviewOnly();
    };
    container.querySelector(sel).addEventListener('input', syncDefaults);
    container.querySelector(sel).addEventListener('change', syncDefaults);
  });
  container.querySelector('#db-empty').addEventListener('change', renderPreviewOnly);
  container.querySelector('#db-print-html').addEventListener('click', () => window.print());
  container.querySelector('#db-print-pdf').addEventListener('click', async () => {
    const items = rowsCache.filter((r) => isRowSelected(r) && (includeEmpty || r.label_text)).map((r) => ({ label_text: r.label_text, ...getRowStyle(r.id) }));
    const res = await fetch('/api/pdf/doorbells', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ width_mm: widthMm, height_mm: heightMm, items }) });
    if (!res.ok) { alert('Αποτυχία δημιουργίας PDF κουδουνιών'); return; }
    window.open(URL.createObjectURL(await res.blob()), '_blank', 'noopener');
  });

  await refresh();
}
export default initDoorbells;
