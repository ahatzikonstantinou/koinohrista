/* Καρτέλα 3: Προγραμματισμός Επαναλαμβανόμενων Δαπανών & Εκκρεμείς Εργασίες To-Do — Vanilla JS ES6 */
import { t } from '../../i18n.js?v=2';
import { appState } from '../../state.js';
import { escapeHTML } from '../../utils.js';

function priorityBadge(p) {
  if (p === 'high') return `<span class="ss-badge ss-badge-high">${escapeHTML(t('ss_prio_high'))}</span>`;
  if (p === 'low') return `<span class="ss-badge ss-badge-low">${escapeHTML(t('ss_prio_low'))}</span>`;
  return `<span class="ss-badge ss-badge-normal">${escapeHTML(t('ss_prio_normal'))}</span>`;
}

function taskStatusBadge(st) {
  if (st === 'completed') return `<span class="ss-badge ss-badge-settled">${escapeHTML(t('ss_task_st_completed'))}</span>`;
  if (st === 'in_progress') return `<span class="ss-badge ss-badge-partial">${escapeHTML(t('ss_task_st_in_progress'))}</span>`;
  if (st === 'cancelled') return `<span class="ss-badge ss-badge-low">${escapeHTML(t('ss_task_st_cancelled'))}</span>`;
  return `<span class="ss-badge ss-badge-unpaid">${escapeHTML(t('ss_task_st_pending'))}</span>`;
}

