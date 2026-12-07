/* Καρτέλα 1: Δαπάνες Περιόδου (Πάγια Παροχή vs Έκτακτη, 3 Modes, Παρακολούθηση Εξόφλησης) — Vanilla JS ES6 */
import { t } from '../../i18n.js?v=2';
import { appState } from '../../state.js';
import { escapeHTML } from '../../utils.js';

export async function renderDailyTab(body, ctx) {
  const { state } = ctx;
  const bSupplies = state.supplies.filter(
    (x) => x.building_id === state.selectedBuildingId && x.is_active !== false
  );

  const monthOptions = (selectedM) =>
    Array.from({ length: 12 }, (_, i) => i + 1)
      .map(
        (m) =>
          `<option value="${m}" ${m === selectedM ? 'selected' : ''}>${String(m).padStart(2, '0')}</option>`
      )
      .join('');

  body.innerHTML = `
      <div class="card" style="margin-bottom:12px">
        <div class="ss-filter-bar">
          <button type="button" class="ss-pill ${state.selectedSupplyIds.size === 0 && !state.ownerOnlyFilter ? 'active' : ''}" data-sup="all">${escapeHTML(t('ss_all_supplies'))}</button>
          ${bSupplies
            .map(
              (s) => `<button type="button" class="ss-pill ${state.selectedSupplyIds.has(s.id) ? 'active' : ''}" data-sup="${s.id}">
                ${escapeHTML(s.name)}${s.is_oil ? ' ⛽' : ''}
              </button>`
            )
            .join('')}
          <button type="button" class="ss-pill ${state.ownerOnlyFilter ? 'active' : ''}" data-sup="owner_only">🏠 ${escapeHTML(t('ss_filter_owner_only'))}</button>
          <div class="ss-period-controls">
            <select id="ss-period-mode">
              <option value="current" ${state.periodFilterMode === 'current' ? 'selected' : ''}>${escapeHTML(t('ss_period_filter_current'))} (${String(appState.month).padStart(2, '0')}/${appState.year})</option>
              <option value="range" ${state.periodFilterMode === 'range' ? 'selected' : ''}>${escapeHTML(t('ss_period_filter_range'))}</option>
              <option value="all" ${state.periodFilterMode === 'all' ? 'selected' : ''}>${escapeHTML(t('ss_period_filter_all'))}</option>
            </select>
            ${
              state.periodFilterMode === 'range'
                ? `<div class="ss-range-inputs">
                    <span>${escapeHTML(t('ss_period_from'))}:</span>
                    <select id="ss-range-from-m">${monthOptions(state.rangeFromMonth)}</select>
                    <input id="ss-range-from-y" type="number" min="2000" max="2100" value="${state.rangeFromYear}" style="width:74px">
                    <span>${escapeHTML(t('ss_period_to'))}:</span>
                    <select id="ss-range-to-m">${monthOptions(state.rangeToMonth)}</select>
                    <input id="ss-range-to-y" type="number" min="2000" max="2100" value="${state.rangeToYear}" style="width:74px">
                  </div>`
                : ''
            }
          </div>
        </div>
        <div id="ss-daily-content"></div>
      </div>`;

  body.querySelectorAll('[data-sup]').forEach((btn) =>
    btn.addEventListener('click', () => {
      if (btn.dataset.sup === 'all') {
        state.selectedSupplyIds.clear();
        state.ownerOnlyFilter = false;
      } else if (btn.dataset.sup === 'owner_only') {
        state.ownerOnlyFilter = !state.ownerOnlyFilter;
        if (state.ownerOnlyFilter) state.selectedSupplyIds.clear();
      } else {
        state.ownerOnlyFilter = false;
        const sid = Number(btn.dataset.sup);
        if (state.selectedSupplyIds.has(sid)) state.selectedSupplyIds.delete(sid);
        else state.selectedSupplyIds.add(sid);
      }
      state.editingBillId = null;
      renderDailyTab(body, ctx);
    })
  );

  body.querySelector('#ss-period-mode').addEventListener('change', (e) => {
    state.periodFilterMode = e.target.value;
    renderDailyTab(body, ctx);
  });

  if (state.periodFilterMode === 'range') {
    const bindRange = (id, setter) => {
      const el = body.querySelector(id);
      if (el) {
        el.addEventListener('change', (e) => {
          const val = Number(e.target.value);
          if (Number.isFinite(val) && val > 0) {
            setter(val);
            renderDailyTab(body, ctx);
          }
        });
      }
    };
    bindRange('#ss-range-from-m', (v) => { state.rangeFromMonth = v; });
    bindRange('#ss-range-from-y', (v) => { state.rangeFromYear = v; });
    bindRange('#ss-range-to-m', (v) => { state.rangeToMonth = v; });
    bindRange('#ss-range-to-y', (v) => { state.rangeToYear = v; });
  }

  await renderDailyBills(body.querySelector('#ss-daily-content'), bSupplies, ctx);
}

