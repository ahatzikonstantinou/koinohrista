/* Καρτέλα Open Banking (Τραπεζική Σύνδεση & Κινήσεις) — Vanilla JS ES module */
import { t } from '../i18n.js?v=2';
import { escapeHTML } from '../utils.js';

export function initBankingTab(container, ctx) {
  const { api, money, formatDate, aptList, aptMap, state, loadPayments, getCandidateBillsForApt } = ctx;

  const formatAmt = (val) => (typeof window.formatCurrency === 'function' ? window.formatCurrency(val) : money(val));

  let bankTxFilter = 'pending_review';
  container.querySelectorAll('.bank-status-filter').forEach((btn) => btn.addEventListener('click', () => {
    bankTxFilter = btn.dataset.status;
    container.querySelectorAll('.bank-status-filter').forEach((b) => {
      b.className = b.dataset.status === bankTxFilter ? 'btn bank-status-filter' : 'btn btn-secondary bank-status-filter';
    });
    loadBankingView();
  }));

  function populateSupplySelect(sel, aptId) {
    const info = aptMap.get(Number(aptId));
    const bId = info ? Number(info.building_id) : null;
    sel.replaceChildren();
    sel.add(new Option(t('pay_reserved_none'), ''));
    (state.supplyList || [])
      .filter((s) => (bId === null || Number(s.building_id) === bId) && s.is_active !== false)
      .forEach((s) => sel.add(new Option(s.name, String(s.id))));
  }

  function updateBankPinLive(detailsEl, txAmount) {
    const liveEl = detailsEl.querySelector('.bank-pins-live');
    if (!liveEl) return;
    let lockedSum = 0;
    detailsEl.querySelectorAll('.bank-pin-row').forEach((r) => {
      const a = Number(r.querySelector('.bank-pin-amt')?.value || 0);
      if (a > 0) lockedSum += a;
    });
    const freeFifo = txAmount - lockedSum;
    const isOver = lockedSum > txAmount + 0.005;
    liveEl.style.color = isOver ? '#991b1b' : '#1e40af';
    liveEl.textContent = `${t('pay_pins_locked_lbl')}: ${formatAmt(lockedSum)} | ${t('pay_pins_fifo_lbl')}: ${formatAmt(Math.max(0, freeFifo))}`;
  }

  function addBankPinRow(detailsEl, aptId, txAmount) {
    const listEl = detailsEl.querySelector('.bank-pins-list');
    const candidates = typeof getCandidateBillsForApt === 'function' ? getCandidateBillsForApt(aptId) : [];
    const row = document.createElement('div');
    row.className = 'bank-pin-row';

    const sel = document.createElement('select');
    sel.className = 'bank-pin-bill';
    sel.add(new Option(t('pay_pin_select_bill'), ''));
    candidates.forEach((c) => sel.add(new Option(c.label, String(c.bill_id))));

    const amt = document.createElement('input');
    amt.type = 'number';
    amt.step = '0.01';
    amt.min = '0.01';
    amt.className = 'bank-pin-amt';
    amt.placeholder = t('pay_pin_amt_ph');

    const del = document.createElement('button');
    del.type = 'button';
    del.className = 'btn btn-secondary';
    del.style.padding = '2px 7px';
    del.style.minHeight = '0';
    del.textContent = '×';
    del.addEventListener('click', () => { row.remove(); updateBankPinLive(detailsEl, txAmount); });

    sel.addEventListener('change', () => {
      if (!amt.value && sel.value) {
        const hit = candidates.find((c) => String(c.bill_id) === sel.value);
        if (hit && hit.remaining > 0) amt.value = Math.min(hit.remaining, txAmount).toFixed(2);
      }
      updateBankPinLive(detailsEl, txAmount);
    });
    amt.addEventListener('input', () => updateBankPinLive(detailsEl, txAmount));

    row.append(sel, amt, del);
    listEl.append(row);
    updateBankPinLive(detailsEl, txAmount);
  }

  async function loadBankingView() {
    const [cfg, conns, txs] = await Promise.all([
      api('/api/banking/config').catch(() => ({ mock_enabled: false })),
      api('/api/banking/connections').catch(() => []),
      api(`/api/banking/transactions?status=${bankTxFilter}`).catch(() => []),
    ]);

    const mockSlot = container.querySelector('#bank-mock-slot');
    if (cfg.mock_enabled && mockSlot && !mockSlot.dataset.mounted) {
      mockSlot.dataset.mounted = '1';
      const { mountBankingMockPanel } = await import('./banking_mock.js');
      mountBankingMockPanel(mockSlot, { aptList, onSimulated: loadBankingView });
    }

    const statusEl = container.querySelector('#bank-conn-status');
    statusEl.innerHTML = conns.length
      ? `<span class="bank-status-pill">● ${escapeHTML(conns[0].aspsp_name)} (${escapeHTML(conns[0].iban || t('bank_connected'))}) — ${escapeHTML(t('bank_expires'))}: ${formatDate(conns[0].consent_expires_at?.slice(0, 10))}</span>`
      : `<span class="bank-status-pill disconnected">○ ${escapeHTML(t('bank_no_conn'))}</span>`;

    const wrap = container.querySelector('#bank-tx-wrap');
    if (!txs.length) {
      wrap.innerHTML = `<div class="card"><p>${escapeHTML(t('bank_no_txs'))}</p></div>`;
      return;
    }

    const isPending = bankTxFilter === 'pending_review';
    wrap.innerHTML = `
      <table class="responsive-table data-table pay-table">
        <thead>
          <tr>
            <th>${escapeHTML(t('pay_col_date'))}</th>
            <th>${escapeHTML(t('bank_col_sender'))}</th>
            <th>${escapeHTML(t('bank_col_remittance'))}</th>
            <th class="num">${escapeHTML(t('pay_col_amount'))}</th>
            <th>${escapeHTML(t('bank_col_match'))}</th>
            <th class="center">${escapeHTML(t('bank_col_confidence'))}</th>
            <th class="center">${escapeHTML(t('bank_col_action'))}</th>
          </tr>
        </thead>
        <tbody>
          ${txs.map((tx) => {
            const confCls = tx.confidence_score >= 85 ? 'conf-high' : (tx.confidence_score >= 60 ? 'conf-med' : 'conf-low');
            const aptInfo = aptMap.get(Number(tx.matched_apartment_id));
            const isUtil = tx.matched_type === 'utilities';
            const matchHtml = isPending
              ? `<div>
                  <select class="tx-apt-sel" data-tx="${tx.id}">
                    ${aptList.map((a) => `<option value="${a.apartment_id}" ${Number(a.apartment_id) === Number(tx.matched_apartment_id) ? 'selected' : ''}>${escapeHTML(a.building_name)} — ${escapeHTML(a.apartment_name)} (${escapeHTML(a.tenant_name)})</option>`).join('')}
                  </select>
                  <select class="tx-type-sel" data-tx="${tx.id}">
                    <option value="rent" ${!isUtil ? 'selected' : ''}>${escapeHTML(t('bank_type_rent'))}</option>
                    <option value="utilities" ${isUtil ? 'selected' : ''}>${escapeHTML(t('bank_type_utilities'))}</option>
                  </select>
                </div>
                <div class="bank-util-opts" data-tx="${tx.id}" ${isUtil ? '' : 'hidden'}>
                  <select class="tx-supply-sel" data-tx="${tx.id}" title="${escapeHTML(t('pay_fld_reserved_supply'))}"></select>
                  <details class="bank-pins-details" data-tx="${tx.id}" data-amt="${Number(tx.amount || 0)}">
                    <summary>${escapeHTML(t('pay_pins_short'))}</summary>
                    <div class="bank-pins-live" style="font-weight:600;margin:4px 0"></div>
                    <div class="bank-pins-list"></div>
                    <button type="button" class="btn btn-secondary bank-add-pin-btn" data-tx="${tx.id}" style="margin-top:4px;padding:2px 8px;min-height:0;font-size:0.76rem">+ ${escapeHTML(t('pay_pins_add_btn'))}</button>
                  </details>
                </div>`
              : (aptInfo ? `${escapeHTML(aptInfo.building_name)} — ${escapeHTML(aptInfo.apartment_name)} (${escapeHTML(isUtil ? t('bank_type_utilities') : t('bank_type_rent'))})` : '—');
            const hasReceipt = Boolean(tx.receipt_printed);
            const revokeTip = hasReceipt ? escapeHTML(t('bank_revoke_locked_tip')) : '';
            const lockIcon = hasReceipt ? ` <span class="pay-badge pay-badge-lock" title="${revokeTip}">🔒</span>` : '';
            const actionHtml = isPending
              ? `<button type="button" class="btn confirm-tx-btn" data-id="${tx.id}" data-year="${tx.matched_year}" data-month="${tx.matched_month}" data-amt="${Number(tx.amount || 0)}">${escapeHTML(t('bank_confirm_btn'))}</button>
                 <button type="button" class="btn btn-secondary ignore-tx-btn" data-id="${tx.id}">${escapeHTML(t('bank_ignore_btn'))}</button>`
              : (tx.status === 'matched'
                ? `<span class="badge-yes" style="margin-right:6px">${escapeHTML(t('bank_confirmed_badge'))} ✓</span>${lockIcon}
                   <button type="button" class="btn btn-danger unconfirm-tx-btn" data-id="${tx.id}" ${hasReceipt ? 'disabled' : ''} title="${revokeTip}">${escapeHTML(t('bank_unconfirm_btn'))}</button>`
                : `<button type="button" class="btn btn-secondary restore-tx-btn" data-id="${tx.id}">${escapeHTML(t('bank_restore_btn'))}</button>`);
            return `
              <tr>
                <td>${formatDate(tx.booking_date)}</td>
                <td>${escapeHTML(tx.debtor_name || '—')}</td>
                <td>${escapeHTML(tx.remittance_info || '—')}</td>
                <td class="num">${formatAmt(tx.amount)}</td>
                <td>${matchHtml}</td>
                <td class="center"><span class="confidence-badge ${confCls}">${tx.confidence_score}%</span></td>
                <td class="center">${actionHtml}</td>
              </tr>`;
          }).join('')}
        </tbody>
      </table>`;

    if (isPending) {
      wrap.querySelectorAll('.bank-util-opts').forEach((optsEl) => {
        const txId = optsEl.dataset.tx;
        const aptSel = wrap.querySelector(`.tx-apt-sel[data-tx="${txId}"]`);
        const typeSel = wrap.querySelector(`.tx-type-sel[data-tx="${txId}"]`);
        const supSel = optsEl.querySelector('.tx-supply-sel');
        const detailsEl = optsEl.querySelector('.bank-pins-details');
        const txAmt = Number(detailsEl.dataset.amt || 0);

        populateSupplySelect(supSel, aptSel.value);
        updateBankPinLive(detailsEl, txAmt);

        typeSel.addEventListener('change', () => {
          optsEl.hidden = typeSel.value !== 'utilities';
        });
        aptSel.addEventListener('change', () => {
          populateSupplySelect(supSel, aptSel.value);
          detailsEl.querySelector('.bank-pins-list').replaceChildren();
          updateBankPinLive(detailsEl, txAmt);
        });
        optsEl.querySelector('.bank-add-pin-btn').addEventListener('click', () => {
          addBankPinRow(detailsEl, aptSel.value, txAmt);
        });
      });
    }

    wrap.querySelectorAll('.confirm-tx-btn').forEach((btn) => btn.addEventListener('click', async () => {
      const id = btn.dataset.id;
      const matchedType = wrap.querySelector(`.tx-type-sel[data-tx="${id}"]`).value;
      const payload = {
        apartment_id: Number(wrap.querySelector(`.tx-apt-sel[data-tx="${id}"]`).value),
        matched_type: matchedType,
        year: Number(btn.dataset.year),
        month: Number(btn.dataset.month),
      };
      if (matchedType === 'utilities') {
        const supVal = wrap.querySelector(`.tx-supply-sel[data-tx="${id}"]`)?.value;
        payload.reserved_supply_id = supVal ? Number(supVal) : null;
        const detailsEl = wrap.querySelector(`.bank-pins-details[data-tx="${id}"]`);
        const pins = [];
        let pinsSum = 0;
        detailsEl?.querySelectorAll('.bank-pin-row').forEach((r) => {
          const bid = Number(r.querySelector('.bank-pin-bill')?.value || 0);
          const amt = Number(r.querySelector('.bank-pin-amt')?.value || 0);
          if (bid > 0 && amt > 0) { pins.push({ bill_id: bid, amount: amt }); pinsSum += amt; }
        });
        if (pinsSum > Number(btn.dataset.amt || 0) + 0.005) {
          alert(t('pay_pins_exceed_err'));
          return;
        }
        payload.pins = pins;
      }
      try {
        await api(`/api/banking/transactions/${id}/confirm`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        await Promise.all([loadBankingView(), loadPayments()]);
        window.refreshHeaderKpis?.(true);
      } catch (err) { alert(err.message); }
    }));

    wrap.querySelectorAll('.ignore-tx-btn').forEach((btn) => btn.addEventListener('click', async () => {
      await api(`/api/banking/transactions/${btn.dataset.id}/ignore`, { method: 'POST' });
      await loadBankingView();
      window.refreshHeaderKpis?.(true);
    }));

    wrap.querySelectorAll('.restore-tx-btn').forEach((btn) => btn.addEventListener('click', async () => {
      await api(`/api/banking/transactions/${btn.dataset.id}/restore`, { method: 'POST' });
      await loadBankingView();
      window.refreshHeaderKpis?.(true);
    }));

    wrap.querySelectorAll('.unconfirm-tx-btn').forEach((btn) => btn.addEventListener('click', async () => {
      if (!confirm(t('bank_confirm_unconfirm'))) return;
      try {
        await api(`/api/banking/transactions/${btn.dataset.id}/unconfirm`, { method: 'POST' });
        await Promise.all([loadBankingView(), loadPayments()]);
        window.refreshHeaderKpis?.(true);
      } catch (err) { alert(err.message); }
    }));
  }

  container.querySelector('#bank-connect-btn').addEventListener('click', async () => {
    const res = await api('/api/banking/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ aspsp_name: container.querySelector('#bank-aspsp-select').value, aspsp_country: 'GR' }),
    });
    if (res?.url) window.location.href = res.url;
  });

  container.querySelector('#bank-sync-btn').addEventListener('click', async () => {
    const res = await api('/api/banking/sync', { method: 'POST' });
    alert(`${t('bank_synced_new')}: ${res.synced_new || 0}`);
    await loadBankingView();
    window.refreshHeaderKpis?.(true);
  });

  return { loadBankingView };
}
