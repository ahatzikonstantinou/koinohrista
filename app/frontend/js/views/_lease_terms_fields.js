import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { createEl, setChildren } from "../core/ui_primitives.js";
import { formatCurrency } from "../utils.js";

export function makeField(id, labelText, inputEl) {
  return createEl("div", { className: "field" }, [
    createEl("label", { for: id, text: labelText }),
    inputEl,
  ]);
}

function termField(key, input) {
  return makeField(input.id, t(`leases.${key}`), input);
}

function option(value, text) {
  return createEl("option", { value, text });
}

export function createTermFields({ lease, strategies = {}, renew = false, end }) {
  const term = lease?.active_term || lease?.rent_terms?.[0];
  const prefix = renew ? "lease-renew" : "lease";
  const cycleRule = strategies.cycle;
  const cycles = cycleRule?.override_at.includes("lease") ? cycleRule.allowed : [];
  const cycleLabel = (definition) => t(`leases.cycle_option_${definition.unit}`, definition);
  const cycle = lease
    ? createEl("input", { id: `${prefix}-billing-cycle`, readonly: true,
        value: term?.cycle ? cycleLabel(term.cycle)
          : term ? t(`leases.cycle_${term.billing_cycle === "weekly" ? "week" : "month"}`) : "" })
    : createEl("select", { id: `${prefix}-billing-cycle` }, [
        option("", t("leases.policy_default")),
        ...cycles.map((item, index) => option(index, cycleLabel(item))),
      ]);
  const effective = lease && createEl("input", {
    type: "date", id: `${prefix}-effective-from`, min: lease.start_date, max: end.value,
  });
  if (effective) end.addEventListener("input", () => { effective.max = end.value; });
  const prorationRule = strategies.proration;
  const proration = createEl("select", { id: `${prefix}-proration` }, [
    option("", t(lease ? "leases.keep_term_value" : "leases.policy_default")),
    ...(prorationRule?.override_at.includes("lease") ? prorationRule.allowed : [])
      .map((value) => option(value, t(`leases.proration_${value}`))),
  ]);
  if (!renew && [...proration.options].some((item) => item.value === term?.proration_strategy)) {
    proration.value = term.proration_strategy;
  }
  const prorationInitial = proration.value;
  const dueRule = strategies.due;
  const due = createEl("select", {
    id: `${prefix}-due-day`,
    disabled: !dueRule?.override_at.includes("lease"),
  });
  function updateDueOptions(selected) {
    const weekly = term
      ? term.billing_cycle === "weekly"
      : (cycle.value === "" ? cycleRule?.default : cycles[Number(cycle.value)])?.unit === "week";
    const min = dueRule?.minimum ?? 1;
    const max = Math.min(dueRule?.maximum ?? 31, weekly ? 7 : 31);
    const allowed = dueRule?.allowed?.map((rule) => rule.billing_day);
    const choices = due.disabled ? [] : Array.from(
      { length: Math.max(0, max - min + 1) }, (_, index) => min + index,
    ).filter((day) => !allowed?.length || allowed.includes(day));
    const defaultDay = term?.due_day ?? dueRule?.default?.billing_day;
    const defaultLabel = t(lease ? "leases.keep_term_value" : "leases.policy_default");
    setChildren(due, [
      option("", defaultDay ? `${defaultLabel} (${defaultDay})` : defaultLabel),
      ...choices.map((day) => option(day, day)),
    ]);
    due.value = choices.includes(Number(selected)) ? String(selected) : "";
  }
  if (!lease) cycle.addEventListener("change", () => updateDueOptions(due.value));
  updateDueOptions(renew ? "" : term?.due_day);

  const clause = createEl("input", {
    type: "text", id: `${prefix}-clause-code`, maxlength: 80, value: term?.clause_code ?? "",
  });
  const dueInitial = due.value;
  const clauseInitial = clause.value;
  const review = strategies.review?.default;
  return {
    element: createEl("fieldset", { id: `${prefix}-rent-terms`, className: "stack" }, [
      createEl("legend", { text: t("leases.rent_terms") }),
      createEl("div", { className: "form-grid-2" }, [
        effective ? termField("effective_from", effective) : null,
        termField("billing_cycle", cycle),
        termField("due_day", due),
        termField("proration", proration),
      ]),
      termField("clause_code", clause),
      ...[["minimum_pct", "adjustment_minimum"], ["maximum_pct", "adjustment_maximum"]]
        .filter(([bound]) => review?.[bound] != null)
        .map(([bound, key]) => createEl("p", {
          className: "text-sm", text: t(`leases.${key}`, { value: review[bound] }),
        })),
    ]),
    payload() {
      return {
        ...(effective?.value ? { effective_from: effective.value } : {}),
        ...(!lease && cycle.value !== "" ? { billing_cycle: cycles[Number(cycle.value)] } : {}),
        ...(!due.disabled && due.value !== "" && due.value !== dueInitial ? { due_day: Number(due.value) } : {}),
        ...(proration.value && proration.value !== prorationInitial ? { proration_strategy: proration.value } : {}),
        ...(clause.value !== clauseInitial ? { clause_code: clause.value.trim() || null } : {}),
      };
    },
    isValid() {
      return !effective || effective.checkValidity();
    },
  };
}