export async function renderDailyBills(host, bSupplies, ctx) {
  const {
    state, api, money, fmtDate, modeLabel, getDefaultDate,
    getSingleSelectedSupply, getSupplyMembers, refreshUnsettledBadge,
    renderDailyTab: refreshDailyTab,
  } = ctx;

  const bApts = state.apartments.filter((a) => a.building_id === state.selectedBuildingId);
  const bProfiles = state.profiles.filter((p) => p.building_id === state.selectedBuildingId);

  const params = new URLSearchParams({ building_id: String(state.selectedBuildingId) });
  if (state.ownerOnlyFilter) {
    params.set('owner_only', 'true');
  } else if (state.selectedSupplyIds.size > 0) {
    params.set('supply_ids', [...state.selectedSupplyIds].join(','));
  }
  if (state.periodFilterMode === 'current') {
    params.set('year', String(appState.year));
    params.set('month', String(appState.month));
  } else if (state.periodFilterMode === 'range') {
    params.set('from_year', String(state.rangeFromYear));
    params.set('from_month', String(state.rangeFromMonth));
    params.set('to_year', String(state.rangeToYear));
    params.set('to_month', String(state.rangeToMonth));
  }
  const bills = await api(`/api/shared-supply-bills?${params.toString()}`);

  const defaultSupply =
    getSingleSelectedSupply() ||
    bSupplies.find((s) => state.selectedSupplyIds.has(s.id)) ||
    bSupplies[0] ||
    null;

  let formSource = defaultSupply ? 'supply' : 'adhoc';
  let allocTarget = 'profile';
  let activeRecurringRuleId = null;

  const isMeterSupply = (sup) =>
    Boolean(sup && (sup.allocation_mode === 'meter_readings' || sup.uses_readings));

  const renderBillDetailTable = (b) => {
    if (b.allocation_target === 'owner_only') {
      const targetTxt = b.owner_apartment_name || t('ss_owner_whole_building');
      return `<div style="font-size:0.85rem;color:#334155">
        <strong>${escapeHTML(t('ss_mode_owner_only'))}:</strong> ${escapeHTML(targetTxt)} — <strong>${money(b.amount)}</strong>
      </div>`;
    }
    const sup = state.supplies.find((s) => s.id === b.shared_supply_id);
    const isMeter = b.allocation_mode === 'meter_readings';
    const unitStr = sup && sup.unit_name ? ` ${escapeHTML(sup.unit_name)}` : '';
    const breakdownByApt = new Map((b.breakdown || []).map((x) => [x.apartment_id, x]));
    const rows =
      b.allocations && b.allocations.length
        ? b.allocations.map((a) => {
            const br = breakdownByApt.get(a.apartment_id);
            return {
              apartment_name: a.apartment_name,
              consumption: br ? br.consumption : null,
              percentage: a.percentage,
              tenant_amount: a.amount,
              owner_amount: a.owner_amount,
            };
          })
        : (b.breakdown || []).map((x) => ({
            apartment_name: x.apartment_name,
            consumption: x.consumption,
            percentage: x.percentage,
            tenant_amount: x.tenant_charge ?? x.amount,
            owner_amount: x.owner_charge ?? 0,
          }));

    if (!rows.length) {
      return `<div style="color:#64748b;font-size:0.82rem">${escapeHTML(t('ss_no_records'))}</div>`;
    }
    return `
      <table class="ss-mini-table">
        <thead>
          <tr>
            <th>${escapeHTML(t('ss_mini_apt'))}</th>
            ${isMeter ? `<th class="num">${escapeHTML(t('ss_mini_consumption'))}</th>` : ''}
            <th class="num">${escapeHTML(t('ss_mini_pct'))}</th>
            <th class="num">${escapeHTML(t('ss_mini_tenant_amount'))}</th>
            <th class="num">${escapeHTML(t('ss_mini_owner_amount'))}</th>
          </tr>
        </thead>
        <tbody>
          ${rows
            .map(
              (r) => `<tr>
                <td>${escapeHTML(r.apartment_name)}</td>
                ${isMeter ? `<td class="num">${r.consumption != null ? `${Number(r.consumption).toFixed(2)}${unitStr}` : '—'}</td>` : ''}
                <td class="num">${Number(r.percentage || 0).toFixed(1)}%</td>
                <td class="num">${money(r.tenant_amount, true)}</td>
                <td class="num">${money(r.owner_amount, true)}</td>
              </tr>`
            )
            .join('')}
        </tbody>
      </table>`;
  };

  host.innerHTML = `
      <form id="ss-bill-form" class="ss-form" style="margin-bottom:14px">
        <h3 id="ss-bill-title" style="margin-top:0">${escapeHTML(t('ss_new_bill'))}</h3>

        <div class="ss-source-toggle">
          <button type="button" class="ss-pill ${formSource === 'supply' ? 'active' : ''}" data-src="supply" ${bSupplies.length ? '' : 'disabled'}>${escapeHTML(t('ss_source_supply'))}</button>
          <button type="button" class="ss-pill ${formSource === 'adhoc' ? 'active' : ''}" data-src="adhoc">${escapeHTML(t('ss_source_adhoc'))}</button>
        </div>

        <div class="ss-mode-cards">
          <button type="button" class="ss-mode-card active" data-target="profile">
            <div class="ss-mode-card-title">${escapeHTML(t('ss_mode_profile'))}</div>
            <div class="ss-mode-card-desc">${escapeHTML(t('ss_mode_profile_desc'))}</div>
          </button>
          <button type="button" class="ss-mode-card" data-target="apartments">
            <div class="ss-mode-card-title">${escapeHTML(t('ss_mode_apartments'))}</div>
            <div class="ss-mode-card-desc">${escapeHTML(t('ss_mode_apartments_desc'))}</div>
          </button>
          <button type="button" class="ss-mode-card" data-target="owner_only">
            <div class="ss-mode-card-title">${escapeHTML(t('ss_mode_owner_only'))}</div>
            <div class="ss-mode-card-desc">${escapeHTML(t('ss_mode_owner_only_desc'))}</div>
          </button>
        </div>

        <div class="form-grid">
          <label id="ss-supply-wrap" ${formSource === 'supply' ? '' : 'hidden'}>${escapeHTML(t('ss_supply'))}
            <select name="shared_supply_id" id="ss-form-supply">
              ${bSupplies.map((s) => `<option value="${s.id}" ${defaultSupply && s.id === defaultSupply.id ? 'selected' : ''}>${escapeHTML(s.name)} (${modeLabel(s.allocation_mode)})</option>`).join('')}
            </select>
          </label>
          <label id="ss-profile-wrap">${escapeHTML(t('ss_allocation_profile'))}
            <select name="allocation_profile_id" id="ss-form-profile">
              <option value="">${escapeHTML(t('ss_profile_select_ph'))}</option>
              ${bProfiles.map((p) => `<option value="${p.id}">${escapeHTML(p.name)} (${modeLabel(p.allocation_mode)})</option>`).join('')}
            </select>
          </label>
          <label id="ss-owner-apt-wrap" hidden>${escapeHTML(t('ss_owner_apt_optional'))}
            <select name="owner_apartment_id" id="ss-form-owner-apt">
              <option value="">${escapeHTML(t('ss_owner_whole_building'))}</option>
              ${bApts.map((a) => `<option value="${a.id}">${escapeHTML(a.name)}</option>`).join('')}
            </select>
          </label>
          <label id="ss-bill-type-wrap" hidden>${escapeHTML(t('ss_bill_type'))}
            <select name="bill_type">
              <option value="Έναντι">${escapeHTML(t('ss_type_advance'))}</option>
              <option value="Εκκαθαριστικός">${escapeHTML(t('ss_type_final'))}</option>
            </select>
          </label>
          <label>${escapeHTML(t('ss_bill_date'))}<input name="bill_date" type="date" value="${getDefaultDate()}" required></label>
          <label>${escapeHTML(t('ss_billing_month'))}<input name="billing_month" type="number" min="1" max="12" value="${appState.month}" required></label>
          <label>${escapeHTML(t('ss_billing_year'))}<input name="billing_year" type="number" min="2000" max="2100" value="${appState.year}" required></label>
          <label>${escapeHTML(t('ss_amount_eur'))}<input name="amount" class="ss-live-input" type="number" step="0.01" min="0" value="0" required></label>
          <label>${escapeHTML(t('ss_description'))}<input name="description" type="text" placeholder="${escapeHTML(t('ss_description_ph'))}"></label>
          <label>${escapeHTML(t('ss_period_from'))}<input name="period_from" type="date"></label>
          <label>${escapeHTML(t('ss_period_to'))}<input name="period_to" type="date"></label>
          <label>${escapeHTML(t('ss_paid_date'))}<input name="payment_date" type="date"></label>
        </div>

        <div id="ss-apts-panel" class="ss-mode-panel" hidden>
          <div class="form-grid" style="margin-bottom:8px">
            <label>${escapeHTML(t('ss_apt_split_mode'))}
              <select name="apartment_split_mode" id="ss-split-mode">
                <option value="equal">${escapeHTML(t('ss_split_equal'))}</option>
                <option value="general_shares">${escapeHTML(t('ss_split_general_shares'))}</option>
                <option value="heating_shares">${escapeHTML(t('ss_split_heating_shares'))}</option>
                <option value="custom">${escapeHTML(t('ss_split_custom'))}</option>
              </select>
            </label>
          </div>
          <div class="member-grid" id="ss-target-apts-grid">
            ${bApts
              .map(
                (a) => `<div class="member-item">
                  <input type="checkbox" name="tapt_${a.id}" value="${a.id}" class="ss-tapt-chk">
                  <span>${escapeHTML(a.name)}</span>
                  <input type="number" step="0.01" min="0" name="tamt_${a.id}" class="ss-tapt-amt ss-live-input" placeholder="€" style="width:82px;margin-left:auto" hidden>
                </div>`
              )
              .join('')}
          </div>
        </div>

        <div id="ss-flags-row" class="ss-checks-row">
          <label class="ss-check-inline">
            <input type="checkbox" name="track_settlement" id="ss-track-chk">
            <span>${escapeHTML(t('ss_track_settlement'))}</span>
          </label>
          <label class="ss-check-inline">
            <input type="checkbox" name="include_in_monthly_sheet" id="ss-sheet-chk" checked>
            <span>${escapeHTML(t('ss_include_in_sheet'))}</span>
          </label>
        </div>

        <div id="ss-dynamic-fields" class="form-grid"></div>
        <div id="ss-live-preview" class="ss-preview-box" hidden></div>

        <div style="display:flex;gap:8px;margin-top:10px">
          <button type="submit" id="ss-bill-sub" class="btn">${escapeHTML(t('ss_save'))}</button>
          <button type="button" id="ss-bill-can" class="btn btn-secondary" hidden>${escapeHTML(t('ss_cancel'))}</button>
        </div>
      </form>

      ${
        bills.length
          ? `<div class="ss-table-toolbar">
              <span></span>
              <button type="button" id="ss-toggle-all-details" class="btn btn-secondary" data-expanded="0">${escapeHTML(t('ss_expand_all'))}</button>
            </div>`
          : ''
      }
      <div style="overflow-x:auto">
        <table class="data-table ss-card-table">
          <thead>
            <tr>
              <th>${escapeHTML(t('ss_supply'))}</th>
              <th>${escapeHTML(t('ss_description'))}</th>
              <th>${escapeHTML(t('ss_bill_date'))}</th>
              <th>${escapeHTML(t('ss_period'))}</th>
              <th class="num">${escapeHTML(t('ss_amount_eur'))}</th>
              <th class="center">${escapeHTML(t('ss_actions'))}</th>
            </tr>
          </thead>
          <tbody>
            ${
              bills.length
                ? bills
                    .map((b) => {
                      const isMeterBill =
                        b.allocation_mode === 'meter_readings' ||
                        b.bill_type === 'Έναντι' ||
                        b.bill_type === 'Εκκαθαριστικός';
                      const descText = isMeterBill
                        ? [b.bill_type, b.description].filter(Boolean).join(' — ')
                        : b.description || '—';
                      const badges = [];
                      if (b.allocation_target === 'owner_only') {
                        badges.push(`<span class="ss-badge ss-badge-owner">${escapeHTML(t('ss_mode_owner_only'))}</span>`);
                      } else if (b.allocation_target === 'apartments') {
                        badges.push(`<span class="ss-badge ss-badge-apts">${escapeHTML(t('ss_mode_apartments'))}</span>`);
                      }
                      if (b.track_settlement) {
                        badges.push(`<span class="ss-badge ss-badge-track">${escapeHTML(t('ss_track_badge'))}</span>`);
                      }
                      const supLabel = b.supply_name
                        ? `<strong>${escapeHTML(b.supply_name)}</strong>${b.is_oil ? ' ⛽' : ''}`
                        : `<span class="ss-badge ss-badge-adhoc">${escapeHTML(t('ss_source_adhoc'))}</span>`;
                      return `<tr data-bid="${b.id}" class="${state.highlightBillId === b.id ? 'row-highlight' : ''}">
                        <td data-label="${escapeHTML(t('ss_supply'))}">${supLabel} ${badges.join(' ')}</td>
                        <td data-label="${escapeHTML(t('ss_description'))}">${escapeHTML(descText)}</td>
                        <td data-label="${escapeHTML(t('ss_bill_date'))}">${fmtDate(b.bill_date)}</td>
                        <td data-label="${escapeHTML(t('ss_period'))}">${String(b.billing_month).padStart(2, '0')}/${b.billing_year}</td>
                        <td data-label="${escapeHTML(t('ss_amount_eur'))}" class="num"><strong>${money(b.amount)}</strong></td>
                        <td data-label="${escapeHTML(t('ss_actions'))}" class="center" style="white-space:nowrap">
                          <button type="button" class="btn btn-secondary toggle-b" data-id="${b.id}" aria-expanded="false">${escapeHTML(t('ss_details_btn'))} ▾</button>
                          <button type="button" class="btn btn-secondary edit-b" data-id="${b.id}">${escapeHTML(t('ss_edit'))}</button>
                          <button type="button" class="btn btn-danger del-b" data-id="${b.id}">${escapeHTML(t('ss_delete'))}</button>
                        </td>
                      </tr>
                      <tr class="ss-detail-row" data-detail-for="${b.id}" hidden>
                        <td colspan="6">${renderBillDetailTable(b)}</td>
                      </tr>`;
                    })
                    .join('')
                : `<tr><td colspan="6" class="center" style="padding:16px;color:#64748b">${escapeHTML(t('ss_no_bills'))}</td></tr>`
            }
          </tbody>
        </table>
      </div>`;

  const form = host.querySelector('#ss-bill-form');
  const dynBox = host.querySelector('#ss-dynamic-fields');
  const previewBox = host.querySelector('#ss-live-preview');
  const supplyWrap = host.querySelector('#ss-supply-wrap');
  const profileWrap = host.querySelector('#ss-profile-wrap');
  const ownerAptWrap = host.querySelector('#ss-owner-apt-wrap');
  const aptsPanel = host.querySelector('#ss-apts-panel');
  const billTypeWrap = host.querySelector('#ss-bill-type-wrap');
  const flagsRow = host.querySelector('#ss-flags-row');
  const splitModeSel = host.querySelector('#ss-split-mode');

  const getFormSupply = () => {
    if (formSource !== 'supply' || !bSupplies.length) return null;
    const sid = Number(form.elements.shared_supply_id?.value);
    return bSupplies.find((x) => x.id === sid) || bSupplies[0] || null;
  };

  function renderDynamicFields() {
    const sup = getFormSupply();
    let html = '';
    if (sup && sup.is_oil) {
      html += `
        <label>${escapeHTML(t('ss_oil_liters'))}<input name="liters" type="number" step="0.01" min="0" placeholder="0"></label>
        <label>${escapeHTML(t('ss_oil_price_liter'))}<input name="price_per_liter" type="number" step="0.0001" min="0" placeholder="0"></label>
        <label>${escapeHTML(t('ss_oil_level_before'))}<input name="level_before_cm" type="number" step="0.1" min="0" placeholder="cm"></label>
        <label>${escapeHTML(t('ss_oil_level_after'))}<input name="level_after_cm" type="number" step="0.1" min="0" placeholder="cm"></label>`;
    }
    if (sup && isMeterSupply(sup) && allocTarget === 'profile') {
      const members = getSupplyMembers(sup);
      const unitSuffix = sup.unit_name ? ` (${escapeHTML(sup.unit_name)})` : '';
      html += members
        .map(
          (m) => `<label>${escapeHTML(t('ss_reading_for'))} ${escapeHTML(m.apartment_name)}${unitSuffix}
            <input name="m_${m.apartment_id}" class="ss-live-input" type="number" step="0.01" value="0">
          </label>`
        )
        .join('');
    }
    dynBox.innerHTML = html;
    dynBox.querySelectorAll('.ss-live-input, input[name="liters"]').forEach((inp) =>
      inp.addEventListener('input', updateLivePreview)
    );
  }

  function syncCustomAmountInputs() {
    const isCustom = splitModeSel.value === 'custom';
    form.querySelectorAll('.ss-tapt-amt').forEach((inp) => {
      const aid = inp.name.replace('tamt_', '');
      const chk = form.elements[`tapt_${aid}`];
      inp.hidden = !(isCustom && chk?.checked);
    });
  }

  function syncFormVisibility(autoPickProfile = false) {
    form.querySelectorAll('[data-src]').forEach((b) =>
      b.classList.toggle('active', b.dataset.src === formSource)
    );
    form.querySelectorAll('[data-target]').forEach((c) =>
      c.classList.toggle('active', c.dataset.target === allocTarget)
    );
    supplyWrap.hidden = formSource !== 'supply';
    profileWrap.hidden = allocTarget !== 'profile';
    aptsPanel.hidden = allocTarget !== 'apartments';
    ownerAptWrap.hidden = allocTarget !== 'owner_only';
    flagsRow.hidden = allocTarget === 'owner_only';

    const sup = getFormSupply();
    billTypeWrap.hidden = !(sup && isMeterSupply(sup) && allocTarget === 'profile');

    if (autoPickProfile && sup) {
      if (sup.allocation_profile_id) form.elements.allocation_profile_id.value = String(sup.allocation_profile_id);
      form.elements.include_in_monthly_sheet.checked = sup.include_in_monthly_sheet !== false;
      if (sup.is_oil) form.elements.track_settlement.checked = true;
    }
    syncCustomAmountInputs();
    renderDynamicFields();
    updateLivePreview();
  }

  function updateLivePreview() {
    const amount = Number(form.elements.amount.value || 0);
    const sup = getFormSupply();
    if (sup?.is_oil && form.elements.liters && form.elements.price_per_liter) {
      const liters = Number(form.elements.liters.value || 0);
      if (liters > 0 && amount > 0 && !form.elements.price_per_liter.dataset.manual) {
        form.elements.price_per_liter.value = (amount / liters).toFixed(4);
      }
    }
    if (!(amount > 0)) {
      previewBox.hidden = true;
      previewBox.innerHTML = '';
      return;
    }
    if (allocTarget === 'owner_only') {
      const aptId = Number(form.elements.owner_apartment_id.value || 0);
      const aptObj = bApts.find((a) => a.id === aptId);
      const label = aptObj ? aptObj.name : t('ss_owner_whole_building');
      previewBox.hidden = false;
      previewBox.innerHTML = `<strong>${escapeHTML(t('ss_live_preview'))}</strong>
        <div class="ss-preview-grid"><span class="ss-preview-chip"><strong>${escapeHTML(t('ss_mode_owner_only'))} (${escapeHTML(label)}):</strong> 100% · ${money(amount)}</span></div>`;
      return;
    }

    let items = [];
    if (allocTarget === 'apartments') {
      const chosen = bApts.filter((a) => form.elements[`tapt_${a.id}`]?.checked);
      if (!chosen.length) {
        previewBox.hidden = true;
        return;
      }
      const mode = splitModeSel.value;
      if (mode === 'custom') {
        items = chosen.map((a) => {
          const val = Math.max(0, Number(form.elements[`tamt_${a.id}`]?.value || 0));
          return { name: a.name, pct: amount > 0 ? (val / amount) * 100 : 0, eur: val };
        });
      } else {
        const weights = chosen.map((a) => ({
          name: a.name,
          w: mode === 'general_shares' ? Number(a.general_shares || 0) : mode === 'heating_shares' ? Number(a.heating_shares || 0) : 1,
        }));
        const tot = weights.reduce((acc, x) => acc + x.w, 0);
        items = weights.map((x) => {
          const pct = tot > 0 ? (x.w / tot) * 100 : 100 / weights.length;
          return { name: x.name, pct, eur: (amount * pct) / 100 };
        });
      }
    } else {
      const profId = Number(form.elements.allocation_profile_id.value || 0);
      const prof = bProfiles.find((p) => p.id === profId) || null;
      const members = prof?.members?.length
        ? prof.members.map((m) => ({ apartment_id: m.apartment_id, apartment_name: m.apartment_name, fixed_percentage: m.share_value }))
        : getSupplyMembers(sup);
      if (!members.length) {
        previewBox.hidden = true;
        return;
      }
      const isMeter = Boolean(sup && isMeterSupply(sup));
      const weights = members.map((m) => ({
        name: m.apartment_name,
        w: isMeter ? Math.max(0, Number(form.elements[`m_${m.apartment_id}`]?.value || 0)) : Math.max(0, Number(m.fixed_percentage || 0)),
      }));
      const tot = weights.reduce((acc, x) => acc + x.w, 0);
      items = weights.map((x) => {
        const pct = tot > 0 ? (x.w / tot) * 100 : 100 / weights.length;
        return { name: x.name, pct, eur: (amount * pct) / 100 };
      });
    }

    const chips = items
      .map((x) => `<span class="ss-preview-chip"><strong>${escapeHTML(x.name)}:</strong> ${x.pct.toFixed(1)}% · ${money(x.eur)}</span>`)
      .join('');
    previewBox.hidden = false;
    previewBox.innerHTML = `<strong>${escapeHTML(t('ss_live_preview'))}</strong><div class="ss-preview-grid">${chips}</div>`;
  }

  form.querySelectorAll('[data-src]').forEach((btn) =>
    btn.addEventListener('click', () => {
      formSource = btn.dataset.src;
      syncFormVisibility(formSource === 'supply');
    })
  );
  form.querySelectorAll('[data-target]').forEach((card) =>
    card.addEventListener('click', () => {
      allocTarget = card.dataset.target;
      syncFormVisibility(false);
    })
  );
  form.querySelector('#ss-form-supply')?.addEventListener('change', () => syncFormVisibility(true));
  form.querySelector('#ss-form-profile')?.addEventListener('change', updateLivePreview);
  form.querySelector('#ss-form-owner-apt')?.addEventListener('change', updateLivePreview);
  splitModeSel.addEventListener('change', () => { syncCustomAmountInputs(); updateLivePreview(); });
  form.querySelectorAll('.ss-tapt-chk').forEach((chk) =>
    chk.addEventListener('change', () => { syncCustomAmountInputs(); updateLivePreview(); })
  );
  form.querySelectorAll('.ss-live-input').forEach((inp) => inp.addEventListener('input', updateLivePreview));

  const applyPrefill = (tpl) => {
    if (!tpl) return;
    activeRecurringRuleId = tpl.recurring_rule_id || tpl.rule_id || null;
    formSource = tpl.shared_supply_id ? 'supply' : 'adhoc';
    allocTarget = tpl.allocation_target || 'profile';
    if (tpl.shared_supply_id && form.elements.shared_supply_id) {
      form.elements.shared_supply_id.value = String(tpl.shared_supply_id);
    }
    if (tpl.allocation_profile_id && form.elements.allocation_profile_id) {
      form.elements.allocation_profile_id.value = String(tpl.allocation_profile_id);
    }
    if (tpl.owner_apartment_id && form.elements.owner_apartment_id) {
      form.elements.owner_apartment_id.value = String(tpl.owner_apartment_id);
    }
    if (tpl.apartment_split_mode) splitModeSel.value = tpl.apartment_split_mode;
    const tIds = new Set((tpl.target_apartment_ids || []).map(Number));
    form.querySelectorAll('.ss-tapt-chk').forEach((c) => { c.checked = tIds.has(Number(c.value)); });
    form.elements.amount.value = tpl.amount ?? 0;
    form.elements.description.value = tpl.description || '';
    form.elements.billing_year.value = tpl.billing_year || appState.year;
    form.elements.billing_month.value = tpl.billing_month || appState.month;
    form.elements.bill_date.value = getDefaultDate();
    form.elements.track_settlement.checked = Boolean(tpl.track_settlement);
    form.elements.include_in_monthly_sheet.checked = tpl.include_in_monthly_sheet !== false;
    syncFormVisibility(false);
    form.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  };

  syncFormVisibility(formSource === 'supply');
  if (state.prefillExpense) {
    applyPrefill(state.prefillExpense);
    state.prefillExpense = null;
  }

  if (state.highlightBillId) {
    const hiRow = host.querySelector(`tr[data-bid="${state.highlightBillId}"]`);
    if (hiRow) hiRow.scrollIntoView({ behavior: 'smooth', block: 'center' });
    state.highlightBillId = null;
  }

  const syncToggleAllBtn = () => {
    const allBtn = host.querySelector('#ss-toggle-all-details');
    if (!allBtn) return;
    const detailRows = [...host.querySelectorAll('tr.ss-detail-row')];
    const allOpen = detailRows.length > 0 && detailRows.every((r) => !r.hidden);
    allBtn.dataset.expanded = allOpen ? '1' : '0';
    allBtn.textContent = allOpen ? t('ss_collapse_all') : t('ss_expand_all');
  };

  host.querySelectorAll('.toggle-b').forEach((btn) =>
    btn.addEventListener('click', () => {
      const detailRow = host.querySelector(`tr.ss-detail-row[data-detail-for="${btn.dataset.id}"]`);
      if (!detailRow) return;
      const nextOpen = detailRow.hidden;
      detailRow.hidden = !nextOpen;
      btn.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
      btn.textContent = `${t('ss_details_btn')} ${nextOpen ? '▴' : '▾'}`;
      syncToggleAllBtn();
    })
  );

  host.querySelector('#ss-toggle-all-details')?.addEventListener('click', (e) => {
    const openAll = e.currentTarget.dataset.expanded !== '1';
    host.querySelectorAll('tr.ss-detail-row').forEach((r) => { r.hidden = !openAll; });
    host.querySelectorAll('.toggle-b').forEach((btn) => {
      btn.setAttribute('aria-expanded', openAll ? 'true' : 'false');
      btn.textContent = `${t('ss_details_btn')} ${openAll ? '▴' : '▾'}`;
    });
    syncToggleAllBtn();
  });

  const resetForm = () => {
    state.editingBillId = null;
    activeRecurringRuleId = null;
    form.reset();
    form.elements.bill_date.value = getDefaultDate();
    form.elements.billing_month.value = appState.month;
    form.elements.billing_year.value = appState.year;
    form.elements.amount.value = '0';
    formSource = defaultSupply ? 'supply' : 'adhoc';
    allocTarget = 'profile';
    if (defaultSupply && form.elements.shared_supply_id) {
      form.elements.shared_supply_id.value = String(defaultSupply.id);
    }
    syncFormVisibility(formSource === 'supply');
    host.querySelector('#ss-bill-title').textContent = t('ss_new_bill');
    host.querySelector('#ss-bill-sub').textContent = t('ss_save');
    host.querySelector('#ss-bill-can').hidden = true;
    host.querySelectorAll('tr').forEach((r) => r.classList.remove('row-highlight'));
  };

  host.querySelector('#ss-bill-can').addEventListener('click', resetForm);

  host.querySelectorAll('.edit-b').forEach((btn) =>
    btn.addEventListener('click', () => {
      const b = bills.find((x) => String(x.id) === btn.dataset.id);
      if (!b) return;
      state.editingBillId = b.id;
      activeRecurringRuleId = b.recurring_rule_id || null;
      formSource = b.shared_supply_id ? 'supply' : 'adhoc';
      allocTarget = b.allocation_target || 'profile';
      if (b.shared_supply_id && form.elements.shared_supply_id) {
        form.elements.shared_supply_id.value = String(b.shared_supply_id);
      }
      form.elements.allocation_profile_id.value = b.allocation_profile_id ? String(b.allocation_profile_id) : '';
      form.elements.owner_apartment_id.value = b.owner_apartment_id ? String(b.owner_apartment_id) : '';
      splitModeSel.value = b.apartment_split_mode || 'equal';

      const allocByApt = new Map((b.allocations || []).map((a) => [a.apartment_id, a]));
      form.querySelectorAll('.ss-tapt-chk').forEach((c) => {
        const aid = Number(c.value);
        c.checked = allocTarget === 'apartments' && allocByApt.has(aid);
        const amtInp = form.elements[`tamt_${aid}`];
        if (amtInp) amtInp.value = allocByApt.has(aid) ? Number(allocByApt.get(aid).amount || 0) : '';
      });

      syncFormVisibility(false);
      if (form.elements.bill_type && (b.bill_type === 'Έναντι' || b.bill_type === 'Εκκαθαριστικός')) {
        form.elements.bill_type.value = b.bill_type;
      }
      form.elements.bill_date.value = b.bill_date || getDefaultDate();
      form.elements.billing_month.value = b.billing_month || appState.month;
      form.elements.billing_year.value = b.billing_year || appState.year;
      form.elements.amount.value = b.amount ?? 0;
      form.elements.description.value = b.description || '';
      form.elements.period_from.value = b.period_from || '';
      form.elements.period_to.value = b.period_to || '';
      form.elements.payment_date.value = b.payment_date || '';
      form.elements.track_settlement.checked = Boolean(b.track_settlement);
      form.elements.include_in_monthly_sheet.checked = Boolean(b.include_in_monthly_sheet);

      if (form.elements.liters) form.elements.liters.value = b.liters ?? '';
      if (form.elements.price_per_liter) form.elements.price_per_liter.value = b.price_per_liter ?? '';
      if (form.elements.level_before_cm) form.elements.level_before_cm.value = b.level_before_cm ?? '';
      if (form.elements.level_after_cm) form.elements.level_after_cm.value = b.level_after_cm ?? '';
      (b.breakdown || []).forEach((x) => {
        if (form.elements[`m_${x.apartment_id}`]) form.elements[`m_${x.apartment_id}`].value = x.meter_reading ?? 0;
      });

      updateLivePreview();
      host.querySelector('#ss-bill-title').textContent = `${t('ss_edit_bill')} (${fmtDate(b.bill_date)})`;
      host.querySelector('#ss-bill-sub').textContent = t('ss_save_changes');
      host.querySelector('#ss-bill-can').hidden = false;
      host.querySelectorAll('tr[data-bid]').forEach((tr) =>
        tr.classList.toggle('row-highlight', tr.dataset.bid === String(b.id))
      );
      form.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    })
  );

  host.querySelectorAll('.del-b').forEach((btn) =>
    btn.addEventListener('click', async () => {
      if (!confirm(t('ss_confirm_delete_bill'))) return;
      await api(`/api/shared-supply-bills/${btn.dataset.id}`, { method: 'DELETE' });
      window.refreshHeaderKpis?.(true);
      await refreshUnsettledBadge();
      refreshDailyTab();
    })
  );

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const sup = getFormSupply();
    const fd = new FormData(form);
    const amount = Number(fd.get('amount') || 0);
    const isMeter = Boolean(sup && isMeterSupply(sup) && allocTarget === 'profile');

    const payload = {
      building_id: state.selectedBuildingId,
      shared_supply_id: sup ? sup.id : null,
      allocation_target: allocTarget,
      allocation_profile_id: allocTarget === 'profile' && fd.get('allocation_profile_id') ? Number(fd.get('allocation_profile_id')) : null,
      apartment_split_mode: allocTarget === 'apartments' ? splitModeSel.value : null,
      owner_apartment_id: allocTarget === 'owner_only' && fd.get('owner_apartment_id') ? Number(fd.get('owner_apartment_id')) : null,
      include_in_monthly_sheet: allocTarget === 'owner_only' ? false : form.elements.include_in_monthly_sheet.checked,
      track_settlement: allocTarget === 'owner_only' ? false : form.elements.track_settlement.checked,
      recurring_rule_id: activeRecurringRuleId,
      bill_type: isMeter ? fd.get('bill_type') || 'Έναντι' : sup ? 'Τακτικός' : 'Έκτακτος',
      bill_date: fd.get('bill_date'),
      billing_year: Number(fd.get('billing_year') || appState.year),
      billing_month: Number(fd.get('billing_month') || appState.month),
      description: fd.get('description') || null,
      period_from: fd.get('period_from') || null,
      period_to: fd.get('period_to') || null,
      payment_date: fd.get('payment_date') || null,
      amount,
      readings: [],
    };

    if (allocTarget === 'apartments') {
      const chosen = bApts.filter((a) => form.elements[`tapt_${a.id}`]?.checked);
      if (!chosen.length) {
        alert(t('ss_select_at_least_one_apt'));
        return;
      }
      if (splitModeSel.value === 'custom') {
        payload.allocations = chosen.map((a) => {
          const val = Math.max(0, Number(form.elements[`tamt_${a.id}`]?.value || 0));
          return { apartment_id: a.id, percentage: amount > 0 ? Number(((val / amount) * 100).toFixed(4)) : 0, amount: val, owner_amount: 0 };
        });
      } else {
        payload.target_apartment_ids = chosen.map((a) => a.id);
      }
    } else if (isMeter) {
      payload.readings = getSupplyMembers(sup).map((m) => ({
        apartment_id: m.apartment_id,
        meter_reading: Number(fd.get(`m_${m.apartment_id}`) || 0),
      }));
    }

    if (sup?.is_oil) {
      if (fd.get('liters')) payload.liters = Number(fd.get('liters'));
      if (fd.get('price_per_liter')) payload.price_per_liter = Number(fd.get('price_per_liter'));
      if (fd.get('level_before_cm')) payload.level_before_cm = Number(fd.get('level_before_cm'));
      if (fd.get('level_after_cm')) payload.level_after_cm = Number(fd.get('level_after_cm'));
    }

    try {
      await api(
        state.editingBillId ? `/api/shared-supply-bills/${state.editingBillId}` : '/api/shared-supply-bills',
        {
          method: state.editingBillId ? 'PUT' : 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        }
      );
      resetForm();
      window.refreshHeaderKpis?.(true);
      await refreshUnsettledBadge();
      refreshDailyTab();
    } catch (err) {
      alert(err.message);
    }
  });
}