export async function renderPlanningTab(body, ctx) {
  const { state, api, money, fmtDate, getDefaultDate, openPrefilledExpense, refreshUnsettledBadge } = ctx;
  const bid = state.selectedBuildingId;
  const bApts = state.apartments.filter((a) => a.building_id === bid);
  const bProfiles = state.profiles.filter((p) => p.building_id === bid);
  const bSupplies = state.supplies.filter((s) => s.building_id === bid && s.is_active !== false);

  const [reminders, rules, tasks] = await Promise.all([
    api(`/api/planning/reminders?year=${appState.year}&month=${appState.month}&building_id=${bid}`),
    api(`/api/recurring-rules?building_id=${bid}`),
    api(`/api/maintenance-tasks?building_id=${bid}`),
  ]);

  const monthSelOpts = (sel) =>
    Array.from({ length: 12 }, (_, i) => i + 1)
      .map((m) => `<option value="${m}" ${m === Number(sel) ? 'selected' : ''}>${String(m).padStart(2, '0')}</option>`)
      .join('');

  const renderWindowRow = (w = {}) => `
    <div class="ss-win-row">
      <input type="text" class="win-label" placeholder="${escapeHTML(t('ss_win_label_ph'))}" value="${escapeHTML(w.label || '')}">
      <select class="win-start">${monthSelOpts(w.start_month || 1)}</select>
      <select class="win-end">${monthSelOpts(w.end_month || 3)}</select>
      <input type="number" step="0.01" min="0" class="win-amt" placeholder="€" value="${w.estimated_amount ?? ''}">
      <label class="ss-check-inline"><input type="checkbox" class="win-prepaid" ${w.is_prepaid_or_free ? 'checked' : ''}><span>${escapeHTML(t('ss_win_prepaid'))}</span></label>
      <button type="button" class="btn btn-danger win-del" style="padding:4px 8px">✕</button>
    </div>`;

  body.innerHTML = `
    <!-- 1. ΕΝΕΡΓΕΣ ΥΠΕΝΘΥΜΙΣΕΙΣ ΜΗΝΑ -->
    <div class="card" style="margin-bottom:14px">
      <h3 style="margin-top:0">${escapeHTML(t('ss_reminders_title'))} (${String(appState.month).padStart(2, '0')}/${appState.year})</h3>
      ${
        reminders.length
          ? reminders
              .map(
                (r) => `<div class="ss-reminder-card">
                  <div>
                    <strong>${escapeHTML(r.title)}</strong>
                    ${r.window_label ? ` — <span>${escapeHTML(r.window_label)}</span>` : ''}
                    <span class="ss-badge ss-badge-adhoc">${String(r.start_month).padStart(2, '0')}–${String(r.end_month).padStart(2, '0')}</span>
                    ${r.is_prepaid_or_free ? `<span class="ss-badge ss-badge-settled">${escapeHTML(t('ss_win_prepaid'))}</span>` : ''}
                    ${r.estimated_amount != null ? `<span style="margin-left:6px;font-weight:600">${money(r.estimated_amount)}</span>` : ''}
                  </div>
                  <div style="display:flex;gap:6px;flex-wrap:wrap">
                    <button type="button" class="btn rem-copy" data-rule="${r.rule_id}" data-win="${r.window_id || ''}">${escapeHTML(t('ss_rem_copy_expense'))}</button>
                    <button type="button" class="btn btn-secondary rem-act" data-act="complete" data-rule="${r.rule_id}" data-win="${r.window_id || ''}" data-y="${r.occurrence_year}" data-m="${r.occurrence_month}">${escapeHTML(t('ss_rem_complete'))}</button>
                    <button type="button" class="btn btn-secondary rem-act" data-act="skip" data-rule="${r.rule_id}" data-win="${r.window_id || ''}" data-y="${r.occurrence_year}" data-m="${r.occurrence_month}">${escapeHTML(t('ss_rem_skip'))}</button>
                  </div>
                </div>`
              )
              .join('')
          : `<div style="color:#64748b;font-size:0.86rem">${escapeHTML(t('ss_reminders_empty'))}</div>`
      }
    </div>

    <!-- 2. ΚΑΝΟΝΕΣ ΕΠΑΝΑΛΑΜΒΑΝΟΜΕΝΩΝ ΔΑΠΑΝΩΝ -->
    <div class="card ss-form" style="margin-bottom:14px">
      <h3 id="ss-rule-title" style="margin-top:0">${escapeHTML(t('ss_rules_new'))}</h3>
      <form id="ss-rule-form">
        <div class="form-grid">
          <label>${escapeHTML(t('ss_rule_title_lbl'))}<input name="title" required placeholder="${escapeHTML(t('ss_rule_title_ph'))}"></label>
          <label>${escapeHTML(t('ss_rule_schedule_type'))}
            <select name="schedule_type" id="ss-rule-sched">
              <option value="windowed">${escapeHTML(t('ss_sched_windowed'))}</option>
              <option value="fixed_cycle">${escapeHTML(t('ss_sched_fixed'))}</option>
            </select>
          </label>
          <label id="ss-rule-interval-wrap" hidden>${escapeHTML(t('ss_rule_interval'))}<input name="interval_months" type="number" min="1" max="60" value="1"></label>
          <label id="ss-rule-anchor-wrap" hidden>${escapeHTML(t('ss_rule_anchor'))}<select name="anchor_month">${monthSelOpts(1)}</select></label>
          <label>${escapeHTML(t('ss_supply'))}
            <select name="shared_supply_id">
              <option value="">${escapeHTML(t('ss_source_adhoc'))}</option>
              ${bSupplies.map((s) => `<option value="${s.id}">${escapeHTML(s.name)}</option>`).join('')}
            </select>
          </label>
          <label>${escapeHTML(t('ss_allocation_mode'))}
            <select name="allocation_target" id="ss-rule-target">
              <option value="profile">${escapeHTML(t('ss_mode_profile'))}</option>
              <option value="apartments">${escapeHTML(t('ss_mode_apartments'))}</option>
              <option value="owner_only">${escapeHTML(t('ss_mode_owner_only'))}</option>
            </select>
          </label>
          <label id="ss-rule-prof-wrap">${escapeHTML(t('ss_allocation_profile'))}
            <select name="allocation_profile_id">
              <option value="">${escapeHTML(t('ss_profile_select_ph'))}</option>
              ${bProfiles.map((p) => `<option value="${p.id}">${escapeHTML(p.name)}</option>`).join('')}
            </select>
          </label>
          <label>${escapeHTML(t('ss_rule_est_amount'))}<input name="estimated_amount" type="number" step="0.01" min="0" placeholder="0"></label>
          <label>${escapeHTML(t('ss_notes'))}<input name="notes" type="text"></label>
        </div>

        <div id="ss-rule-windows-box" class="ss-mode-panel">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <strong style="font-size:0.86rem">${escapeHTML(t('ss_rule_windows_title'))}</strong>
            <button type="button" id="ss-add-win-btn" class="btn btn-secondary">+ ${escapeHTML(t('ss_rule_add_window'))}</button>
          </div>
          <div id="ss-win-rows">${renderWindowRow({ label: '', start_month: 4, end_month: 6 })}</div>
        </div>

        <div class="ss-checks-row">
          <label class="ss-check-inline"><input type="checkbox" name="track_settlement"><span>${escapeHTML(t('ss_track_settlement'))}</span></label>
          <label class="ss-check-inline"><input type="checkbox" name="is_active" checked><span>${escapeHTML(t('ss_rule_active'))}</span></label>
        </div>

        <div style="display:flex;gap:8px">
          <button type="submit" id="ss-rule-sub" class="btn">${escapeHTML(t('ss_save'))}</button>
          <button type="button" id="ss-rule-can" class="btn btn-secondary" hidden>${escapeHTML(t('ss_cancel'))}</button>
        </div>
      </form>

      <div style="overflow-x:auto;margin-top:12px">
        <table class="data-table ss-card-table">
          <thead>
            <tr>
              <th>${escapeHTML(t('ss_rule_title_lbl'))}</th>
              <th>${escapeHTML(t('ss_rule_schedule_type'))}</th>
              <th class="num">${escapeHTML(t('ss_rule_est_amount'))}</th>
              <th class="center">${escapeHTML(t('ss_actions'))}</th>
            </tr>
          </thead>
          <tbody>
            ${
              rules.length
                ? rules
                    .map((r) => {
                      const schedDesc =
                        r.schedule_type === 'fixed_cycle'
                          ? `${t('ss_sched_fixed')} (${r.interval_months || 1}m)`
                          : (r.windows || []).map((w) => `${w.label || ''} [${String(w.start_month).padStart(2, '0')}–${String(w.end_month).padStart(2, '0')}]`).join(', ') || t('ss_sched_windowed');
                      return `<tr>
                        <td data-label="${escapeHTML(t('ss_rule_title_lbl'))}"><strong>${escapeHTML(r.title)}</strong>${r.is_active ? '' : ` <span class="ss-badge ss-badge-low">${escapeHTML(t('ss_rule_inactive'))}</span>`}</td>
                        <td data-label="${escapeHTML(t('ss_rule_schedule_type'))}">${escapeHTML(schedDesc)}</td>
                        <td data-label="${escapeHTML(t('ss_rule_est_amount'))}" class="num">${money(r.estimated_amount)}</td>
                        <td data-label="${escapeHTML(t('ss_actions'))}" class="center" style="white-space:nowrap">
                          <button type="button" class="btn btn-secondary rule-copy" data-id="${r.id}">${escapeHTML(t('ss_rem_copy_expense'))}</button>
                          <button type="button" class="btn btn-secondary rule-edit" data-id="${r.id}">${escapeHTML(t('ss_edit'))}</button>
                          <button type="button" class="btn btn-danger rule-del" data-id="${r.id}">${escapeHTML(t('ss_delete'))}</button>
                        </td>
                      </tr>`;
                    })
                    .join('')
                : `<tr><td colspan="4" class="center" style="padding:14px;color:#64748b">${escapeHTML(t('ss_no_records'))}</td></tr>`
            }
          </tbody>
        </table>
      </div>
    </div>

    <!-- 3. ΕΚΚΡΕΜΕΙΣ ΕΡΓΑΣΙΕΣ & ΣΥΝΤΗΡΗΣΗ (TO-DO) -->
    <div class="card ss-form">
      <h3 id="ss-task-title" style="margin-top:0">${escapeHTML(t('ss_tasks_title'))}</h3>
      <form id="ss-task-form">
        <div class="form-grid">
          <label>${escapeHTML(t('ss_task_title_lbl'))}<input name="title" required placeholder="${escapeHTML(t('ss_task_title_ph'))}"></label>
          <label>${escapeHTML(t('ss_apartment'))}
            <select name="apartment_id">
              <option value="">${escapeHTML(t('ss_owner_whole_building'))}</option>
              ${bApts.map((a) => `<option value="${a.id}">${escapeHTML(a.name)}</option>`).join('')}
            </select>
          </label>
          <label>${escapeHTML(t('ss_task_priority'))}
            <select name="priority">
              <option value="low">${escapeHTML(t('ss_prio_low'))}</option>
              <option value="normal" selected>${escapeHTML(t('ss_prio_normal'))}</option>
              <option value="high">${escapeHTML(t('ss_prio_high'))}</option>
            </select>
          </label>
          <label>${escapeHTML(t('ss_unsettled_status'))}
            <select name="status">
              <option value="pending">${escapeHTML(t('ss_task_st_pending'))}</option>
              <option value="in_progress">${escapeHTML(t('ss_task_st_in_progress'))}</option>
              <option value="completed">${escapeHTML(t('ss_task_st_completed'))}</option>
              <option value="cancelled">${escapeHTML(t('ss_task_st_cancelled'))}</option>
            </select>
          </label>
          <label>${escapeHTML(t('ss_task_due_date'))}<input name="due_date" type="date"></label>
          <label>${escapeHTML(t('ss_task_est_cost'))}<input name="estimated_cost" type="number" step="0.01" min="0" placeholder="0"></label>
          <label>${escapeHTML(t('ss_description'))}<input name="description" type="text"></label>
        </div>
        <div style="display:flex;gap:8px">
          <button type="submit" id="ss-task-sub" class="btn">${escapeHTML(t('ss_save'))}</button>
          <button type="button" id="ss-task-can" class="btn btn-secondary" hidden>${escapeHTML(t('ss_cancel'))}</button>
        </div>
      </form>

      <div style="overflow-x:auto;margin-top:12px">
        <table class="data-table ss-card-table">
          <thead>
            <tr>
              <th>${escapeHTML(t('ss_task_title_lbl'))}</th>
              <th>${escapeHTML(t('ss_apartment'))}</th>
              <th class="center">${escapeHTML(t('ss_task_priority'))}</th>
              <th class="center">${escapeHTML(t('ss_unsettled_status'))}</th>
              <th>${escapeHTML(t('ss_task_due_date'))}</th>
              <th class="num">${escapeHTML(t('ss_task_est_cost'))}</th>
              <th class="center">${escapeHTML(t('ss_actions'))}</th>
            </tr>
          </thead>
          <tbody>
            ${
              tasks.length
                ? tasks
                    .map((tk) => {
                      const aptName = bApts.find((a) => a.id === tk.apartment_id)?.name || t('ss_owner_whole_building');
                      return `<tr>
                        <td data-label="${escapeHTML(t('ss_task_title_lbl'))}"><strong>${escapeHTML(tk.title)}</strong>${tk.description ? `<div style="font-size:0.78rem;color:#64748b">${escapeHTML(tk.description)}</div>` : ''}</td>
                        <td data-label="${escapeHTML(t('ss_apartment'))}">${escapeHTML(aptName)}</td>
                        <td data-label="${escapeHTML(t('ss_task_priority'))}" class="center">${priorityBadge(tk.priority)}</td>
                        <td data-label="${escapeHTML(t('ss_unsettled_status'))}" class="center">${taskStatusBadge(tk.status)}</td>
                        <td data-label="${escapeHTML(t('ss_task_due_date'))}">${fmtDate(tk.due_date)}</td>
                        <td data-label="${escapeHTML(t('ss_task_est_cost'))}" class="num">${money(tk.estimated_cost)}</td>
                        <td data-label="${escapeHTML(t('ss_actions'))}" class="center" style="white-space:nowrap">
                          ${!tk.linked_bill_id ? `<button type="button" class="btn task-convert" data-id="${tk.id}">${escapeHTML(t('ss_task_convert'))}</button>` : ''}
                          <button type="button" class="btn btn-secondary task-edit" data-id="${tk.id}">${escapeHTML(t('ss_edit'))}</button>
                          <button type="button" class="btn btn-danger task-del" data-id="${tk.id}">${escapeHTML(t('ss_delete'))}</button>
                        </td>
                      </tr>`;
                    })
                    .join('')
                : `<tr><td colspan="7" class="center" style="padding:14px;color:#64748b">${escapeHTML(t('ss_no_records'))}</td></tr>`
            }
          </tbody>
        </table>
      </div>
    </div>`;

  // --- Reminder actions ---
  const triggerCopy = async (ruleId, windowId = null) => {
    const qs = new URLSearchParams({ year: String(appState.year), month: String(appState.month) });
    if (windowId) qs.set('window_id', String(windowId));
    try {
      const tpl = await api(`/api/recurring-rules/${ruleId}/copy-template?${qs.toString()}`);
      openPrefilledExpense(tpl);
    } catch (err) {
      alert(err.message);
    }
  };

  body.querySelectorAll('.rem-copy').forEach((btn) =>
    btn.addEventListener('click', () => triggerCopy(Number(btn.dataset.rule), btn.dataset.win ? Number(btn.dataset.win) : null))
  );
  body.querySelectorAll('.rule-copy').forEach((btn) =>
    btn.addEventListener('click', () => triggerCopy(Number(btn.dataset.id), null))
  );
  body.querySelectorAll('.rem-act').forEach((btn) =>
    btn.addEventListener('click', async () => {
      try {
        await api(`/api/recurring-rules/${btn.dataset.rule}/action`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            action: btn.dataset.act,
            occurrence_year: Number(btn.dataset.y),
            occurrence_month: Number(btn.dataset.m),
            window_id: btn.dataset.win ? Number(btn.dataset.win) : null,
          }),
        });
        window.refreshHeaderKpis?.(true);
        renderPlanningTab(body, ctx);
      } catch (err) {
        alert(err.message);
      }
    })
  );

  // --- Rule form wiring ---
  const rForm = body.querySelector('#ss-rule-form');
  const winBox = body.querySelector('#ss-rule-windows-box');
  const winRows = body.querySelector('#ss-win-rows');
  const syncRuleForm = () => {
    const isFixed = rForm.elements.schedule_type.value === 'fixed_cycle';
    body.querySelector('#ss-rule-interval-wrap').hidden = !isFixed;
    body.querySelector('#ss-rule-anchor-wrap').hidden = !isFixed;
    winBox.hidden = isFixed;
    body.querySelector('#ss-rule-prof-wrap').hidden = rForm.elements.allocation_target.value !== 'profile';
  };
  const bindWinDel = () => {
    winRows.querySelectorAll('.win-del').forEach((b) =>
      b.addEventListener('click', () => { if (winRows.children.length > 1) b.closest('.ss-win-row').remove(); })
    );
  };
  rForm.elements.schedule_type.addEventListener('change', syncRuleForm);
  rForm.elements.allocation_target.addEventListener('change', syncRuleForm);
  body.querySelector('#ss-add-win-btn').addEventListener('click', () => {
    winRows.insertAdjacentHTML('beforeend', renderWindowRow({ start_month: 1, end_month: 3 }));
    bindWinDel();
  });
  bindWinDel();
  syncRuleForm();

  const resetRuleForm = () => {
    state.editingRuleId = null;
    rForm.reset();
    winRows.innerHTML = renderWindowRow({ start_month: 4, end_month: 6 });
    bindWinDel();
    syncRuleForm();
    body.querySelector('#ss-rule-title').textContent = t('ss_rules_new');
    body.querySelector('#ss-rule-sub').textContent = t('ss_save');
    body.querySelector('#ss-rule-can').hidden = true;
  };
  body.querySelector('#ss-rule-can').addEventListener('click', resetRuleForm);

  body.querySelectorAll('.rule-edit').forEach((btn) =>
    btn.addEventListener('click', () => {
      const r = rules.find((x) => String(x.id) === btn.dataset.id);
      if (!r) return;
      state.editingRuleId = r.id;
      rForm.elements.title.value = r.title || '';
      rForm.elements.schedule_type.value = r.schedule_type || 'windowed';
      rForm.elements.interval_months.value = r.interval_months || 1;
      rForm.elements.anchor_month.value = r.anchor_month || 1;
      rForm.elements.shared_supply_id.value = r.shared_supply_id ? String(r.shared_supply_id) : '';
      rForm.elements.allocation_target.value = r.allocation_target || 'profile';
      rForm.elements.allocation_profile_id.value = r.allocation_profile_id ? String(r.allocation_profile_id) : '';
      rForm.elements.estimated_amount.value = r.estimated_amount ?? '';
      rForm.elements.notes.value = r.notes || '';
      rForm.elements.track_settlement.checked = Boolean(r.track_settlement);
      rForm.elements.is_active.checked = r.is_active !== false;
      winRows.innerHTML = (r.windows?.length ? r.windows : [{ start_month: 1, end_month: 3 }]).map(renderWindowRow).join('');
      bindWinDel();
      syncRuleForm();
      body.querySelector('#ss-rule-title').textContent = t('ss_rules_edit');
      body.querySelector('#ss-rule-sub').textContent = t('ss_save_changes');
      body.querySelector('#ss-rule-can').hidden = false;
      rForm.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    })
  );

  body.querySelectorAll('.rule-del').forEach((btn) =>
    btn.addEventListener('click', async () => {
      if (!confirm(t('ss_confirm_delete'))) return;
      await api(`/api/recurring-rules/${btn.dataset.id}`, { method: 'DELETE' });
      window.refreshHeaderKpis?.(true);
      renderPlanningTab(body, ctx);
    })
  );

  rForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(rForm);
    const isFixed = fd.get('schedule_type') === 'fixed_cycle';
    const windows = isFixed
      ? []
      : [...winRows.querySelectorAll('.ss-win-row')].map((row, idx) => ({
          label: row.querySelector('.win-label').value || null,
          start_month: Number(row.querySelector('.win-start').value),
          end_month: Number(row.querySelector('.win-end').value),
          estimated_amount: row.querySelector('.win-amt').value !== '' ? Number(row.querySelector('.win-amt').value) : null,
          is_prepaid_or_free: row.querySelector('.win-prepaid').checked,
          sort_order: idx,
        }));
    const payload = {
      building_id: bid,
      title: fd.get('title'),
      schedule_type: fd.get('schedule_type'),
      interval_months: isFixed ? Number(fd.get('interval_months') || 1) : null,
      anchor_month: isFixed ? Number(fd.get('anchor_month') || 1) : null,
      shared_supply_id: fd.get('shared_supply_id') ? Number(fd.get('shared_supply_id')) : null,
      allocation_target: fd.get('allocation_target'),
      allocation_profile_id: fd.get('allocation_target') === 'profile' && fd.get('allocation_profile_id') ? Number(fd.get('allocation_profile_id')) : null,
      estimated_amount: fd.get('estimated_amount') !== '' ? Number(fd.get('estimated_amount')) : null,
      track_settlement: rForm.elements.track_settlement.checked,
      is_active: rForm.elements.is_active.checked,
      notes: fd.get('notes') || null,
      windows,
    };
    try {
      await api(state.editingRuleId ? `/api/recurring-rules/${state.editingRuleId}` : '/api/recurring-rules', {
        method: state.editingRuleId ? 'PUT' : 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      resetRuleForm();
      window.refreshHeaderKpis?.(true);
      renderPlanningTab(body, ctx);
    } catch (err) {
      alert(err.message);
    }
  });

  // --- Task form wiring ---
  const tForm = body.querySelector('#ss-task-form');
  const resetTaskForm = () => {
    state.editingTaskId = null;
    tForm.reset();
    body.querySelector('#ss-task-title').textContent = t('ss_tasks_title');
    body.querySelector('#ss-task-sub').textContent = t('ss_save');
    body.querySelector('#ss-task-can').hidden = true;
  };
  body.querySelector('#ss-task-can').addEventListener('click', resetTaskForm);

  body.querySelectorAll('.task-edit').forEach((btn) =>
    btn.addEventListener('click', () => {
      const tk = tasks.find((x) => String(x.id) === btn.dataset.id);
      if (!tk) return;
      state.editingTaskId = tk.id;
      tForm.elements.title.value = tk.title || '';
      tForm.elements.apartment_id.value = tk.apartment_id ? String(tk.apartment_id) : '';
      tForm.elements.priority.value = tk.priority || 'normal';
      tForm.elements.status.value = tk.status || 'pending';
      tForm.elements.due_date.value = tk.due_date || '';
      tForm.elements.estimated_cost.value = tk.estimated_cost ?? '';
      tForm.elements.description.value = tk.description || '';
      body.querySelector('#ss-task-title').textContent = t('ss_tasks_edit');
      body.querySelector('#ss-task-sub').textContent = t('ss_save_changes');
      body.querySelector('#ss-task-can').hidden = false;
      tForm.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    })
  );

  body.querySelectorAll('.task-del').forEach((btn) =>
    btn.addEventListener('click', async () => {
      if (!confirm(t('ss_confirm_delete'))) return;
      await api(`/api/maintenance-tasks/${btn.dataset.id}`, { method: 'DELETE' });
      window.refreshHeaderKpis?.(true);
      renderPlanningTab(body, ctx);
    })
  );

  tForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(tForm);
    const payload = {
      building_id: bid,
      apartment_id: fd.get('apartment_id') ? Number(fd.get('apartment_id')) : null,
      title: fd.get('title'),
      priority: fd.get('priority'),
      status: fd.get('status'),
      due_date: fd.get('due_date') || null,
      estimated_cost: fd.get('estimated_cost') !== '' ? Number(fd.get('estimated_cost')) : null,
      description: fd.get('description') || null,
    };
    try {
      await api(state.editingTaskId ? `/api/maintenance-tasks/${state.editingTaskId}` : '/api/maintenance-tasks', {
        method: state.editingTaskId ? 'PUT' : 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      resetTaskForm();
      window.refreshHeaderKpis?.(true);
      renderPlanningTab(body, ctx);
    } catch (err) {
      alert(err.message);
    }
  });

  // --- Convert Task to Expense dialog ---
  body.querySelectorAll('.task-convert').forEach((btn) =>
    btn.addEventListener('click', () => {
      const tk = tasks.find((x) => String(x.id) === btn.dataset.id);
      if (!tk) return;
      const dlg = document.createElement('dialog');
      dlg.style.cssText = 'border:1px solid #94a3b8;border-radius:10px;padding:18px;max-width:480px;width:92%';
      dlg.innerHTML = `
        <h3 style="margin-top:0">${escapeHTML(t('ss_task_convert'))}: ${escapeHTML(tk.title)}</h3>
        <form id="ss-conv-form" class="ss-form">
          <div class="form-grid" style="grid-template-columns:1fr 1fr">
            <label>${escapeHTML(t('ss_bill_date'))}<input name="bill_date" type="date" value="${getDefaultDate()}" required></label>
            <label>${escapeHTML(t('ss_amount_eur'))}<input name="amount" type="number" step="0.01" min="0" value="${tk.estimated_cost ?? 0}" required></label>
            <label>${escapeHTML(t('ss_allocation_mode'))}
              <select name="allocation_target" id="ss-conv-target">
                <option value="owner_only">${escapeHTML(t('ss_mode_owner_only'))}</option>
                <option value="profile">${escapeHTML(t('ss_mode_profile'))}</option>
                <option value="apartments">${escapeHTML(t('ss_mode_apartments'))}</option>
              </select>
            </label>
            <label id="ss-conv-prof-wrap" hidden>${escapeHTML(t('ss_allocation_profile'))}
              <select name="allocation_profile_id">
                <option value="">${escapeHTML(t('ss_profile_select_ph'))}</option>
                ${bProfiles.map((p) => `<option value="${p.id}">${escapeHTML(p.name)}</option>`).join('')}
              </select>
            </label>
            <label id="ss-conv-owner-wrap">${escapeHTML(t('ss_owner_apt_optional'))}
              <select name="owner_apartment_id">
                <option value="">${escapeHTML(t('ss_owner_whole_building'))}</option>
                ${bApts.map((a) => `<option value="${a.id}" ${tk.apartment_id === a.id ? 'selected' : ''}>${escapeHTML(a.name)}</option>`).join('')}
              </select>
            </label>
          </div>
          <div id="ss-conv-apts-wrap" class="member-grid" hidden>
            ${bApts.map((a) => `<label class="member-item"><input type="checkbox" name="capt_${a.id}" value="${a.id}" ${tk.apartment_id === a.id ? 'checked' : ''}><span>${escapeHTML(a.name)}</span></label>`).join('')}
          </div>
          <label class="ss-check-inline" style="margin:8px 0"><input type="checkbox" name="track_settlement"><span>${escapeHTML(t('ss_track_settlement'))}</span></label>
          <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px">
            <button type="button" class="btn btn-secondary" id="ss-conv-cancel">${escapeHTML(t('ss_cancel'))}</button>
            <button type="submit" class="btn">${escapeHTML(t('ss_task_convert'))}</button>
          </div>
        </form>`;
      document.body.append(dlg);
      const cf = dlg.querySelector('#ss-conv-form');
      const syncConv = () => {
        const tg = cf.elements.allocation_target.value;
        dlg.querySelector('#ss-conv-prof-wrap').hidden = tg !== 'profile';
        dlg.querySelector('#ss-conv-owner-wrap').hidden = tg !== 'owner_only';
        dlg.querySelector('#ss-conv-apts-wrap').hidden = tg !== 'apartments';
      };
      cf.elements.allocation_target.addEventListener('change', syncConv);
      syncConv();
      dlg.querySelector('#ss-conv-cancel').addEventListener('click', () => { dlg.close(); dlg.remove(); });
      cf.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const fd = new FormData(cf);
        const tg = fd.get('allocation_target');
        const payload = {
          bill_date: fd.get('bill_date'),
          billing_year: appState.year,
          billing_month: appState.month,
          amount: Number(fd.get('amount') || 0),
          description: tk.title,
          allocation_target: tg,
          allocation_profile_id: tg === 'profile' && fd.get('allocation_profile_id') ? Number(fd.get('allocation_profile_id')) : null,
          owner_apartment_id: tg === 'owner_only' && fd.get('owner_apartment_id') ? Number(fd.get('owner_apartment_id')) : null,
          target_apartment_ids: tg === 'apartments' ? bApts.filter((a) => cf.elements[`capt_${a.id}`]?.checked).map((a) => a.id) : [],
          track_settlement: tg !== 'owner_only' && cf.elements.track_settlement.checked,
        };
        try {
          await api(`/api/maintenance-tasks/${tk.id}/convert-to-expense`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
          dlg.close();
          dlg.remove();
          window.refreshHeaderKpis?.(true);
          await refreshUnsettledBadge();
          renderPlanningTab(body, ctx);
        } catch (err) {
          alert(err.message);
        }
      });
      dlg.showModal();
    })
  );
}
