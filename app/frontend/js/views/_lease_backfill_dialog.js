import { ApiError, commitRentBackfill, generateIdempotencyKey, previewRentBackfill } from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, setChildren, showToast } from "../core/ui_primitives.js";
import { formatCurrency } from "../utils.js";
import { createBaseDialog } from "./_lease_modals.js";
import { formatRentCoverage } from "./_lease_rent_tab.js";
import { makeField } from "./_lease_terms_fields.js";

const key = (name) => `rent_backfill.${name}`;
const label = (name, params) => t(key(name), params);
const targetKey = (period, payer) => `${period}/${payer}`;
const issues = new Set([
  "invalid_historical_terms", "invalid_historical_parties", "issued_coverage_differs",
  "overlapping_issued_charge", "not_yet_issuable", "incomplete_issued_payer_allocations",
]);
const totalsFields = [
  "charges", "verified_paid", "pending_payment", "existing_settled", "proposed_settlement",
  "outstanding", "credit", "unassigned", "new_cash_received",
];
const payerFields = [
  "amount_due", "verified_paid", "pending_payment", "existing_settled",
  "balance_before", "proposed_settlement", "balance_after",
];

function nextDay(isoDate) {
  const date = new Date(`${isoDate}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + 1);
  return date.toISOString().slice(0, 10);
}

function facts(entries) {
  return createEl("dl", { className: "cluster" }, entries.map(([name, value]) =>
    createEl("div", { className: "stack" }, [
      createEl("dt", { className: "text-sm text-secondary", text: t(name) }),
      createEl("dd", { className: "text-sm", text: value }),
    ]),
  ));
}

function termDetails(term, lang, coverageOnly = false) {
  const range = (from, to) => to ? formatRentCoverage(from, to, lang)
    : `${formatLocalizedDate(from, lang)} – ${t("leases.open_ended")}`;
  const coverage = term.coverage_from
    ? range(term.coverage_from, term.coverage_to) : label("coverage_deferred");
  return facts([
    ["leases.effective_from", range(term.valid_from, term.valid_to)],
    [key("automatic_coverage"), coverage],
    ...(coverageOnly ? [] : [
      ["leases.monthly_rent_label", formatCurrency(term.monthly_amount, term.currency, lang)],
      ["leases.billing_cycle", t(`leases.cycle_${term.billing_cycle === "weekly" ? "week" : "month"}`)],
      ["leases.due_day", term.due_day],
      ["leases.proration", t(`leases.proration_${term.proration_strategy}`)],
      ...(term.clause_code ? [["leases.clause_code", term.clause_code]] : []),
    ]),
  ]);
}

function payerTable(cycle, view) {
  const period = cycle.period.period_start;
  const columns = [key("payer"), ...payerFields.map(key), key("select_payer")];
  return createEl("div", { className: "data-table-wrap" }, [
    createEl("table", { className: "data-table" }, [
      createEl("thead", {}, [createEl("tr", {}, columns.map((column) =>
        createEl("th", { scope: "col", text: t(column) }),
      ))]),
      createEl("tbody", {}, cycle.payers.map((payer) => {
        const name = view.payerNames.get(payer.payer_uuid) || label("unknown_payer", { id: payer.payer_uuid });
        const target = targetKey(period, payer.payer_uuid);
        const values = [
          name,
          ...payerFields.map((field) => formatCurrency(payer[field], cycle.currency, view.lang)),
          !cycle.issue && Number(payer.balance_before) > 0
            ? createEl("input", {
                type: "checkbox", checked: view.selected.has(target), disabled: Boolean(view.through),
                "aria-label": label("select_target", { payer: name, period: formatLocalizedDate(period, view.lang) }),
                onChange: (event) => view.select(target, event.target.checked),
              })
            : "—",
        ];
        return createEl("tr", {}, values.map((value, index) => createEl("td", {
          "data-label": t(columns[index]),
          className: index > 0 && index < values.length - 1 ? "num" : "",
        }, value)));
      })),
    ]),
  ]);
}

function cycleDetails(cycle, view) {
  const { period, currency, issue } = cycle;
  const range = formatRentCoverage(period.coverage_from, period.coverage_to, view.lang);
  const issueText = issue && label(issues.has(issue.code) ? `issue_${issue.code}` : "issue_unknown");
  return createEl("details", {
    className: "card stack",
    "data-cycle-start": period.period_start,
    open: view.openCycles.has(period.period_start),
  }, [
    createEl("summary", {}, [
      range,
      currency ? ` · ${formatCurrency(cycle.amount_due, currency, view.lang)}` : "",
      ` · ${issueText || label(cycle.issued_charge_uuid ? "already_issued" : "to_issue")}`,
    ]),
    cycle.payers.length ? payerTable(cycle, view) : null,
  ]);
}

function previewDetails(preview, view) {
  const years = new Map();
  for (const cycle of preview.cycles) {
    const year = cycle.period.period_start.slice(0, 4);
    if (!years.has(year)) years.set(year, []);
    years.get(year).push(cycle);
  }
  return [
    createEl("details", { className: "card stack" }, [
      createEl("summary", { text: t("leases.rent_terms") }),
      ...preview.terms.map((term) => termDetails(term, view.lang)),
    ]),
    ...preview.totals.map(({ currency, ...total }) => createEl("section", { className: "card stack" }, [
      createEl("h3", { text: currency }),
      facts(totalsFields.map((field) => [key(field), formatCurrency(total[field], currency, view.lang)])),
    ])),
    preview.coverage_updates.length ? createEl("section", { className: "card stack" }, [
      createEl("h3", { text: label("coverage_updates") }),
      ...preview.coverage_updates.map((term) => termDetails(term, view.lang, true)),
    ]) : null,
    ...Array.from(years, ([year, cycles]) => createEl("details", { className: "card stack", open: true }, [
      createEl("summary", { text: year }),
      ...cycles.map((cycle) => cycleDetails(cycle, view)),
    ])),
  ];
}

export function createLeaseBackfillDialog({ hostContainer, onCommitted }) {
  const dlg = createBaseDialog({
    hostContainer, id: "rent-backfill", titleId: "rent-backfill-title",
    initialTitle: label("title"), closeOnBackdrop: false,
  });
  const start = createEl("input", { id: "rent-backfill-from", type: "date", required: true });
  const end = createEl("input", { id: "rent-backfill-through", type: "date", required: true });
  const through = createEl("select", { id: "rent-backfill-settlement" });
  const status = createEl("p", { className: "text-sm text-secondary", role: "status", tabindex: "-1" });
  const results = createEl("div", { className: "stack" });
  const previewBtn = createEl("button", { type: "submit", className: "btn btn-secondary" });
  const commitBtn = createEl("button", { type: "button", className: "btn btn-primary", onClick: confirm });
  const cancelBtn = createEl("button", { type: "button", className: "btn btn-secondary", "data-dialog-close": true });
  setChildren(dlg.footerHost, [cancelBtn, previewBtn, commitBtn]);

  let session;
  let request;
  let plan;
  let committing = false;
  const selected = new Set();
  const isCurrent = (current) => dlg.dialogEl.open && request === current;

  function syncControls() {
    start.disabled = end.disabled = through.disabled = previewBtn.disabled = Boolean(request);
    commitBtn.disabled = Boolean(request) || !plan;
    dlg.closeBtn.disabled = cancelBtn.disabled = committing;
    results.inert = Boolean(request);
    dlg.formEl.setAttribute("aria-busy", String(Boolean(request)));
  }

  function invalidate(clearResults = false) {
    plan = null;
    dlg.errorEl.hidden = true;
    status.textContent = label("preview_required");
    if (clearResults) {
      through.value = "";
      selected.clear();
      through.closest(".field").hidden = true;
      setChildren(results);
    }
    syncControls();
  }

  function togglePayers() {
    const disabled = Boolean(through.value);
    if (disabled) selected.clear();
    for (const input of results.querySelectorAll("input[type=checkbox]")) {
      if (disabled) input.checked = false;
      input.disabled = disabled;
    }
  }

  for (const input of [start, end]) input.addEventListener("input", () => invalidate(true));
  through.addEventListener("change", () => {
    togglePayers();
    invalidate();
  });

  function renderPreview(preview) {
    const limit = through.value;
    const cycles = preview.cycles.filter(({ issue }) => !issue);
    setChildren(through, [
      createEl("option", { value: "", text: label("no_settlement_limit") }),
      ...cycles.map(({ period }) => createEl("option", {
        value: period.period_start,
        text: formatRentCoverage(period.coverage_from, period.coverage_to, session.lang),
      })),
    ]);
    through.value = cycles.some(({ period }) => period.period_start === limit) ? limit : "";
    through.closest(".field").hidden = !cycles.length;
    const openCycles = new Set(Array.from(results.querySelectorAll("details[open][data-cycle-start]"),
      (cycle) => cycle.dataset.cycleStart));
    setChildren(results, previewDetails(preview, {
      ...session, through: through.value, selected, openCycles,
      select(target, checked) {
        if (checked) selected.add(target);
        else selected.delete(target);
        invalidate();
      },
    }));
  }

  function showError(error) {
    dlg.errorEl.textContent = error instanceof ApiError ? error.userMessage : t("errors.unknown_error");
    dlg.errorEl.hidden = false;
  }

  async function loadPreview({ stale = false, focus = true } = {}) {
    if (request || !dlg.dialogEl.open || !dlg.formEl.reportValidity()) return;
    const windowStart = start.value;
    if (end.value < windowStart) {
      dlg.errorEl.textContent = label("invalid_range");
      dlg.errorEl.hidden = false;
      return;
    }
    const payload = {
      window_start: windowStart,
      window_end: nextDay(end.value),
      settled_through_period: through.value || null,
      selected_payers: through.value ? [] : Array.from(selected, (target) => {
        const [period_start, payer_uuid] = target.split("/");
        return { period_start, payer_uuid };
      }),
    };
    plan = null;
    dlg.errorEl.hidden = true;
    status.textContent = label(stale ? "stale_loading" : "loading");
    const current = new AbortController();
    request = current;
    syncControls();
    try {
      const preview = await previewRentBackfill(session.leaseUuid, payload, { signal: current.signal });
      if (!isCurrent(current)) return;
      renderPreview(preview);
      const complete = preview.cycles.length > 0 && preview.cycles.every(({ issue }) => !issue);
      if (complete) {
        plan = {
          payload: { ...payload, preview_fingerprint: preview.fingerprint },
          idempotencyKey: generateIdempotencyKey(),
        };
      }
      status.textContent = [
        stale ? label("stale_refreshed") : "",
        label(!preview.cycles.length ? "no_cycles" : complete ? "ready" : "incomplete"),
      ].filter(Boolean).join(" ");
    } catch (error) {
      if (!isCurrent(current)) return;
      status.textContent = label(stale ? "stale_failed" : "preview_required");
      showError(error);
    } finally {
      if (isCurrent(current)) {
        request = null;
        syncControls();
        if (focus) status.focus();
      }
    }
  }

  async function confirm() {
    if (request || !plan || !dlg.dialogEl.open) return;
    const current = new AbortController();
    request = current;
    committing = true;
    dlg.errorEl.hidden = true;
    status.textContent = label("committing");
    syncControls();
    let conflict = false;
    try {
      await commitRentBackfill(session.leaseUuid, plan.payload, {
        signal: current.signal, idempotencyKey: plan.idempotencyKey,
      });
    } catch (error) {
      if (!isCurrent(current)) return;
      conflict = error instanceof ApiError && error.isConflict;
      if (!conflict) {
        status.textContent = label("commit_failed");
        showError(error);
      }
    }
    if (!isCurrent(current)) return;
    request = null;
    committing = false;
    syncControls();
    if (conflict) {
      invalidate(true);
      await loadPreview({ stale: true });
    } else if (dlg.errorEl.hidden) {
      closeDialog(dlg.dialogEl);
      showToast(label("committed"), { variant: "success" });
      onCommitted?.();
    } else {
      status.focus();
    }
  }

  function reset() {
    request?.abort();
    request = null;
    committing = false;
    session = null;
    plan = null;
    selected.clear();
  }

  dlg.formEl.addEventListener("submit", (event) => {
    event.preventDefault();
    loadPreview();
  });
  dlg.dialogEl.addEventListener("cancel", (event) => {
    if (committing) event.preventDefault();
  });
  dlg.dialogEl.addEventListener("close", () => {
    if (!dlg.dialogEl.open) reset();
  });

  return {
    open(lease, propertyToday, trigger) {
      reset();
      session = {
        leaseUuid: lease.public_uuid,
        lang: getLanguage(),
        payerNames: new Map(lease.payers?.map((payer) => [
          payer.public_uuid, payer.payer_name || payer.full_name,
        ])),
      };
      const throughDate = lease.end_date && lease.end_date < propertyToday ? lease.end_date : propertyToday;
      for (const input of [start, end]) {
        input.min = lease.start_date;
        input.max = throughDate;
      }
      start.value = lease.start_date;
      end.value = throughDate;
      dlg.titleEl.textContent = label("title");
      dlg.closeBtn.setAttribute("aria-label", t("actions.close"));
      cancelBtn.textContent = t("actions.cancel");
      previewBtn.textContent = label("preview");
      commitBtn.textContent = label("confirm");
      setChildren(dlg.bodyHost, [
        dlg.errorEl,
        createEl("p", { text: [lease.apartment_name, lease.tenant_name].filter(Boolean).join(" · ") }),
        createEl("p", { className: "text-sm text-secondary", text: label("help") }),
        createEl("div", { className: "form-grid-2" }, [
          makeField(start.id, label("from"), start),
          makeField(end.id, label("through"), end),
        ]),
        makeField(through.id, label("settlement_limit"), through),
        status,
        results,
      ]);
      invalidate(true);
      openDialog(dlg.dialogEl, { returnFocusTo: trigger });
      loadPreview({ focus: false });
    },
    destroy() {
      reset();
      dlg.teardown();
      dlg.dialogEl.remove();
    },
  };
}