export function createHistoryFields(start, end, today) {
  const choice = createEl("select", { id: "lease-history-choice", "aria-describedby": "lease-history-help" }, [
    option("", t("leases.history_select")),
    option("defer", t("leases.history_defer")),
    option("prospective", t("leases.history_prospective")),
  ]);
  const date = createEl("input", { type: "date", id: "lease-coverage-from", min: today, value: today });
  const coverageField = termField("coverage_from", date);
  const explanation = createEl("p", { id: "lease-history-help", className: "text-sm", text: t("leases.history_help") });
  const element = createEl("fieldset", { className: "stack" }, [
    createEl("legend", { text: t("leases.history_title") }),
    explanation,
    termField("history_choice", choice),
    coverageField,
  ]);
  function sync() {
    const past = Boolean(start.value && start.value < today);
    const canStart = !end.value || end.value >= today;
    choice.options[2].disabled = !canStart;
    if (!past || (!canStart && choice.value === "prospective")) choice.value = "";
    element.hidden = !past;
    choice.required = past;
    date.max = end.value;
    date.required = past && choice.value === "prospective";
    coverageField.hidden = !date.required;
  }
  for (const input of [start, end, choice]) input.addEventListener("input", sync);
  sync();
  return {
    element,
    isValid: () => choice.checkValidity() && (!date.required || date.checkValidity()),
    payload: () => element.hidden ? {} : { coverage_from: date.required ? date.value : null },
  };
}

export function createLeaseChangeReview(dlg, button) {
  const label = button.textContent;
  const element = createEl("section", { className: "stack", hidden: true, tabindex: "-1" });
  let pending = null;
  let revision = 0;
  function reset() {
    revision++;
    pending = null;
    element.hidden = true;
    setChildren(element);
    button.textContent = label;
  }
  dlg.formEl.addEventListener("input", reset);
  return {
    element,
    reset,
    async submit(send, payload) {
      if (pending) {
        const confirmed = pending;
        reset();
        await send({ ...payload, confirmed_preview: confirmed });
        return true;
      }
      const currentRevision = revision;
      const preview = await send({ ...payload, dry_run: true });
      if (!dlg.dialogEl.open || currentRevision !== revision) return false;
      if (preview.charge_uuids.length === 0) {
        await send(payload);
        return true;
      }
      pending = preview;
      setChildren(element, [
        createEl("h3", { text: t("leases.review_title") }),
        createEl("p", { text: t("leases.review_summary", {
          count: preview.charge_uuids.length, date: formatLocalizedDate(preview.effective_from),
        }) }),
        preview.corrections.length ? createEl("ul", {}, preview.corrections.map((line) => createEl("li", {
          text: t("leases.review_difference", {
            previous: formatCurrency(line.previous, line.currency, getLanguage()),
            proposed: formatCurrency(line.proposed, line.currency, getLanguage()),
          }),
        }))) : null,
      ]);
      element.hidden = false;
      button.textContent = t("leases.confirm_change");
      element.focus();
      return false;
    },
  };
}
