/* Διαχείριση Κτηρίων & Διαμερισμάτων — Vanilla JS ES module */

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Σφάλμα ${res.status}`);
  return data;
}

function addPropertiesStyles() {
  if (document.querySelector('#properties-custom-styles')) return;
  const style = document.createElement('style');
  style.id = 'properties-custom-styles';
  style.textContent = `
    .prop-table { border-collapse: collapse; width: 100%; font-size: 0.9rem; margin-top: 12px; }
    .prop-table th, .prop-table td { border: 1px solid #cbd5e1; padding: 8px 10px; white-space: nowrap; }
    .prop-table thead th { background: #f8fafc; color: #1e293b; font-weight: 600; border-bottom: 2px solid #94a3b8; text-align: left; }
    .prop-table tbody tr:hover td { background: #f1f5f9; }
    .prop-table td.num, .prop-table th.num { text-align: right; font-variant-numeric: tabular-nums; }
    .prop-table td.center, .prop-table th.center { text-align: center; }
    .prop-table tfoot td { background: #f8fafc; font-weight: 700; border-top: 2px solid #94a3b8; }
    .pill-yes { display: inline-block; padding: 2px 9px; border-radius: 999px; background: #dcfce7; color: #166534; font-weight: 600; font-size: 0.82rem; }
    .pill-no { display: inline-block; padding: 2px 9px; border-radius: 999px; background: #e2e8f0; color: #475569; font-weight: 600; font-size: 0.82rem; }
    .prop-check { display: inline-flex; align-items: center; gap: 8px; padding: 8px 10px; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; cursor: pointer; align-self: end; }
    .prop-check input { width: auto; margin: 0; }
    .prop-actions { display: flex; gap: 6px; justify-content: center; }
    .prop-btn-disabled { opacity: 0.45; cursor: not-allowed; }
  `;
  document.head.append(style);
}

function fmtShares(val) {
  return Number(val || 0).toFixed(4);
}

export default async function initProperties(container) {
  addPropertiesStyles();
  let buildings = [];
  let apartments = [];

  async function refresh() {
    [buildings, apartments] = await Promise.all([
      api('/api/buildings'),
      api('/api/apartments'),
    ]);
    render();
  }

  function buildingName(id) {
    return buildings.find(b => b.id === id)?.name || '—';
  }

  function render() {
    const totalGen = apartments.reduce((sum, a) => sum + Number(a.general_shares || 0), 0);
    const totalHeat = apartments.reduce((sum, a) => sum + Number(a.heating_shares || 0), 0);

    container.innerHTML = `
      <section class="page">
        <header class="page-header">
          <div><p class="eyebrow">Παράμετροι Συστήματος</p><h1>Κτήρια & Διαμερίσματα</h1></div>
        </header>

        <article class="card table-card">
          <h2>Κτήρια</h2>
          <form id="bForm" class="form-card">
            <input type="hidden" name="id" />
            <div class="form-grid">
              <label>Οδός / Όνομα Κτηρίου<input name="name" placeholder="π.χ. Ευδόξου 26" required /></label>
              <label>Πόλη<input name="city" value="Αθήνα" required /></label>
              <label class="prop-check"><input type="checkbox" name="includes_utilities" checked /> Περιλαμβάνει Κοινόχρηστα & Πετρέλαιο</label>
            </div>
            <div style="display:flex; gap:8px; margin-top:10px;">
              <button type="submit" class="primary" id="bSubmit">Αποθήκευση Κτηρίου</button>
              <button type="button" class="secondary" id="bCancel" hidden>Ακύρωση</button>
            </div>
          </form>
          <div style="overflow-x:auto">
            <table class="responsive-table prop-table">
              <thead>
                <tr><th>Οδός / Όνομα</th><th>Πόλη</th><th class="center">Κοινόχρηστα & Πετρέλαιο</th><th class="center">Ενέργειες</th></tr>
              </thead>
              <tbody>${buildings.map(b => `
                <tr>
                  <td data-label="Όνομα"><strong>${b.name}</strong></td>
                  <td data-label="Πόλη">${b.city}</td>
                  <td data-label="Κοινόχρηστα/Πετρέλαιο" class="center">${b.includes_utilities ? '<span class="pill-yes">Ναι</span>' : '<span class="pill-no">Όχι</span>'}</td>
                  <td data-label="Ενέργειες" class="center">
                    <div class="prop-actions">
                      <button type="button" class="secondary" data-edit-b="${b.id}">Επεξεργασία</button>
                      <button type="button" class="danger ${b.can_delete ? '' : 'prop-btn-disabled'}" data-del-b="${b.id}" ${b.can_delete ? '' : 'disabled title="Υπάρχουν συνδεδεμένα διαμερίσματα ή λογαριασμοί"'}>Διαγραφή</button>
                    </div>
                  </td>
                </tr>`).join('')}
              </tbody>
            </table>
          </div>
        </article>

        <article class="card table-card">
          <h2>Διαμερίσματα</h2>
          <form id="aForm" class="form-card">
            <input type="hidden" name="id" />
            <div class="form-grid">
              <label>Κτήριο<select name="building_id" required>${buildings.map(b => `<option value="${b.id}">${b.name}</option>`).join('')}</select></label>
              <label>Διαμέρισμα<input name="name" placeholder="π.χ. Α1 ή 2ος εσωτερικό" required /></label>
              <label>Ιδιοκτήτης<input name="owner_name" placeholder="Ονοματεπώνυμο" required /></label>
              <label>Χιλιοστά Γενικών<input name="general_shares" type="number" step="0.0001" min="0" value="0" /></label>
              <label>Χιλιοστά Θέρμανσης<input name="heating_shares" type="number" step="0.0001" min="0" value="0" /></label>
              <label>Σειρά εμφάνισης<input name="sort_order" type="number" min="0" value="0" /></label>
              <label class="prop-check"><input type="checkbox" name="includes_utilities" checked /> Κοινόχρηστα & Πετρέλαιο στην Απόδειξη</label>
            </div>
            <div style="display:flex; gap:8px; margin-top:10px;">
              <button type="submit" class="primary" id="aSubmit">Αποθήκευση Διαμερίσματος</button>
              <button type="button" class="secondary" id="aCancel" hidden>Ακύρωση</button>
            </div>
          </form>
          <div style="overflow-x:auto">
            <table class="responsive-table prop-table">
              <thead>
                <tr>
                  <th class="center">Σειρά</th><th>Κτήριο</th><th>Διαμέρισμα</th><th>Ιδιοκτήτης</th>
                  <th class="num">Χιλ. Γενικών</th><th class="num">Χιλ. Θέρμανσης</th>
                  <th class="center">Απόδειξη Κοιν./Πετρ.</th><th class="center">Ενέργειες</th>
                </tr>
              </thead>
              <tbody>${apartments.map(a => `
                <tr>
                  <td data-label="Σειρά" class="center">${a.sort_order}</td>
                  <td data-label="Κτήριο">${buildingName(a.building_id)}</td>
                  <td data-label="Διαμέρισμα"><strong>${a.name}</strong></td>
                  <td data-label="Ιδιοκτήτης">${a.owner_name}</td>
                  <td data-label="Χιλ. Γενικών" class="num">${fmtShares(a.general_shares)}</td>
                  <td data-label="Χιλ. Θέρμανσης" class="num">${fmtShares(a.heating_shares)}</td>
                  <td data-label="Απόδειξη Κοιν./Πετρ." class="center">${a.includes_utilities ? '<span class="pill-yes">Ναι</span>' : '<span class="pill-no">Όχι (Μόνο Ενοίκιο)</span>'}</td>
                  <td data-label="Ενέργειες" class="center">
                    <div class="prop-actions">
                      <button type="button" class="secondary" data-edit-a="${a.id}">Επεξεργασία</button>
                      <button type="button" class="danger ${a.can_delete ? '' : 'prop-btn-disabled'}" data-del-a="${a.id}" ${a.can_delete ? '' : 'disabled title="Υπάρχουν συνδεδεμένες μισθώσεις, πληρωμές ή αποδείξεις"'}>Διαγραφή</button>
                    </div>
                  </td>
                </tr>`).join('')}
              </tbody>
              <tfoot>
                <tr>
                  <td colspan="4">Σύνολο (${apartments.length} διαμερίσματα)</td>
                  <td class="num">${fmtShares(totalGen)}</td>
                  <td class="num">${fmtShares(totalHeat)}</td>
                  <td colspan="2"></td>
                </tr>
              </tfoot>
            </table>
          </div>
        </article>
      </section>`;
    bindEvents();
  }

  function bindEvents() {
    const bForm = container.querySelector('#bForm');
    const aForm = container.querySelector('#aForm');
    const bCheck = bForm.querySelector('input[name="includes_utilities"]');
    const aCheck = aForm.querySelector('input[name="includes_utilities"]');

    bForm.onsubmit = async e => {
      e.preventDefault();
      const fd = new FormData(bForm);
      const id = fd.get('id');
      const body = JSON.stringify({
        name: fd.get('name').trim(),
        city: fd.get('city').trim(),
        includes_utilities: bCheck.checked,
      });
      try {
        await api(id ? `/api/buildings/${id}` : '/api/buildings', { method: id ? 'PUT' : 'POST', body });
        await refresh();
      } catch (err) { alert(err.message); }
    };

    aForm.onsubmit = async e => {
      e.preventDefault();
      const fd = new FormData(aForm);
      const id = fd.get('id');
      const body = JSON.stringify({
        building_id: Number(fd.get('building_id')),
        name: fd.get('name').trim(),
        owner_name: fd.get('owner_name').trim(),
        general_shares: Number(fd.get('general_shares') || 0),
        heating_shares: Number(fd.get('heating_shares') || 0),
        sort_order: Number(fd.get('sort_order') || 0),
        includes_utilities: aCheck.checked,
      });
      try {
        await api(id ? `/api/apartments/${id}` : '/api/apartments', { method: id ? 'PUT' : 'POST', body });
        await refresh();
      } catch (err) { alert(err.message); }
    };

    container.querySelectorAll('[data-edit-b]').forEach(btn => btn.onclick = () => {
      const b = buildings.find(x => x.id === Number(btn.dataset.editB));
      bForm.id.value = b.id; bForm.name.value = b.name; bForm.city.value = b.city;
      bCheck.checked = Boolean(b.includes_utilities);
      container.querySelector('#bSubmit').textContent = 'Ενημέρωση Κτηρίου';
      container.querySelector('#bCancel').hidden = false;
      bForm.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
    container.querySelector('#bCancel').onclick = () => render();

    container.querySelectorAll('[data-edit-a]').forEach(btn => btn.onclick = () => {
      const a = apartments.find(x => x.id === Number(btn.dataset.editA));
      aForm.id.value = a.id; aForm.building_id.value = a.building_id; aForm.name.value = a.name;
      aForm.owner_name.value = a.owner_name; aForm.general_shares.value = a.general_shares;
      aForm.heating_shares.value = a.heating_shares; aForm.sort_order.value = a.sort_order;
      aCheck.checked = Boolean(a.includes_utilities);
      container.querySelector('#aSubmit').textContent = 'Ενημέρωση Διαμερίσματος';
      container.querySelector('#aCancel').hidden = false;
      aForm.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
    container.querySelector('#aCancel').onclick = () => render();

    container.querySelectorAll('[data-del-b]').forEach(btn => btn.onclick = async () => {
      if (!confirm('Διαγραφή κτηρίου;')) return;
      try { await api(`/api/buildings/${btn.dataset.delB}`, { method: 'DELETE' }); await refresh(); }
      catch (err) { alert(err.message); }
    });
    container.querySelectorAll('[data-del-a]').forEach(btn => btn.onclick = async () => {
      if (!confirm('Διαγραφή διαμερίσματος;')) return;
      try { await api(`/api/apartments/${btn.dataset.delA}`, { method: 'DELETE' }); await refresh(); }
      catch (err) { alert(err.message); }
    });
  }

  await refresh();
}
