/* Διαχείριση Κτηρίων, Αποθεματικού & Διαμερισμάτων — Vanilla JS ES module */
import { t } from '../i18n.js?v=2';
import { escapeHTML } from '../utils.js';

const moneyFmt = new Intl.NumberFormat('el-GR', { style: 'currency', currency: 'EUR' });
const money = (v) => moneyFmt.format(Number(v || 0));

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

function addPropertiesStyles() {
  if (document.querySelector('#properties-custom-styles')) return;
  const style = document.createElement('style');
  style.id = 'properties-custom-styles';
  style.textContent = `
    .pill-yes { display: inline-block; padding: 2px 9px; border-radius: 999px; background: #dcfce7; color: #166534; font-weight: 600; font-size: 0.82rem; }
    .pill-no { display: inline-block; padding: 2px 9px; border-radius: 999px; background: #e2e8f0; color: #475569; font-weight: 600; font-size: 0.82rem; }
    .prop-check { display: inline-flex; align-items: center; gap: 8px; padding: 8px 10px; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; cursor: pointer; align-self: end; }
    .prop-check input { width: auto; margin: 0; }
    .prop-actions { display: flex; gap: 6px; justify-content: center; }
    .prop-btn-disabled { opacity: 0.45; cursor: not-allowed; }
    .prop-profiles-box { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 14px; margin-bottom: 14px; background: #f0f9ff; border: 1px solid #bae6fd; border-radius: 8px; }
    .prop-profiles-list { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
    .prop-profile-chip { display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px; border-radius: 999px; background: #e0f2fe; color: #0369a1; font-size: 0.82rem; font-weight: 600; }
  `;
  document.head.append(style);
}

