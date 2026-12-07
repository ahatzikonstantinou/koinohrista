/* Υπο-tab Πετρελαίου: Δεξαμενή, Προκαταβολές, Συμμετοχή Νέου Ενοίκου & Επιστροφή Αποχωρήσαντα — Vanilla JS ES6 */
import { t } from '../../i18n.js?v=2';
import { escapeHTML } from '../../utils.js';

function fmtTpl(key, vars = {}) {
  let s = t(key);
  Object.entries(vars).forEach(([k, v]) => {
    s = s.replace(`{${k}}`, String(v));
  });
  return s;
}

export async function renderOilTankSubTab(host, ctx) {
  const { state, api, money, fmtDate, getDefaultDate } = ctx;
  const [purchases, oilPayments, tankBalances, allLeases] = await Promise.all([
    api(`/api/oil/purchases?building_id=${state.selectedBuildingId}`),
    api('/api/oil/payments'),
    api('/api/oil/tank-balances'),
    api('/api/leases/history').catch(() => []),
  ]);

  const bApts = state.apartments.filter((a) => a.building_id === state.selectedBuildingId);
  const bAptIds = new Set(bApts.map((a) => a.id));
  const aptName = (id) => bApts.find((a) => a.id === id)?.name || `#${id}`;
  const purchLabel = (id) => {
    const p = purchases.find((x) => x.id === id);
    return p ? `${fmtDate(p.purchase_date)} (${p.liters} lt · ${money(p.total_cost)})` : `#${id}`;
  };

  const bPayments = oilPayments.filter((p) => bAptIds.has(p.apartment_id));
  const bTanks = tankBalances.filter((x) => !x.apartment_id || bAptIds.has(x.apartment_id));
  const bLeases = (allLeases || [])
    .filter((l) => bAptIds.has(l.apartment_id))
    .sort((a, b) => {
      // Ended leases first, then most recent start_date
      const aEnded = a.end_date ? 1 : 0;
      const bEnded = b.end_date ? 1 : 0;
      if (aEnded !== bEnded) return bEnded - aEnded;
      return String(b.start_date || '').localeCompare(String(a.start_date || ''));
    });
  const refundedLeases = bLeases.filter((l) => Number(l.oil_refund_amount || 0) > 0);
  const leaseLabel = (l) => {
    const endTxt = l.end_date ? fmtDate(l.end_date) : t('ten_status_open');
    return `${aptName(l.apartment_id)} · ${l.tenant_name} (${fmtDate(l.start_date)} – ${endTxt})`;
  };

  const defaultDate = getDefaultDate();

  host.innerHTML = `
      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:14px;margin-bottom:14px">
        <div class="card ss-form">
          <h3 style="margin-top:0">${escapeHTML(t('oil_tank_part_title'))}</h3>
          <p class="muted" style="font-size:0.84rem;margin-top:-6px">${escapeHTML(t('oil_tank_part_hint'))}</p>
          <form id="oil-part-form">
            <div class="form-grid">
              <label>${escapeHTML(t('ss_apartment'))}
                <select name="apartment_id" id="oil-part-apt" required>
                  ${bApts.map((a) => `<option value="${a.id}">${escapeHTML(a.name)}</option>`).join('')}
                </select>
              </label>
              <label>${escapeHTML(t('ss_date'))}<input name="bill_date" type="date" value="${defaultDate}" required></label>
              <label>${escapeHTML(t('oil_tank_rem_liters'))}<input name="remaining_liters" id="oil-part-liters" type="number" step="0.01" min="0" placeholder="${escapeHTML(t('oil_tank_auto_calc_ph'))}"></label>
              <label>${escapeHTML(t('oil_tank_price_per_liter'))}<input name="price_per_liter" id="oil-part-price" type="number" step="0.0001" min="0" placeholder="${escapeHTML(t('oil_tank_auto_calc_ph'))}"></label>
              <label>${escapeHTML(t('oil_tank_custom_amount'))}<input name="amount" id="oil-part-amount" type="number" step="0.01" min="0.01" placeholder="${escapeHTML(t('oil_tank_auto_calc_ph'))}"></label>
              <label>${escapeHTML(t('oil_tank_bill_desc'))}<input name="description" type="text"></label>
              <label>${escapeHTML(t('ss_notes'))}<input name="notes" type="text"></label>
            </div>
            <div id="oil-part-preview" class="ss-mode-panel" style="font-size:0.84rem">—</div>
            <div class="ss-checks-row">
              <label class="ss-check-inline">
                <input type="checkbox" name="include_in_monthly_sheet">
                <span>${escapeHTML(t('oil_tank_include_sheet'))}</span>
              </label>
            </div>
            <button type="submit" class="btn primary">${escapeHTML(t('oil_tank_create_bill'))}</button>
          </form>
        </div>

        <div class="card ss-form">
          <h3 style="margin-top:0">${escapeHTML(t('oil_tank_refund_title'))}</h3>
          <p class="muted" style="font-size:0.84rem;margin-top:-6px">${escapeHTML(t('oil_tank_refund_hint'))}</p>
          ${
            bLeases.length
              ? `<form id="oil-refund-form">
                  <div class="form-grid">
                    <label style="grid-column:1/-1">${escapeHTML(t('oil_tank_select_lease'))}
                      <select name="lease_id" id="oil-refund-lease" required>
                        ${bLeases.map((l) => `<option value="${l.id}" data-apt="${l.apartment_id}">${escapeHTML(leaseLabel(l))}</option>`).join('')}
                      </select>
                    </label>
                    <label>${escapeHTML(t('oil_tank_rem_liters'))}<input id="oil-refund-liters" type="number" step="0.01" min="0" placeholder="${escapeHTML(t('oil_tank_auto_calc_ph'))}"></label>
                    <label>${escapeHTML(t('oil_tank_price_per_liter'))}<input id="oil-refund-price" type="number" step="0.0001" min="0" placeholder="${escapeHTML(t('oil_tank_auto_calc_ph'))}"></label>
                    <label>${escapeHTML(t('oil_tank_refund_amount'))}<input name="refund_amount" id="oil-refund-amount" type="number" step="0.01" min="0" value="0" required></label>
                    <label>${escapeHTML(t('oil_tank_refund_date'))}<input name="refund_date" type="date" value="${defaultDate}" required></label>
                    <label>${escapeHTML(t('ss_notes'))}<input name="notes" type="text"></label>
                  </div>
                  <div id="oil-refund-preview" class="ss-mode-panel" style="font-size:0.84rem">—</div>
                  <div style="display:flex;gap:8px;flex-wrap:wrap">
                    <button type="submit" class="btn primary">${escapeHTML(t('oil_tank_record_refund'))}</button>
                    <button type="button" class="btn secondary" id="oil-refund-apply-btn">${escapeHTML(t('oil_tank_use_preview'))}</button>
                  </div>
                </form>`
              : `<p class="muted">${escapeHTML(t('oil_tank_no_leases'))}</p>`
          }
          ${
            refundedLeases.length
              ? `<h4 style="margin:14px 0 6px;font-size:0.9rem">${escapeHTML(t('oil_tank_refunds_list'))}</h4>
                 <table class="data-table ss-card-table">
                   <thead><tr><th>${escapeHTML(t('ss_apartment'))}</th><th>${escapeHTML(t('oil_tank_tenant_name'))}</th><th>${escapeHTML(t('oil_tank_refund_date'))}</th><th class="num">${escapeHTML(t('oil_tank_refund_amount'))}</th></tr></thead>
                   <tbody>
                     ${refundedLeases
                       .map(
                         (l) => `<tr>
                           <td data-label="${escapeHTML(t('ss_apartment'))}">${escapeHTML(aptName(l.apartment_id))}</td>
                           <td data-label="${escapeHTML(t('oil_tank_tenant_name'))}">${escapeHTML(l.tenant_name)}</td>
                           <td data-label="${escapeHTML(t('oil_tank_refund_date'))}">${fmtDate(l.oil_refund_date)}</td>
                           <td data-label="${escapeHTML(t('oil_tank_refund_amount'))}" class="num"><strong>${money(l.oil_refund_amount)}</strong></td>
                         </tr>`
                       )
                       .join('')}
                   </tbody>
                 </table>`
              : ''
          }
        </div>
      </div>

      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:14px">
        <div class="card ss-form">
          <h3 style="margin-top:0">${escapeHTML(t('ss_oil_tank_title'))}</h3>
          <form id="oil-tank-form">
            <div class="form-grid">
              <label>${escapeHTML(t('ss_oil_purchase'))}
                <select name="oil_purchase_id" id="ot-purchase" required>
                  ${purchases.map((p) => `<option value="${p.id}" data-price="${p.price_per_liter}">${escapeHTML(purchLabel(p.id))}</option>`).join('')}
                </select>
              </label>
              <label>${escapeHTML(t('ss_apartment'))}
                <select name="apartment_id" id="ot-apt" required>
                  ${bApts.map((a) => `<option value="${a.id}">${escapeHTML(a.name)}</option>`).join('')}
                </select>
              </label>
              <label>${escapeHTML(t('ss_date'))}<input name="measurement_date" type="date" value="${defaultDate}" required></label>
              <label>${escapeHTML(t('ss_tank_cm'))}<input name="remaining_cm" id="ot-cm" type="number" step="0.1" min="0" value="0" required></label>
              <label>${escapeHTML(t('oil_tank_rem_liters'))}<input name="remaining_liters" id="ot-liters" type="number" step="0.01" min="0" value="0" required></label>
              <label>${escapeHTML(t('oil_tank_rem_value'))}<input name="remaining_value" id="ot-value" type="number" step="0.01" min="0" value="0" required></label>
              <label>${escapeHTML(t('oil_tank_tenant_name'))}<input name="tenant_name" id="ot-tenant" type="text" required></label>
              <label>${escapeHTML(t('oil_tank_pct'))}<input name="percentage" id="ot-pct" type="number" step="0.01" min="0" value="0" required></label>
              <label>${escapeHTML(t('oil_tank_charge'))}<input name="charge_amount" id="ot-charge" type="number" step="0.01" min="0" value="0" required></label>
              <label>${escapeHTML(t('ss_paid_date'))}<input name="paid_date" type="date"></label>
            </div>
            <button type="submit" class="btn">${escapeHTML(t('ss_add'))}</button>
          </form>
          <table class="data-table ss-card-table" style="margin-top:12px">
            <thead>
              <tr>
                <th>${escapeHTML(t('ss_date'))}</th>
                <th>${escapeHTML(t('ss_apartment'))}</th>
                <th class="num">cm</th>
                <th class="num">lt</th>
                <th class="num">${escapeHTML(t('oil_tank_charge'))}</th>
                <th class="center">${escapeHTML(t('ss_actions'))}</th>
              </tr>
            </thead>
            <tbody>
              ${
                bTanks.length
                  ? bTanks
                      .map(
                        (x) => `<tr>
                          <td data-label="${escapeHTML(t('ss_date'))}">${fmtDate(x.measurement_date)}</td>
                          <td data-label="${escapeHTML(t('ss_apartment'))}">${x.apartment_id ? escapeHTML(aptName(x.apartment_id)) : '—'}${x.tenant_name ? ` <small class="muted">(${escapeHTML(x.tenant_name)})</small>` : ''}</td>
                          <td data-label="cm" class="num">${Number(x.remaining_cm ?? 0).toFixed(1)}</td>
                          <td data-label="lt" class="num">${Number(x.remaining_liters ?? 0).toFixed(1)}</td>
                          <td data-label="${escapeHTML(t('oil_tank_charge'))}" class="num"><strong>${money(x.charge_amount)}</strong></td>
                          <td data-label="${escapeHTML(t('ss_actions'))}" class="center">
                            <button type="button" class="btn btn-danger del-ot" data-id="${x.id}">${escapeHTML(t('ss_delete'))}</button>
                          </td>
                        </tr>`
                      )
                      .join('')
                  : `<tr><td colspan="6" class="center" style="color:#64748b">${escapeHTML(t('ss_no_records'))}</td></tr>`
              }
            </tbody>
          </table>
        </div>

        <div class="card ss-form">
          <h3 style="margin-top:0">${escapeHTML(t('ss_oil_advances_title'))}</h3>
          <form id="oil-pay-form">
            <div class="form-grid">
              <label>${escapeHTML(t('ss_oil_purchase'))}
                <select name="oil_purchase_id" required>
                  ${purchases.map((p) => `<option value="${p.id}">${escapeHTML(purchLabel(p.id))}</option>`).join('')}
                </select>
              </label>
              <label>${escapeHTML(t('ss_apartment'))}
                <select name="apartment_id" required>
                  ${bApts.map((a) => `<option value="${a.id}">${escapeHTML(a.name)}</option>`).join('')}
                </select>
              </label>
              <label>${escapeHTML(t('ss_date'))}<input name="payment_date" type="date" value="${defaultDate}" required></label>
              <label>${escapeHTML(t('ss_amount_eur'))}<input name="amount" type="number" step="0.01" required></label>
              <label>${escapeHTML(t('ss_notes'))}<input name="notes" type="text"></label>
            </div>
            <button type="submit" class="btn">${escapeHTML(t('ss_add'))}</button>
          </form>
          <table class="data-table ss-card-table" style="margin-top:12px">
            <thead><tr><th>${escapeHTML(t('ss_date'))}</th><th>${escapeHTML(t('ss_apartment'))}</th><th class="num">${escapeHTML(t('ss_amount_eur'))}</th><th class="center">${escapeHTML(t('ss_actions'))}</th></tr></thead>
            <tbody>
              ${
                bPayments.length
                  ? bPayments
                      .map(
                        (p) => `<tr>
                          <td data-label="${escapeHTML(t('ss_date'))}">${fmtDate(p.payment_date)}</td>
                          <td data-label="${escapeHTML(t('ss_apartment'))}">${escapeHTML(aptName(p.apartment_id))}</td>
                          <td data-label="${escapeHTML(t('ss_amount_eur'))}" class="num"><strong>${money(p.amount)}</strong></td>
                          <td data-label="${escapeHTML(t('ss_actions'))}" class="center">
                            <button type="button" class="btn btn-danger del-op" data-id="${p.id}">${escapeHTML(t('ss_delete'))}</button>
                          </td>
                        </tr>`
                      )
                      .join('')
                  : `<tr><td colspan="4" class="center" style="color:#64748b">${escapeHTML(t('ss_no_records'))}</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </div>`;

  // Helper to fetch & render tank-share-preview
  async function fetchPreview(aptId, litersVal, priceVal) {
    if (!aptId) return null;
    const qs = new URLSearchParams({
      building_id: String(state.selectedBuildingId),
      apartment_id: String(aptId),
    });
    if (litersVal !== '' && litersVal != null) qs.set('remaining_liters', String(litersVal));
    if (priceVal !== '' && priceVal != null) qs.set('price_per_liter', String(priceVal));
    return api(`/api/oil/tank-share-preview?${qs.toString()}`);
  }

  function renderPreviewHTML(p) {
    if (!p) return '—';
    const lastInfo = [
      p.last_purchase_date ? fmtDate(p.last_purchase_date) : '—',
      p.last_measurement_date ? fmtDate(p.last_measurement_date) : '—',
    ].join(' / ');
    return `
      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:6px">
        <div><strong>${escapeHTML(t('oil_tank_tenant_name'))}:</strong> ${escapeHTML(p.tenant_name)}</div>
        <div><strong>${escapeHTML(t('oil_tank_preview_shares'))}:</strong> ${Number(p.heating_shares).toFixed(2)} / ${Number(p.total_heating_shares).toFixed(2)} (${Number(p.percentage).toFixed(2)}%)</div>
        <div><strong>${escapeHTML(t('oil_tank_preview_tank'))}:</strong> ${Number(p.remaining_liters).toFixed(2)} lt × ${Number(p.price_per_liter).toFixed(4)} € = ${money(p.remaining_value)}</div>
        <div><strong>${escapeHTML(t('oil_tank_preview_share'))}:</strong> <span style="color:#1d4ed8;font-weight:700">${money(p.share_amount)}</span></div>
        <div class="muted" style="grid-column:1/-1;font-size:0.78rem">${escapeHTML(t('oil_tank_preview_last_info'))}: ${escapeHTML(lastInfo)}</div>
      </div>`;
  }

  // 1. New Tenant Participation preview & submit
  const partApt = host.querySelector('#oil-part-apt');
  const partLiters = host.querySelector('#oil-part-liters');
  const partPrice = host.querySelector('#oil-part-price');
  const partPreviewEl = host.querySelector('#oil-part-preview');

  async function refreshPartPreview() {
    if (!partApt?.value) return;
    try {
      const p = await fetchPreview(partApt.value, partLiters.value, partPrice.value);
      partPreviewEl.innerHTML = renderPreviewHTML(p);
    } catch (err) {
      partPreviewEl.innerHTML = `<span style="color:#dc2626">${escapeHTML(err.message)}</span>`;
    }
  }
  [partApt, partLiters, partPrice].forEach((el) => el?.addEventListener('change', refreshPartPreview));
  refreshPartPreview();

  host.querySelector('#oil-part-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const payload = {
      building_id: state.selectedBuildingId,
      apartment_id: Number(fd.get('apartment_id')),
      bill_date: fd.get('bill_date'),
      include_in_monthly_sheet: Boolean(fd.get('include_in_monthly_sheet')),
      description: String(fd.get('description') || '').trim() || null,
      notes: String(fd.get('notes') || '').trim() || null,
    };
    if (fd.get('remaining_liters') !== '') payload.remaining_liters = Number(fd.get('remaining_liters'));
    if (fd.get('price_per_liter') !== '') payload.price_per_liter = Number(fd.get('price_per_liter'));
    if (fd.get('amount') !== '') payload.amount = Number(fd.get('amount'));

    try {
      const res = await api('/api/oil/new-tenant-participation', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      alert(fmtTpl('oil_tank_part_created', { id: res.bill_id, amount: money(res.amount) }));
      if (typeof ctx.refreshUnsettledBadge === 'function') ctx.refreshUnsettledBadge();
      window.refreshHeaderKpis?.(true);
      renderOilTankSubTab(host, ctx);
    } catch (err) {
      alert(err.message);
    }
  });

  // 2. Departed Tenant Oil Refund preview & submit
  const refLease = host.querySelector('#oil-refund-lease');
  const refLiters = host.querySelector('#oil-refund-liters');
  const refPrice = host.querySelector('#oil-refund-price');
  const refAmount = host.querySelector('#oil-refund-amount');
  const refPreviewEl = host.querySelector('#oil-refund-preview');
  let lastRefundPreview = null;

  async function refreshRefundPreview(autoFill = false) {
    const opt = refLease?.selectedOptions?.[0];
    const aptId = opt?.dataset?.apt;
    if (!aptId) return;
    try {
      const p = await fetchPreview(aptId, refLiters.value, refPrice.value);
      lastRefundPreview = p;
      refPreviewEl.innerHTML = renderPreviewHTML(p);
      if (autoFill && p && refAmount) {
        refAmount.value = Number(p.share_amount || 0).toFixed(2);
      }
    } catch (err) {
      refPreviewEl.innerHTML = `<span style="color:#dc2626">${escapeHTML(err.message)}</span>`;
    }
  }
  if (refLease) {
    refLease.addEventListener('change', () => refreshRefundPreview(true));
    refLiters?.addEventListener('change', () => refreshRefundPreview(true));
    refPrice?.addEventListener('change', () => refreshRefundPreview(true));
    host.querySelector('#oil-refund-apply-btn')?.addEventListener('click', () => {
      if (lastRefundPreview && refAmount) {
        refAmount.value = Number(lastRefundPreview.share_amount || 0).toFixed(2);
      }
    });
    refreshRefundPreview(true);
  }

  host.querySelector('#oil-refund-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const res = await api('/api/oil/departure-refund', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          lease_id: Number(fd.get('lease_id')),
          refund_amount: Number(fd.get('refund_amount') || 0),
          refund_date: fd.get('refund_date'),
          notes: String(fd.get('notes') || '').trim() || null,
        }),
      });
      alert(fmtTpl('oil_tank_refund_saved', { amount: money(res.oil_refund_amount) }));
      window.refreshHeaderKpis?.(true);
      renderOilTankSubTab(host, ctx);
    } catch (err) {
      alert(err.message);
    }
  });

  // 3. Tank Measurements auto-fill & submit
  const otPurchase = host.querySelector('#ot-purchase');
  const otApt = host.querySelector('#ot-apt');
  const otCm = host.querySelector('#ot-cm');
  const otLiters = host.querySelector('#ot-liters');
  const otValue = host.querySelector('#ot-value');
  const otTenant = host.querySelector('#ot-tenant');
  const otPct = host.querySelector('#ot-pct');
  const otCharge = host.querySelector('#ot-charge');

  async function syncTankMeasurementPreview() {
    if (!otApt?.value) return;
    const price = Number(otPurchase?.selectedOptions?.[0]?.dataset?.price || 0);
    const liters = Number(otLiters?.value || 0);
    if (otValue) otValue.value = (liters * price).toFixed(2);
    try {
      const p = await fetchPreview(otApt.value, liters, price || null);
      if (p) {
        if (otTenant) otTenant.value = p.tenant_name || '';
        if (otPct) otPct.value = Number(p.percentage || 0).toFixed(2);
        if (otCharge) otCharge.value = Number(p.share_amount || 0).toFixed(2);
      }
    } catch (_) {}
  }

  otCm?.addEventListener('input', () => {
    const cm = Number(otCm.value || 0);
    if (otLiters) otLiters.value = (cm * 20).toFixed(2);
    syncTankMeasurementPreview();
  });
  [otPurchase, otApt, otLiters].forEach((el) => el?.addEventListener('change', syncTankMeasurementPreview));
  syncTankMeasurementPreview();

  host.querySelector('#oil-tank-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api('/api/oil/tank-balances', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          oil_purchase_id: Number(fd.get('oil_purchase_id')),
          apartment_id: Number(fd.get('apartment_id')),
          measurement_date: fd.get('measurement_date'),
          remaining_cm: Number(fd.get('remaining_cm') || 0),
          remaining_liters: Number(fd.get('remaining_liters') || 0),
          remaining_value: Number(fd.get('remaining_value') || 0),
          tenant_name: String(fd.get('tenant_name') || '').trim(),
          percentage: Number(fd.get('percentage') || 0),
          charge_amount: Number(fd.get('charge_amount') || 0),
          paid_date: fd.get('paid_date') || null,
        }),
      });
      window.refreshHeaderKpis?.(true);
      renderOilTankSubTab(host, ctx);
    } catch (err) {
      alert(err.message);
    }
  });

  host.querySelectorAll('.del-ot').forEach((btn) =>
    btn.addEventListener('click', async () => {
      if (!confirm(t('ss_confirm_delete'))) return;
      await api(`/api/oil/tank-balances/${btn.dataset.id}`, { method: 'DELETE' });
      window.refreshHeaderKpis?.(true);
      renderOilTankSubTab(host, ctx);
    })
  );

  // 4. Oil Advances submit & delete
  host.querySelector('#oil-pay-form')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api('/api/oil/payments', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          oil_purchase_id: Number(fd.get('oil_purchase_id')),
          apartment_id: Number(fd.get('apartment_id')),
          payment_date: fd.get('payment_date'),
          amount: Number(fd.get('amount') || 0),
          notes: fd.get('notes') || null,
        }),
      });
      window.refreshHeaderKpis?.(true);
      renderOilTankSubTab(host, ctx);
    } catch (err) {
      alert(err.message);
    }
  });

  host.querySelectorAll('.del-op').forEach((btn) =>
    btn.addEventListener('click', async () => {
      if (!confirm(t('ss_confirm_delete'))) return;
      await api(`/api/oil/payments/${btn.dataset.id}`, { method: 'DELETE' });
      window.refreshHeaderKpis?.(true);
      renderOilTankSubTab(host, ctx);
    })
  );
}
