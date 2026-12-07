/* Καρτέλα 2: Παραμετροποίηση Προφίλ, Παροχών & Μετρητών — Vanilla JS ES6 */
import { t } from '../../i18n.js?v=2';
import { escapeHTML } from '../../utils.js';

export function renderSetupTab(body, ctx) {
  const { state, api, fmtPct, profileModeBadge, loadAll, toggleTooltip } = ctx;
  const bApts = state.apartments.filter((a) => a.building_id === state.selectedBuildingId);
  const bProfiles = state.profiles.filter((p) => p.building_id === state.selectedBuildingId);
  const bSupplies = state.supplies.filter((s) => s.building_id === state.selectedBuildingId);

  const renderMemberCheckboxes = (prefix, apts) =>
    apts
      .map(
        (a) =>
          `<div class="member-item">
              <input type="checkbox" name="${prefix}_chk_${a.id}" value="${a.id}">
              <span>${escapeHTML(a.name)}</span>
              <input type="number" step="0.01" name="${prefix}_pct_${a.id}" class="prof-pct-input" placeholder="%" style="width:76px;margin-left:auto">
            </div>`
      )
      .join('');

  body.innerHTML = `
      <!-- 1. ΠΡΟΦΙΛ ΚΑΤΑΝΟΜΗΣ -->
      <div class="card ss-form" style="margin-bottom:14px">
        <h3 style="margin-top:0">${escapeHTML(state.editingProfileId ? t('ss_edit_profile') : t('ss_new_profile'))}</h3>
        <form id="prof-form">
          <div class="form-grid">
            <label>${escapeHTML(t('ss_profile_name'))}<input name="name" placeholder="${escapeHTML(t('ss_profile_name_ph'))}" required></label>
            <label>${escapeHTML(t('ss_allocation_mode'))}
              <select name="allocation_mode" id="prof-mode-sel">
                <option value="fixed_pct">${escapeHTML(t('ss_mode_fixed_pct'))}</option>
                <option value="meter_readings">${escapeHTML(t('ss_mode_meter_readings'))}</option>
              </select>
            </label>
            <label>${escapeHTML(t('ss_notes'))}<input name="notes" type="text"></label>
          </div>
          <div id="prof-closed-box" class="ss-closed-box">
            <label class="ss-check-inline">
              <input type="checkbox" name="reduced_closed" id="prof-reduced-chk">
              <span>${escapeHTML(t('ss_closed_reduced_toggle'))}</span>
            </label>
            <div id="prof-closed-pcts" class="ss-closed-pcts" hidden>
              <label>${escapeHTML(t('ss_closed_owner_pct'))}
                <input type="number" name="closed_owner_pct" id="prof-owner-pct" min="0" max="100" step="0.5" value="30">
              </label>
              <label>${escapeHTML(t('ss_closed_tenants_pct'))}
                <input type="number" name="closed_tenants_pct" id="prof-tenants-pct" min="0" max="100" step="0.5" value="70">
              </label>
            </div>
          </div>
          <div id="prof-members-label" style="font-size:0.85rem;font-weight:600">${escapeHTML(t('ss_participating_apts'))}</div>
          <div id="prof-members" class="member-grid">${renderMemberCheckboxes('prof', bApts)}</div>
          <div style="display:flex;gap:8px">
            <button type="submit" class="btn">${escapeHTML(t('ss_save_profile'))}</button>
            <button type="button" id="prof-cancel" class="btn btn-secondary" ${state.editingProfileId ? '' : 'hidden'}>${escapeHTML(t('ss_cancel'))}</button>
          </div>
        </form>
        <table class="data-table ss-card-table" style="margin-top:12px">
          <thead>
            <tr>
              <th>${escapeHTML(t('ss_profile_name'))}</th>
              <th>${escapeHTML(t('ss_allocation_mode'))}</th>
              <th>${escapeHTML(t('ss_apartments'))}</th>
              <th class="center">${escapeHTML(t('ss_actions'))}</th>
            </tr>
          </thead>
          <tbody>
            ${
              bProfiles.length
                ? bProfiles
                    .map(
                      (p) => `<tr>
                        <td data-label="${escapeHTML(t('ss_profile_name'))}"><strong>${escapeHTML(p.name)}</strong></td>
                        <td data-label="${escapeHTML(t('ss_allocation_mode'))}"><span class="ss-badge">${escapeHTML(profileModeBadge(p.allocation_mode, p.closed_owner_pct))}</span></td>
                        <td data-label="${escapeHTML(t('ss_apartments'))}">${
                          p.allocation_mode === 'meter_readings'
                            ? p.members.map((m) => escapeHTML(m.apartment_name)).join(', ')
                            : p.members.map((m) => `${escapeHTML(m.apartment_name)} (${Number(m.share_value || 0).toFixed(1)}%)`).join(', ')
                        }</td>
                        <td data-label="${escapeHTML(t('ss_actions'))}" class="center">
                          <button type="button" class="btn btn-secondary edit-prof" data-id="${p.id}">${escapeHTML(t('ss_edit'))}</button>
                          <button type="button" class="btn btn-danger del-prof" data-id="${p.id}" ${p.can_delete ? '' : 'disabled'}>${escapeHTML(t('ss_delete'))}</button>
                        </td>
                      </tr>`
                    )
                    .join('')
                : `<tr><td colspan="4" class="center" style="color:#64748b">${escapeHTML(t('ss_no_records'))}</td></tr>`
            }
          </tbody>
        </table>
      </div>

      <!-- 2. ΠΑΡΟΧΕΣ -->
      <div class="card ss-form" style="margin-bottom:14px">
        <h3 style="margin-top:0">${escapeHTML(state.editingSupplyId ? t('ss_edit_supply') : t('ss_new_supply'))}</h3>
        <form id="sup-form">
          <div class="form-grid">
            <label>${escapeHTML(t('ss_supply_name'))}<input name="name" placeholder="${escapeHTML(t('ss_supply_name_ph'))}" required></label>
            <label>${escapeHTML(t('ss_allocation_profile'))}
              <select name="allocation_profile_id" id="sup-profile-sel" required>
                <option value="">${escapeHTML(t('ss_profile_select_ph'))}</option>
                ${bProfiles.map((p) => `<option value="${p.id}">${escapeHTML(p.name)} (${escapeHTML(profileModeBadge(p.allocation_mode, p.closed_owner_pct))})</option>`).join('')}
              </select>
            </label>
            <label id="sup-meter-wrap" hidden>${escapeHTML(t('ss_meter_type'))}
              <select name="meter_type_id" id="sup-meter-sel">
                ${state.meterTypes.map((m) => `<option value="${m.id}">${escapeHTML(m.name)} (${escapeHTML(m.unit_name)})</option>`).join('')}
              </select>
            </label>
            <label class="ss-check-inline"><input type="checkbox" name="include_in_monthly_sheet" checked><span>${escapeHTML(t('ss_include_in_sheet'))}</span></label>
            <label class="ss-check-inline"><input type="checkbox" name="is_oil"><span>${escapeHTML(t('ss_is_oil'))}</span></label>
          </div>
          <div style="display:flex;gap:8px">
            <button type="submit" class="btn">${escapeHTML(t('ss_save_supply'))}</button>
            <button type="button" id="sup-cancel" class="btn btn-secondary" ${state.editingSupplyId ? '' : 'hidden'}>${escapeHTML(t('ss_cancel'))}</button>
          </div>
        </form>
        <table class="data-table ss-card-table" style="margin-top:12px">
          <thead>
            <tr>
              <th>${escapeHTML(t('ss_supply_name'))}</th>
              <th>${escapeHTML(t('ss_allocation_profile'))} / ${escapeHTML(t('ss_allocation_mode'))}</th>
              <th>${escapeHTML(t('ss_apartments'))}</th>
              <th class="center">${escapeHTML(t('ss_actions'))}</th>
            </tr>
          </thead>
          <tbody>
            ${
              bSupplies.length
                ? bSupplies
                    .map(
                      (x) => `<tr>
                        <td data-label="${escapeHTML(t('ss_supply_name'))}">
                          <strong>${escapeHTML(x.name)}</strong>
                          ${
                            x.is_oil
                              ? `<button type="button" class="ss-badge ss-badge-oil ui-tip-btn" data-tip="${escapeHTML(t('ss_is_oil_tooltip'))}" aria-label="${escapeHTML(t('ss_is_oil_tooltip'))}">⛽</button>`
                              : ''
                          }
                          ${
                            x.include_in_monthly_sheet
                              ? `<button type="button" class="ss-badge ss-badge-sheet ui-tip-btn" data-tip="${escapeHTML(t('ss_in_sheet_tooltip'))}" aria-label="${escapeHTML(t('ss_in_sheet_tooltip'))}">${escapeHTML(t('ss_in_sheet_badge'))}</button>`
                              : ''
                          }
                        </td>
                        <td data-label="${escapeHTML(t('ss_allocation_mode'))}">
                          ${x.allocation_profile_name ? `<strong>${escapeHTML(x.allocation_profile_name)}</strong> · ` : ''}<span class="ss-badge">${escapeHTML(profileModeBadge(x.allocation_mode, x.closed_owner_pct))}</span>${
                            x.allocation_mode === 'meter_readings' && x.meter_type_name
                              ? ` <small style="color:#64748b">(${escapeHTML(x.meter_type_name)})</small>`
                              : ''
                          }
                        </td>
                        <td data-label="${escapeHTML(t('ss_apartments'))}">${x.members.map((m) => escapeHTML(m.apartment_name)).join(', ')}</td>
                        <td data-label="${escapeHTML(t('ss_actions'))}" class="center" style="display:flex;gap:6px;justify-content:center;flex-wrap:wrap">
                          <button type="button" class="btn btn-secondary edit-sup" data-id="${x.id}">${escapeHTML(t('ss_edit'))}</button>
                          <button type="button" class="btn btn-danger del-sup" data-id="${x.id}" ${x.can_delete ? '' : 'disabled'}>${escapeHTML(t('ss_delete'))}</button>
                        </td>
                      </tr>`
                    )
                    .join('')
                : `<tr><td colspan="4" class="center" style="color:#64748b">${escapeHTML(t('ss_no_records'))}</td></tr>`
            }
          </tbody>
        </table>
      </div>

      <!-- 3. ΤΥΠΟΙ ΜΕΤΡΗΤΩΝ -->
      <div class="card ss-form">
        <h3 id="mt-title" style="margin-top:0">${escapeHTML(t('ss_meter_types_title'))}</h3>
        <form id="mt-form" class="form-grid">
          <input type="hidden" name="id">
          <label>${escapeHTML(t('ss_name'))}<input name="name" required></label>
          <label>${escapeHTML(t('ss_unit'))}<input name="unit_name" required></label>
          <div style="display:flex;gap:6px;align-items:end">
            <button type="submit" id="mt-sub" class="btn">${escapeHTML(t('ss_add'))}</button>
            <button type="button" id="mt-can" class="btn btn-secondary" hidden>${escapeHTML(t('ss_cancel'))}</button>
          </div>
        </form>
        <table class="data-table ss-card-table" style="margin-top:12px">
          <thead>
            <tr>
              <th>${escapeHTML(t('ss_name'))}</th>
              <th>${escapeHTML(t('ss_unit'))}</th>
              <th class="center" style="width:170px">${escapeHTML(t('ss_actions'))}</th>
            </tr>
          </thead>
          <tbody>
            ${
              state.meterTypes.length
                ? state.meterTypes
                    .map(
                      (m) => `<tr data-mtid="${m.id}">
                        <td data-label="${escapeHTML(t('ss_name'))}"><strong>${escapeHTML(m.name)}</strong></td>
                        <td data-label="${escapeHTML(t('ss_unit'))}">${escapeHTML(m.unit_name)}</td>
                        <td data-label="${escapeHTML(t('ss_actions'))}" class="center">
                          <button type="button" class="btn btn-secondary edit-mt" data-id="${m.id}">${escapeHTML(t('ss_edit'))}</button>
                          <button type="button" class="btn btn-danger del-mt" data-id="${m.id}" ${m.can_delete ? '' : 'disabled'}>${escapeHTML(t('ss_delete'))}</button>
                        </td>
                      </tr>`
                    )
                    .join('')
                : `<tr><td colspan="3" class="center" style="color:#64748b">${escapeHTML(t('ss_no_records'))}</td></tr>`
            }
          </tbody>
        </table>
      </div>`;

  /* --- Events: Mobile-Friendly Tooltips (.ui-tip-btn) --- */
  body.querySelectorAll('.ui-tip-btn').forEach((btn) =>
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      toggleTooltip(btn);
    })
  );

  /* --- Events: Allocation Profiles --- */
  const profForm = body.querySelector('#prof-form');
  const profModeSel = body.querySelector('#prof-mode-sel');
  const profClosedBox = body.querySelector('#prof-closed-box');
  const profReducedChk = body.querySelector('#prof-reduced-chk');
  const profClosedPcts = body.querySelector('#prof-closed-pcts');
  const profOwnerPct = body.querySelector('#prof-owner-pct');
  const profTenantsPct = body.querySelector('#prof-tenants-pct');
  const profMembersLabel = body.querySelector('#prof-members-label');

  function syncProfModeUI() {
    const isMeter = profModeSel.value === 'meter_readings';
    profClosedBox.hidden = isMeter;
    profClosedPcts.hidden = isMeter || !profReducedChk.checked;
    profMembersLabel.textContent = isMeter ? t('ss_participating_apts_meter') : t('ss_participating_apts');
    profForm.querySelectorAll('.prof-pct-input').forEach((inp) => {
      inp.hidden = isMeter;
    });
  }

  profModeSel.addEventListener('change', syncProfModeUI);
  profReducedChk.addEventListener('change', syncProfModeUI);
  profOwnerPct.addEventListener('input', () => {
    const raw = Number(profOwnerPct.value);
    if (!Number.isFinite(raw)) return;
    const clamped = Math.min(100, Math.max(0, raw));
    profTenantsPct.value = fmtPct(100 - clamped);
  });
  profTenantsPct.addEventListener('input', () => {
    const raw = Number(profTenantsPct.value);
    if (!Number.isFinite(raw)) return;
    const clamped = Math.min(100, Math.max(0, raw));
    profOwnerPct.value = fmtPct(100 - clamped);
  });
  syncProfModeUI();

  body.querySelector('#prof-cancel').addEventListener('click', () => {
    state.editingProfileId = null;
    renderSetupTab(body, ctx);
  });

  body.querySelectorAll('.edit-prof').forEach((btn) =>
    btn.addEventListener('click', () => {
      const p = bProfiles.find((x) => String(x.id) === btn.dataset.id);
      if (!p) return;
      state.editingProfileId = p.id;
      renderSetupTab(body, ctx);
      const f = body.querySelector('#prof-form');
      const isMeter = p.allocation_mode === 'meter_readings';
      const isClosed = p.allocation_mode === 'closed_30_70';
      const ownPct = Math.min(100, Math.max(0, Number(p.closed_owner_pct ?? 30)));
      f.elements.name.value = p.name;
      f.elements.allocation_mode.value = isMeter ? 'meter_readings' : 'fixed_pct';
      f.elements.notes.value = p.notes || '';
      f.querySelector('#prof-reduced-chk').checked = isClosed;
      f.querySelector('#prof-owner-pct').value = fmtPct(ownPct);
      f.querySelector('#prof-tenants-pct').value = fmtPct(100 - ownPct);
      f.querySelector('#prof-mode-sel').dispatchEvent(new Event('change'));
      p.members.forEach((m) => {
        if (f.elements[`prof_chk_${m.apartment_id}`]) f.elements[`prof_chk_${m.apartment_id}`].checked = true;
        if (!isMeter && f.elements[`prof_pct_${m.apartment_id}`]) {
          f.elements[`prof_pct_${m.apartment_id}`].value = m.share_value ?? '';
        }
      });
      f.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    })
  );

  body.querySelectorAll('.del-prof').forEach((btn) =>
    btn.addEventListener('click', async () => {
      if (!confirm(t('ss_confirm_delete'))) return;
      await api(`/api/allocation-profiles/${btn.dataset.id}`, { method: 'DELETE' });
      window.refreshHeaderKpis?.(true);
      await loadAll();
      renderSetupTab(body, ctx);
    })
  );

  profForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(profForm);
    const uiMode = fd.get('allocation_mode');
    const isMeter = uiMode === 'meter_readings';
    const isReduced = !isMeter && profReducedChk.checked;
    const finalMode = isMeter ? 'meter_readings' : isReduced ? 'closed_30_70' : 'fixed_pct';
    const ownPctRaw = Number(profOwnerPct.value);
    const closedOwnerPct = Number.isFinite(ownPctRaw) ? Math.min(100, Math.max(0, ownPctRaw)) : 30;
    const members = bApts
      .filter((a) => fd.get(`prof_chk_${a.id}`))
      .map((a, i) => ({
        apartment_id: a.id,
        share_value: isMeter ? 0 : Number(fd.get(`prof_pct_${a.id}`) || 0),
        sort_order: i + 1,
      }));
    if (!members.length) {
      alert(t('ss_select_at_least_one_apt'));
      return;
    }
    try {
      await api(
        state.editingProfileId
          ? `/api/allocation-profiles/${state.editingProfileId}`
          : '/api/allocation-profiles',
        {
          method: state.editingProfileId ? 'PUT' : 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            building_id: state.selectedBuildingId,
            name: fd.get('name'),
            allocation_mode: finalMode,
            closed_owner_pct: isReduced ? closedOwnerPct : 30,
            notes: fd.get('notes') || null,
            members,
          }),
        }
      );
      state.editingProfileId = null;
      window.refreshHeaderKpis?.(true);
      await loadAll();
      renderSetupTab(body, ctx);
    } catch (err) {
      alert(err.message);
    }
  });

  /* --- Events: Shared Supplies --- */
  const supForm = body.querySelector('#sup-form');
  const supProfileSel = body.querySelector('#sup-profile-sel');
  const supMeterWrap = body.querySelector('#sup-meter-wrap');
  const supMeterSel = body.querySelector('#sup-meter-sel');

  function syncSupProfileUI() {
    const pid = Number(supProfileSel.value || 0);
    const prof = bProfiles.find((x) => x.id === pid);
    const isMeter = Boolean(prof && prof.allocation_mode === 'meter_readings');
    supMeterWrap.hidden = !isMeter;
    if (supMeterSel) supMeterSel.required = isMeter;
  }

  supProfileSel.addEventListener('change', syncSupProfileUI);
  syncSupProfileUI();

  body.querySelector('#sup-cancel').addEventListener('click', () => {
    state.editingSupplyId = null;
    renderSetupTab(body, ctx);
  });

  body.querySelectorAll('.edit-sup').forEach((btn) =>
    btn.addEventListener('click', () => {
      const x = bSupplies.find((i) => String(i.id) === btn.dataset.id);
      if (!x) return;
      state.editingSupplyId = x.id;
      renderSetupTab(body, ctx);
      const f = body.querySelector('#sup-form');
      f.elements.name.value = x.name;
      f.elements.allocation_profile_id.value = x.allocation_profile_id ? String(x.allocation_profile_id) : '';
      f.querySelector('#sup-profile-sel').dispatchEvent(new Event('change'));
      if (x.meter_type_id && f.elements.meter_type_id) {
        f.elements.meter_type_id.value = String(x.meter_type_id);
      }
      f.elements.include_in_monthly_sheet.checked = Boolean(x.include_in_monthly_sheet);
      f.elements.is_oil.checked = Boolean(x.is_oil);
      f.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    })
  );

  body.querySelectorAll('.del-sup').forEach((btn) =>
    btn.addEventListener('click', async () => {
      if (!confirm(t('ss_confirm_delete'))) return;
      await api(`/api/shared-supplies/${btn.dataset.id}`, { method: 'DELETE' });
      window.refreshHeaderKpis?.(true);
      await loadAll();
      renderSetupTab(body, ctx);
    })
  );

  supForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(supForm);
    const profileId = fd.get('allocation_profile_id') ? Number(fd.get('allocation_profile_id')) : null;
    const prof = bProfiles.find((x) => x.id === profileId);
    if (!profileId || !prof) {
      alert(t('ss_profile_required'));
      return;
    }
    const isMeter = prof.allocation_mode === 'meter_readings';
    try {
      await api(
        state.editingSupplyId
          ? `/api/shared-supplies/${state.editingSupplyId}`
          : '/api/shared-supplies',
        {
          method: state.editingSupplyId ? 'PUT' : 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            building_id: state.selectedBuildingId,
            name: fd.get('name'),
            supply_type_id: null,
            meter_type_id: isMeter && fd.get('meter_type_id') ? Number(fd.get('meter_type_id')) : null,
            allocation_profile_id: profileId,
            allocation_mode: prof.allocation_mode,
            include_in_monthly_sheet: Boolean(fd.get('include_in_monthly_sheet')),
            is_oil: Boolean(fd.get('is_oil')),
            members: [],
          }),
        }
      );
      state.editingSupplyId = null;
      window.refreshHeaderKpis?.(true);
      await loadAll();
      renderSetupTab(body, ctx);
    } catch (err) {
      alert(err.message);
    }
  });

  /* --- Events: Meter Types --- */
  const mtForm = body.querySelector('#mt-form');
  const mtCan = body.querySelector('#mt-can');
  mtCan.addEventListener('click', () => {
    mtForm.reset();
    mtForm.elements.id.value = '';
    body.querySelector('#mt-sub').textContent = t('ss_add');
    mtCan.hidden = true;
  });
  body.querySelectorAll('.edit-mt').forEach((b) =>
    b.addEventListener('click', () => {
      const item = state.meterTypes.find((x) => String(x.id) === b.dataset.id);
      if (!item) return;
      mtForm.elements.id.value = item.id;
      mtForm.elements.name.value = item.name;
      mtForm.elements.unit_name.value = item.unit_name;
      body.querySelector('#mt-sub').textContent = t('ss_save');
      mtCan.hidden = false;
    })
  );
  mtForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(mtForm);
    const id = fd.get('id');
    try {
      await api(id ? `/api/meter-types/${id}` : '/api/meter-types', {
        method: id ? 'PUT' : 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: fd.get('name'),
          unit_name: fd.get('unit_name'),
          uses_readings: true,
        }),
      });
      window.refreshHeaderKpis?.(true);
      await loadAll();
      renderSetupTab(body, ctx);
    } catch (err) {
      alert(err.message);
    }
  });
  body.querySelectorAll('.del-mt').forEach((b) =>
    b.addEventListener('click', async () => {
      if (!confirm(t('ss_confirm_delete'))) return;
      await api(`/api/meter-types/${b.dataset.id}`, { method: 'DELETE' });
      window.refreshHeaderKpis?.(true);
      await loadAll();
      renderSetupTab(body, ctx);
    })
  );
}
