/* Καρτέλα 2: Ανεξόφλητες Δαπάνες Ειδικής Παρακολούθησης & Οφειλές Αποχωρησάντων — Vanilla JS ES6 */
import { t } from '../../i18n.js?v=2';
import { escapeHTML } from '../../utils.js';

function statusBadge(status) {
  if (status === 'settled') return `<span class="ss-badge ss-badge-settled">${escapeHTML(t('ss_status_settled'))}</span>`;
  if (status === 'partial') return `<span class="ss-badge ss-badge-partial">${escapeHTML(t('ss_status_partial'))}</span>`;
  return `<span class="ss-badge ss-badge-unpaid">${escapeHTML(t('ss_status_unpaid'))}</span>`;
}

function allocTypeBadge(allocType) {
  if (allocType === 'pin') return `<span class="ss-badge ss-badge-pin">${escapeHTML(t('ss_alloc_pin'))}</span>`;
  if (allocType === 'advance') return `<span class="ss-badge ss-badge-advance">${escapeHTML(t('ss_alloc_advance'))}</span>`;
  return `<span class="ss-badge ss-badge-fifo">${escapeHTML(t('ss_alloc_fifo'))}</span>`;
}

export async function renderUnsettledTab(body, ctx) {
  const { state, api, money, fmtDate, getDefaultDate, navigateToPeriod, refreshUnsettledBadge } = ctx;
  const qs = new URLSearchParams({
    building_id: String(state.selectedBuildingId),
    include_settled: state.unsettledIncludeSettled ? 'true' : 'false',
  });
  const data = await api(`/api/expenses/unsettled?${qs.toString()}`);
  const expenses = data.expenses || [];
  const departed = data.departed_debts || [];

  if (!state.unsettledIncludeSettled) {
    state.unsettledCount = (data.unsettled_count || 0) + (data.departed_debts_count || 0);
    const badge = document.querySelector('#ss-unsettled-badge');
    if (badge) {
      badge.textContent = String(state.unsettledCount);
      badge.hidden = state.unsettledCount <= 0;
    }
  }

  const renderAptDetailTable = (exp) => {
    const apts = exp.apartments || [];
    if (!apts.length) {
      return `<div style="color:#64748b;font-size:0.84rem">${escapeHTML(t('ss_no_records'))}</div>`;
    }
    return `
      <table class="ss-mini-table">
        <thead>
          <tr>
            <th>${escapeHTML(t('ss_mini_apt'))}</th>
            <th>${escapeHTML(t('ss_unsettled_tenant'))}</th>
            <th class="num">${escapeHTML(t('ss_unsettled_share'))}</th>
            <th class="num">${escapeHTML(t('ss_unsettled_paid'))}</th>
            <th class="num">${escapeHTML(t('ss_unsettled_remaining'))}</th>
            <th class="center">${escapeHTML(t('ss_unsettled_status'))}</th>
          </tr>
        </thead>
        <tbody>
          ${apts
            .map((a) => {
              const pChips = (a.payments || [])
                .map(
                  (p) => `<span class="ss-pay-chip">
                    ${allocTypeBadge(p.allocation_type)}
                    ${p.is_locked ? `<span title="${escapeHTML(t('ss_locked_receipt'))}">🔒</span>` : ''}
                    <span>${String(p.billing_month).padStart(2, '0')}/${p.billing_year}</span>
                    ${p.payment_date ? `<span>(${fmtDate(p.payment_date)})</span>` : ''}
                    <strong>${money(p.amount)}</strong>
                  </span>`
                )
                .join('');
              return `<tr>
                <td><strong>${escapeHTML(a.apartment_name)}</strong></td>
                <td>${escapeHTML(a.tenant_name || '—')}</td>
                <td class="num">${money(a.charge_amount)}</td>
                <td class="num">${money(a.paid_amount)}</td>
                <td class="num"><strong>${money(a.remaining)}</strong></td>
                <td class="center">${statusBadge(a.status)}</td>
              </tr>
              ${
                pChips
                  ? `<tr><td colspan="6" style="padding-top:2px;padding-bottom:8px;background:#fff">
                      <div style="font-size:0.76rem;color:#64748b;margin-bottom:2px">${escapeHTML(t('ss_unsettled_payments_history'))}:</div>
                      <div class="ss-pay-chips">${pChips}</div>
                    </td></tr>`
                  : ''
              }`;
            })
            .join('')}
        </tbody>
      </table>`;
  };

  body.innerHTML = `
    <div class="card">
      <div class="ss-table-toolbar">
        <h3 style="margin:0">${escapeHTML(t('ss_unsettled_title'))}</h3>
        <label class="ss-check-inline">
          <input type="checkbox" id="ss-unsettled-inc-chk" ${state.unsettledIncludeSettled ? 'checked' : ''}>
          <span>${escapeHTML(t('ss_unsettled_include_settled'))}</span>
        </label>
      </div>

      <div style="overflow-x:auto">
        <table class="data-table ss-card-table">
          <thead>
            <tr>
              <th>${escapeHTML(t('ss_unsettled_expense'))}</th>
              <th>${escapeHTML(t('ss_period'))}</th>
              <th class="num">${escapeHTML(t('ss_unsettled_total_cost'))}</th>
              <th class="num">${escapeHTML(t('ss_unsettled_tenants_paid'))}</th>
              <th class="num">${escapeHTML(t('ss_unsettled_remaining'))}</th>
              <th class="center">${escapeHTML(t('ss_actions'))}</th>
            </tr>
          </thead>
          <tbody>
            ${
              expenses.length
                ? expenses
                    .map(
                      (exp) => `<tr data-exp-id="${exp.bill_id}">
                        <td data-label="${escapeHTML(t('ss_unsettled_expense'))}">
                          <strong>${escapeHTML(exp.title)}</strong>
                          ${exp.is_settled ? ` <span class="ss-badge ss-badge-settled">${escapeHTML(t('ss_status_settled'))}</span>` : ''}
                        </td>
                        <td data-label="${escapeHTML(t('ss_period'))}">${String(exp.month).padStart(2, '0')}/${exp.year}</td>
                        <td data-label="${escapeHTML(t('ss_unsettled_total_cost'))}" class="num">${money(exp.total_cost)}</td>
                        <td data-label="${escapeHTML(t('ss_unsettled_tenants_paid'))}" class="num">${money(exp.tenants_paid_total)} / ${money(exp.tenants_charge_total)}</td>
                        <td data-label="${escapeHTML(t('ss_unsettled_remaining'))}" class="num"><strong>${money(exp.remaining)}</strong></td>
                        <td data-label="${escapeHTML(t('ss_actions'))}" class="center" style="white-space:nowrap">
                          <button type="button" class="btn btn-secondary toggle-u" data-id="${exp.bill_id}" aria-expanded="false">${escapeHTML(t('ss_details_btn'))} ▾</button>
                          <button type="button" class="btn btn-secondary goto-period" data-year="${exp.year}" data-month="${exp.month}" data-bill="${exp.bill_id}">${escapeHTML(t('ss_go_to_period'))}</button>
                        </td>
                      </tr>
                      <tr class="ss-detail-row" data-u-detail="${exp.bill_id}" hidden>
                        <td colspan="6">${renderAptDetailTable(exp)}</td>
                      </tr>`
                    )
                    .join('')
                : `<tr><td colspan="6" class="center" style="padding:16px;color:#64748b">${escapeHTML(t('ss_unsettled_empty'))}</td></tr>`
            }
          </tbody>
        </table>
      </div>
    </div>

    <details class="ss-collapsible" ${departed.length > 0 ? 'open' : ''}>
      <summary>
        <span>${escapeHTML(t('ss_departed_title'))}</span>
        <span class="ss-badge ${departed.length ? 'ss-badge-unpaid' : 'ss-badge-settled'}">${departed.length}</span>
      </summary>
      <div class="ss-collapsible-body">
        ${
          departed.length
            ? `<div style="overflow-x:auto">
                <table class="data-table ss-card-table">
                  <thead>
                    <tr>
                      <th>${escapeHTML(t('ss_mini_apt'))}</th>
                      <th>${escapeHTML(t('ss_unsettled_tenant'))}</th>
                      <th>${escapeHTML(t('ss_departed_lease_dates'))}</th>
                      <th class="num">${escapeHTML(t('ss_departed_deposit'))}</th>
                      <th class="num">${escapeHTML(t('ss_unsettled_remaining'))}</th>
                      <th class="center">${escapeHTML(t('ss_actions'))}</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${departed
                      .map((d) => {
                        const depAvail = Math.max(
                          0,
                          Number(d.deposit_amount || 0) - Number(d.deposit_deducted_amount || 0) - Number(d.deposit_returned_amount || 0)
                        );
                        const hasDebt = Number(d.remaining_debt || 0) > 0.005;
                        return `<tr>
                          <td data-label="${escapeHTML(t('ss_mini_apt'))}"><strong>${escapeHTML(d.apartment_name)}</strong></td>
                          <td data-label="${escapeHTML(t('ss_unsettled_tenant'))}">${escapeHTML(d.tenant_name)}</td>
                          <td data-label="${escapeHTML(t('ss_departed_lease_dates'))}">${fmtDate(d.start_date)} – ${fmtDate(d.end_date)}</td>
                          <td data-label="${escapeHTML(t('ss_departed_deposit'))}" class="num">${money(depAvail)} / ${money(d.deposit_amount)}</td>
                          <td data-label="${escapeHTML(t('ss_unsettled_remaining'))}" class="num"><strong>${money(d.remaining_debt)}</strong></td>
                          <td data-label="${escapeHTML(t('ss_actions'))}" class="center" style="white-space:nowrap">
                            ${
                              hasDebt
                                ? `<button type="button" class="btn btn-secondary settle-dep" data-lease="${d.lease_id}" data-src="payment">${escapeHTML(t('ss_departed_act_pay'))}</button>
                                   <button type="button" class="btn btn-secondary settle-dep" data-lease="${d.lease_id}" data-src="deposit_offset">${escapeHTML(t('ss_departed_act_deposit'))}</button>
                                   <button type="button" class="btn btn-danger settle-dep" data-lease="${d.lease_id}" data-src="write_off">${escapeHTML(t('ss_departed_act_writeoff'))}</button>`
                                : `<span class="ss-badge ss-badge-settled">${escapeHTML(t('ss_status_settled'))}</span>`
                            }
                          </td>
                        </tr>`;
                      })
                      .join('')}
                  </tbody>
                </table>
              </div>`
            : `<div style="color:#64748b;font-size:0.86rem">${escapeHTML(t('ss_departed_empty'))}</div>`
        }
      </div>
    </details>`;

  body.querySelector('#ss-unsettled-inc-chk').addEventListener('change', (e) => {
    state.unsettledIncludeSettled = e.target.checked;
    renderUnsettledTab(body, ctx);
  });

  body.querySelectorAll('.toggle-u').forEach((btn) =>
    btn.addEventListener('click', () => {
      const row = body.querySelector(`tr[data-u-detail="${btn.dataset.id}"]`);
      if (!row) return;
      const nextOpen = row.hidden;
      row.hidden = !nextOpen;
      btn.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
      btn.textContent = `${t('ss_details_btn')} ${nextOpen ? '▴' : '▾'}`;
    })
  );

  body.querySelectorAll('.goto-period').forEach((btn) =>
    btn.addEventListener('click', () => {
      navigateToPeriod(Number(btn.dataset.year), Number(btn.dataset.month), Number(btn.dataset.bill));
    })
  );

  body.querySelectorAll('.settle-dep').forEach((btn) =>
    btn.addEventListener('click', () => {
      const leaseId = Number(btn.dataset.lease);
      const source = btn.dataset.src;
      const dep = departed.find((x) => x.lease_id === leaseId);
      if (!dep) return;

      const srcTitleKey =
        source === 'deposit_offset'
          ? 'ss_departed_act_deposit'
          : source === 'write_off'
            ? 'ss_departed_act_writeoff'
            : 'ss_departed_act_pay';

      const dlg = document.createElement('dialog');
      dlg.style.cssText = 'border:1px solid #94a3b8;border-radius:10px;padding:18px;max-width:440px;width:92%';
      dlg.innerHTML = `
        <h3 style="margin-top:0">${escapeHTML(t(srcTitleKey))} — ${escapeHTML(dep.tenant_name)}</h3>
        <form id="ss-dep-settle-form" class="ss-form">
          <div class="form-grid" style="grid-template-columns:1fr">
            <label>${escapeHTML(t('ss_amount_eur'))}
              <input name="amount" type="number" step="0.01" min="0.01" value="${Number(dep.remaining_debt).toFixed(2)}" required>
            </label>
            ${
              (dep.items || []).length
                ? `<label>${escapeHTML(t('ss_departed_bill_optional'))}
                    <select name="bill_id">
                      <option value="">${escapeHTML(t('ss_departed_general_debt'))}</option>
                      ${dep.items.map((it) => `<option value="${it.bill_id}">${escapeHTML(it.title)} (${String(it.month).padStart(2, '0')}/${it.year} · ${money(it.remaining)})</option>`).join('')}
                    </select>
                  </label>`
                : ''
            }
            <label>${escapeHTML(t('ss_date'))}
              <input name="settlement_date" type="date" value="${getDefaultDate()}" required>
            </label>
            <label>${escapeHTML(t('ss_notes'))}
              <input name="notes" type="text">
            </label>
          </div>
          <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px">
            <button type="button" class="btn btn-secondary" id="ss-dep-cancel">${escapeHTML(t('ss_cancel'))}</button>
            <button type="submit" class="btn">${escapeHTML(t('ss_save'))}</button>
          </div>
        </form>`;
      document.body.append(dlg);
      dlg.querySelector('#ss-dep-cancel').addEventListener('click', () => {
        dlg.close();
        dlg.remove();
      });
      dlg.querySelector('#ss-dep-settle-form').addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const fd = new FormData(ev.currentTarget);
        const payload = {
          lease_id: leaseId,
          bill_id: fd.get('bill_id') ? Number(fd.get('bill_id')) : null,
          amount: Number(fd.get('amount')),
          settlement_source: source,
          settlement_date: fd.get('settlement_date') || null,
          notes: fd.get('notes') || null,
        };
        try {
          await api('/api/expenses/departed-debts/settle', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          dlg.close();
          dlg.remove();
          window.refreshHeaderKpis?.(true);
          await refreshUnsettledBadge();
          renderUnsettledTab(body, ctx);
        } catch (err) {
          alert(err.message);
        }
      });
      dlg.showModal();
    })
  );
}
