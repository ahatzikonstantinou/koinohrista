/* Καρτέλα Ιστορικού Αποδείξεων & modal δημιουργίας απόδειξης — Vanilla JS ES module */

export function initReceiptsTab(container, ctx) {
  const { api, money, formatDate, period, aptMap, state, switchTab, loadPayments, loadPaymentIntoForm } = ctx;

  let editingReceipt = null;
  const recForm = container.querySelector('#rec-edit-form');

  function focusReceiptRow(receiptId, openEdit = true) {
    const rec = state.receipts.find((r) => Number(r.id) === Number(receiptId));
    container.querySelectorAll('#rec-table-wrap tr').forEach((r) => r.classList.toggle('row-highlight', Number(r.dataset.recId) === Number(receiptId)));
    const rowEl = container.querySelector(`#rec-table-wrap tr[data-rec-id="${receiptId}"]`);
    if (rowEl) rowEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
    if (rec && openEdit) {
      editingReceipt = rec;
      const info = aptMap.get(Number(rec.apartment_id)) || {};
      container.querySelector('#rec-edit-label').value = `${info.building_name || ''} — ${info.apartment_name || ''} (${rec.tenant_name})`;
      recForm.elements.issue_date.value = rec.issue_date || '';
      recForm.elements.carryover_balance.value = Number(rec.carryover_balance || 0).toFixed(2);
      recForm.elements.notes.value = rec.notes || '';
      recForm.hidden = false;
      recForm.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  }

  function openCreateReceiptDialog(pay) {
    if (!pay.rent_payment_date && !pay.utilities_payment_date) {
      alert('Δεν βρέθηκε ημερομηνία πληρωμής ενοικίου ή κοινοχρήστων στη γραμμή.');
      return;
    }
    const calcDefault = () => {
      const uInfo = state.utilChargeMap.get(Number(pay.apartment_id));
      if (!uInfo) return 0;
      const initAmt = (pay.utilities_initial_amount !== null && pay.utilities_initial_amount !== undefined)
        ? Number(pay.utilities_initial_amount)
        : (Number(uInfo.previous_balance || 0) + Number(uInfo.monthly_charge || 0));
      return Number((initAmt - Number(pay.utilities_amount_paid || 0)).toFixed(2));
    };

    const dlg = document.createElement('dialog');
    dlg.className = 'rec-dialog';
    const info = aptMap.get(Number(pay.apartment_id)) || {};
    dlg.innerHTML = `
      <h3>Δημιουργία Απόδειξης — ${info.apartment_name || ''}</h3>
      <p style="font-size:0.86rem; color:#475569">Εισάγετε το υπόλοιπο ποσό κοινοχρήστων (π.χ. αρνητικό αν ο ένοικος πλήρωσε έξοδο όπως απορροφητήρα).</p>
      <div class="payment-form">
        <label>Υπόλοιπο Κοινοχρήστων (€)
          <div class="input-with-btn">
            <input id="dlg-bal" type="number" step="0.01" value="${calcDefault().toFixed(2)}">
            <button type="button" id="dlg-recalc" class="btn btn-secondary">Επαναϋπολογισμός</button>
          </div>
        </label>
        <label style="margin-top:10px">Σημειώσεις / Παρατηρήσεις
          <input id="dlg-notes" type="text" placeholder="π.χ. Αφαίρεση 45€ αντικατάσταση απορροφητήρα">
        </label>
      </div>
      <div style="display:flex; gap:8px; justify-content:flex-end; margin-top:14px">
        <button type="button" id="dlg-cancel" class="btn btn-secondary">Ακύρωση</button>
        <button type="button" id="dlg-ok" class="btn">Καταχώρηση Απόδειξης</button>
      </div>`;
    document.body.append(dlg);
    dlg.querySelector('#dlg-recalc').addEventListener('click', () => { dlg.querySelector('#dlg-bal').value = calcDefault().toFixed(2); });
    dlg.querySelector('#dlg-cancel').addEventListener('click', () => { dlg.close(); dlg.remove(); });
    dlg.querySelector('#dlg-ok').addEventListener('click', async () => {
      try {
        const created = await api(`/api/payments/${pay.id}/create-receipt`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ carryover_balance: Number(dlg.querySelector('#dlg-bal').value || 0), notes: dlg.querySelector('#dlg-notes').value || null }),
        });
        dlg.close(); dlg.remove();
        await Promise.all([loadPayments(), loadReceipts()]);
        window.refreshHeaderKpis?.(true);
        switchTab('rec');
        focusReceiptRow(created.id, false);
      } catch (err) {
        dlg.close(); dlg.remove();
        if (String(err.message).startsWith('DUPLICATE:')) {
          const dupId = Number(err.message.split(':')[1]);
          alert('Υπάρχει ήδη καταχωρημένη απόδειξη με την ίδια τελική ημερομηνία! Θα μεταφερθείτε στην υπάρχουσα εγγραφή.');
          switchTab('rec');
          focusReceiptRow(dupId, true);
        } else { alert(err.message); }
      }
    });
    dlg.showModal();
  }

  container.querySelector('#rec-edit-recalc').addEventListener('click', () => {
    if (!editingReceipt) return;
    const uInfo = state.utilChargeMap.get(Number(editingReceipt.apartment_id));
    if (uInfo) container.querySelector('#rec-edit-bal').value = Number(uInfo.next_month_balance || 0).toFixed(2);
  });
  container.querySelector('#rec-edit-cancel').addEventListener('click', () => { editingReceipt = null; recForm.hidden = true; });
  recForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!editingReceipt) return;
    await api(`/api/receipts/${editingReceipt.id}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        issue_date: recForm.elements.issue_date.value,
        carryover_balance: Number(recForm.elements.carryover_balance.value || 0),
        notes: recForm.elements.notes.value || null,
      }),
    });
    editingReceipt = null; recForm.hidden = true;
    await loadReceipts();
    window.refreshHeaderKpis?.(true);
  });

  async function loadReceipts() {
    const cur = period();
    state.receipts = (await api(`/api/receipts?year=${cur.year}&month=${cur.month}`)) || [];
    const wrap = container.querySelector('#rec-table-wrap');
    wrap.innerHTML = `
      <table class="responsive-table data-table pay-table">
        <thead>
          <tr class="grp-row">
            <th colspan="4">ΑΚΙΝΗΤΟ & ΠΕΡΙΟΔΟΣ</th>
            <th colspan="4">ΣΤΟΙΧΕΙΑ ΑΠΟΔΕΙΞΗΣ</th>
            <th rowspan="2" class="center">Ενέργειες</th>
          </tr>
          <tr class="sub-row">
            <th>Έτος</th><th>Μήνας</th><th>Οδός</th><th>Διαμέρισμα</th>
            <th>Ενοικιαστής</th><th class="center">Ημερομηνία</th><th class="num">Υπόλοιπο Κοινοχρήστων</th><th>Παρατηρήσεις</th>
          </tr>
        </thead>
        <tbody>
          ${state.receipts.map((r) => {
            const info = aptMap.get(Number(r.apartment_id)) || {};
            const bal = Number(r.carryover_balance || 0);
            return `
              <tr data-rec-id="${r.id}">
                <td>${r.billing_year}</td><td>${r.billing_month}</td>
                <td>${info.building_name || '—'}</td><td>${info.apartment_name || `#${r.apartment_id}`}</td>
                <td>${r.tenant_name || '—'}</td><td class="center">${formatDate(r.issue_date)}</td>
                <td class="num" style="${bal < -0.005 ? 'color:#166534;font-weight:600' : (bal > 0.005 ? 'color:#991b1b;font-weight:600' : '')}">${money(bal)}</td>
                <td>${r.notes || ''}</td>
                <td class="center">
                  <button type="button" class="btn btn-secondary goto-pay-btn" data-rec-id="${r.id}">Μετάβαση στην Πληρωμή</button>
                  <button type="button" class="btn btn-secondary edit-rec-btn" data-rec-id="${r.id}">Επεξεργασία</button>
                  <button type="button" class="btn pdf-rec-btn" data-apt="${r.apartment_id}">PDF Απόδειξη</button>
                  <button type="button" class="btn btn-danger del-rec-btn" data-id="${r.id}">Διαγραφή</button>
                </td>
              </tr>`;
          }).join('')}
        </tbody>
      </table>`;

    wrap.querySelectorAll('.goto-pay-btn').forEach((b) => b.addEventListener('click', () => {
      const rec = state.receipts.find((x) => String(x.id) === b.dataset.recId);
      if (!rec) return;
      const pay = state.payments.find((x) => rec.tenant_payment_id && Number(x.id) === Number(rec.tenant_payment_id))
        || state.payments.find((x) => Number(x.apartment_id) === Number(rec.apartment_id) && (x.rent_payment_date === rec.issue_date || x.utilities_payment_date === rec.issue_date));
      if (!pay) { alert(`Δεν βρέθηκε αντίστοιχη εγγραφή στις Πληρωμές Ενοικιαστών (${formatDate(rec.issue_date)}).`); return; }
      switchTab('pay');
      loadPaymentIntoForm(pay);
    }));
    wrap.querySelectorAll('.edit-rec-btn').forEach((b) => b.addEventListener('click', () => focusReceiptRow(b.dataset.recId, true)));
    wrap.querySelectorAll('.pdf-rec-btn').forEach((b) => b.addEventListener('click', () => window.open(`/api/pdf/receipt/${b.dataset.apt}?year=${period().year}&month=${period().month}`, '_blank', 'noopener')));
    wrap.querySelectorAll('.del-rec-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Να διαγραφεί η απόδειξη;')) return;
      await api(`/api/receipts/${b.dataset.id}`, { method: 'DELETE' });
      await Promise.all([loadPayments(), loadReceipts()]);
      window.refreshHeaderKpis?.(true);
    }));
  }

  return { loadReceipts, focusReceiptRow, openCreateReceiptDialog };
}