export default async function initProperties(container) {
  addPropertiesStyles();
  let buildings = [];
  let apartments = [];
  let profiles = [];

  async function refresh() {
    [buildings, apartments, profiles] = await Promise.all([
      api('/api/buildings'),
      api('/api/apartments'),
      api('/api/allocation-profiles').catch(() => []),
    ]);
    render();
  }

  function buildingName(id) {
    return buildings.find((b) => b.id === id)?.name || '—';
  }

  function render() {
    const profileSummaryHtml = profiles.length
      ? `<div class="prop-profiles-list">${profiles.map((p) => `<span class="prop-profile-chip">${escapeHTML(buildingName(p.building_id))} · ${escapeHTML(p.name)}</span>`).join('')}</div>`
      : `<div class="muted" style="font-size:0.86rem; margin-top:4px;">${escapeHTML(t('prop_profiles_empty'))}</div>`;

    container.innerHTML = `
      <section class="page">
        <header class="page-header">
          <div><p class="eyebrow">${escapeHTML(t('prop_eyebrow'))}</p><h1>${escapeHTML(t('prop_title'))}</h1></div>
        </header>

        <article class="card table-card">
          <h2>${escapeHTML(t('prop_buildings_title'))}</h2>
          <form id="bForm" class="form-card">
            <input type="hidden" name="id" />
            <div class="form-grid">
              <label>${escapeHTML(t('prop_building_name'))}<input name="name" placeholder="${escapeHTML(t('prop_building_name_ph'))}" required /></label>
              <label>${escapeHTML(t('prop_city'))}<input name="city" value="${escapeHTML(t('prop_city_default'))}" required /></label>
              <label>${escapeHTML(t('prop_initial_reserve'))}<input name="initial_reserve_fund" type="number" step="0.01" value="0.00" /></label>
              <label class="prop-check"><input type="checkbox" name="includes_utilities" checked /> ${escapeHTML(t('prop_includes_utilities'))}</label>
            </div>
            <div style="display:flex; gap:8px; margin-top:10px;">
              <button type="submit" class="primary" id="bSubmit">${escapeHTML(t('prop_save_building'))}</button>
              <button type="button" class="secondary" id="bCancel" hidden>${escapeHTML(t('prop_cancel'))}</button>
            </div>
          </form>
          <div style="overflow-x:auto">
            <table class="responsive-table data-table">
              <thead>
                <tr>
                  <th>${escapeHTML(t('prop_col_name'))}</th>
                  <th>${escapeHTML(t('prop_city'))}</th>
                  <th class="num">${escapeHTML(t('prop_initial_reserve'))}</th>
                  <th class="center">${escapeHTML(t('prop_col_utilities'))}</th>
                  <th class="center">${escapeHTML(t('prop_col_actions'))}</th>
                </tr>
              </thead>
              <tbody>${buildings.map((b) => `
                <tr>
                  <td data-label="${escapeHTML(t('prop_col_name'))}"><strong>${escapeHTML(b.name)}</strong></td>
                  <td data-label="${escapeHTML(t('prop_city'))}">${escapeHTML(b.city)}</td>
                  <td data-label="${escapeHTML(t('prop_initial_reserve'))}" class="num">${money(b.initial_reserve_fund)}</td>
                  <td data-label="${escapeHTML(t('prop_col_utilities'))}" class="center">${b.includes_utilities ? `<span class="pill-yes">${escapeHTML(t('prop_yes'))}</span>` : `<span class="pill-no">${escapeHTML(t('prop_no'))}</span>`}</td>
                  <td data-label="${escapeHTML(t('prop_col_actions'))}" class="center">
                    <div class="prop-actions">
                      <button type="button" class="secondary" data-edit-b="${b.id}">${escapeHTML(t('prop_edit'))}</button>
                      <button type="button" class="danger ${b.can_delete ? '' : 'prop-btn-disabled'}" data-del-b="${b.id}" ${b.can_delete ? '' : `disabled title="${escapeHTML(t('prop_building_has_links'))}"`}>${escapeHTML(t('prop_delete'))}</button>
                    </div>
                  </td>
                </tr>`).join('')}
              </tbody>
            </table>
          </div>
        </article>

        <article class="card table-card">
          <h2>${escapeHTML(t('prop_apartments_title'))}</h2>
          <div class="prop-profiles-box">
            <div>
              <strong>${escapeHTML(t('prop_profiles_title'))}</strong>
              <div class="muted" style="font-size:0.86rem;">${escapeHTML(t('prop_profiles_hint'))}</div>
              ${profileSummaryHtml}
            </div>
            <a href="#/paroxes" class="secondary" style="text-decoration:none; white-space:nowrap;">${escapeHTML(t('prop_profiles_manage'))}</a>
          </div>
          <form id="aForm" class="form-card">
            <input type="hidden" name="id" />
            <div class="form-grid">
              <label>${escapeHTML(t('prop_building'))}<select name="building_id" required>${buildings.map((b) => `<option value="${b.id}">${escapeHTML(b.name)}</option>`).join('')}</select></label>
              <label>${escapeHTML(t('prop_apartment'))}<input name="name" placeholder="${escapeHTML(t('prop_apartment_ph'))}" required /></label>
              <label>${escapeHTML(t('prop_owner'))}<input name="owner_name" placeholder="${escapeHTML(t('prop_owner_ph'))}" required /></label>
              <label>${escapeHTML(t('prop_sort_order'))}<input name="sort_order" type="number" min="0" value="0" /></label>
              <label class="prop-check"><input type="checkbox" name="includes_utilities" checked /> ${escapeHTML(t('prop_apt_includes_utilities'))}</label>
            </div>
            <div style="display:flex; gap:8px; margin-top:10px;">
              <button type="submit" class="primary" id="aSubmit">${escapeHTML(t('prop_save_apt'))}</button>
              <button type="button" class="secondary" id="aCancel" hidden>${escapeHTML(t('prop_cancel'))}</button>
            </div>
          </form>
          <div style="overflow-x:auto">
            <table class="responsive-table data-table">
              <thead>
                <tr>
                  <th class="center">${escapeHTML(t('prop_sort_short'))}</th>
                  <th>${escapeHTML(t('prop_building'))}</th>
                  <th>${escapeHTML(t('prop_apartment'))}</th>
                  <th>${escapeHTML(t('prop_owner'))}</th>
                  <th class="center">${escapeHTML(t('prop_apt_receipt_col'))}</th>
                  <th class="center">${escapeHTML(t('prop_col_actions'))}</th>
                </tr>
              </thead>
              <tbody>${apartments.map((a) => `
                <tr>
                  <td data-label="${escapeHTML(t('prop_sort_short'))}" class="center">${a.sort_order}</td>
                  <td data-label="${escapeHTML(t('prop_building'))}">${escapeHTML(buildingName(a.building_id))}</td>
                  <td data-label="${escapeHTML(t('prop_apartment'))}"><strong>${escapeHTML(a.name)}</strong></td>
                  <td data-label="${escapeHTML(t('prop_owner'))}">${escapeHTML(a.owner_name)}</td>
                  <td data-label="${escapeHTML(t('prop_apt_receipt_col'))}" class="center">${a.includes_utilities ? `<span class="pill-yes">${escapeHTML(t('prop_yes'))}</span>` : `<span class="pill-no">${escapeHTML(t('prop_no_rent_only'))}</span>`}</td>
                  <td data-label="${escapeHTML(t('prop_col_actions'))}" class="center">
                    <div class="prop-actions">
                      <button type="button" class="secondary" data-edit-a="${a.id}">${escapeHTML(t('prop_edit'))}</button>
                      <button type="button" class="danger ${a.can_delete ? '' : 'prop-btn-disabled'}" data-del-a="${a.id}" ${a.can_delete ? '' : `disabled title="${escapeHTML(t('prop_apt_has_links'))}"`}>${escapeHTML(t('prop_delete'))}</button>
                    </div>
                  </td>
                </tr>`).join('')}
              </tbody>
              <tfoot>
                <tr>
                  <td colspan="6">${escapeHTML(t('prop_total_apts').replace('{count}', String(apartments.length)))}</td>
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

    bForm.onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(bForm);
      const id = fd.get('id');
      const body = JSON.stringify({
        name: fd.get('name').trim(),
        city: fd.get('city').trim(),
        initial_reserve_fund: Number(fd.get('initial_reserve_fund') || 0),
        includes_utilities: bCheck.checked,
      });
      try {
        await api(id ? `/api/buildings/${id}` : '/api/buildings', { method: id ? 'PUT' : 'POST', body });
        window.refreshHeaderKpis?.(true);
        await refresh();
      } catch (err) { alert(err.message); }
    };

    aForm.onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(aForm);
      const id = fd.get('id');
      const existing = id ? apartments.find((x) => x.id === Number(id)) : null;
      const body = JSON.stringify({
        building_id: Number(fd.get('building_id')),
        name: fd.get('name').trim(),
        owner_name: fd.get('owner_name').trim(),
        general_shares: existing ? Number(existing.general_shares || 0) : 0,
        heating_shares: existing ? Number(existing.heating_shares || 0) : 0,
        sort_order: Number(fd.get('sort_order') || 0),
        includes_utilities: aCheck.checked,
      });
      try {
        await api(id ? `/api/apartments/${id}` : '/api/apartments', { method: id ? 'PUT' : 'POST', body });
        window.refreshHeaderKpis?.(true);
        await refresh();
      } catch (err) { alert(err.message); }
    };

    container.querySelectorAll('[data-edit-b]').forEach((btn) => {
      btn.onclick = () => {
        const b = buildings.find((x) => x.id === Number(btn.dataset.editB));
        bForm.id.value = b.id;
        bForm.name.value = b.name;
        bForm.city.value = b.city;
        bForm.initial_reserve_fund.value = Number(b.initial_reserve_fund || 0).toFixed(2);
        bCheck.checked = Boolean(b.includes_utilities);
        container.querySelector('#bSubmit').textContent = t('prop_update_building');
        container.querySelector('#bCancel').hidden = false;
        bForm.scrollIntoView({ behavior: 'smooth', block: 'center' });
      };
    });
    container.querySelector('#bCancel').onclick = () => render();

    container.querySelectorAll('[data-edit-a]').forEach((btn) => {
      btn.onclick = () => {
        const a = apartments.find((x) => x.id === Number(btn.dataset.editA));
        aForm.id.value = a.id;
        aForm.building_id.value = a.building_id;
        aForm.name.value = a.name;
        aForm.owner_name.value = a.owner_name;
        aForm.sort_order.value = a.sort_order;
        aCheck.checked = Boolean(a.includes_utilities);
        container.querySelector('#aSubmit').textContent = t('prop_update_apt');
        container.querySelector('#aCancel').hidden = false;
        aForm.scrollIntoView({ behavior: 'smooth', block: 'center' });
      };
    });
    container.querySelector('#aCancel').onclick = () => render();

    container.querySelectorAll('[data-del-b]').forEach((btn) => {
      btn.onclick = async () => {
        if (!confirm(t('prop_confirm_del_building'))) return;
        try { await api(`/api/buildings/${btn.dataset.delB}`, { method: 'DELETE' }); window.refreshHeaderKpis?.(true); await refresh(); }
        catch (err) { alert(err.message); }
      };
    });
    container.querySelectorAll('[data-del-a]').forEach((btn) => {
      btn.onclick = async () => {
        if (!confirm(t('prop_confirm_del_apt'))) return;
        try { await api(`/api/apartments/${btn.dataset.delA}`, { method: 'DELETE' }); window.refreshHeaderKpis?.(true); await refresh(); }
        catch (err) { alert(err.message); }
      };
    });
  }

  await refresh();
}
