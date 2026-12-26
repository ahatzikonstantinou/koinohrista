/**
 * Koinohrista v2 — Bill Ingestion Drawer Pure Line Builders, Decimal Math & Split Validation.
 * Cohesive internal module imported by `./_ingestion_drawer.js` (unidirectional DAG).
 * Keeps guide attributes strictly outside `<dialog>` modals.
 */

import { formatLocalizedMonth, t } from "../core/i18n.js";
import { createEl } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";

export const COLLECTION_MODES = ["common_charges", "standalone"];
export const BENEFICIARY_TYPES = ["building", "unit_owner"];
export const PAYER_RESPONSIBILITIES = ["tenant", "owner", "shared"];

export function decimalStrToCents(raw) {
  const canonical = parseDecimalInput(raw);
  if (!canonical || !/^-?\d+(?:\.\d+)?$/.test(canonical)) {
    return null;
  }
  const neg = canonical.startsWith("-");
  const body = neg ? canonical.slice(1) : canonical;
  const [intPart, rawFrac = ""] = body.split(".");
  if (rawFrac.length > 2 && /[1-9]/.test(rawFrac.slice(2))) {
    return null;
  }
  const cents = Number(intPart) * 100 + Number(rawFrac.padEnd(2, "0").slice(0, 2));
  if (!Number.isSafeInteger(cents)) {
    return null;
  }
  return neg ? -cents : cents;
}

export function centsToCanonicalStr(cents) {
  const abs = Math.abs(Math.round(cents));
  const whole = Math.floor(abs / 100);
  const frac = String(abs % 100).padStart(2, "0");
  return `${cents < 0 ? "-" : ""}${whole}.${frac}`;
}

export function computeSplitSumState(totalRaw, lines) {
  const totalCents = decimalStrToCents(totalRaw);
  let sumCents = 0;
  let allLinesValid = Array.isArray(lines) && lines.length > 0;
  for (const line of lines || []) {
    const c = decimalStrToCents(line.amountRaw);
    if (c === null || c <= 0) {
      allLinesValid = false;
    } else {
      sumCents += c;
    }
  }
  const hasPositiveTotal = totalCents !== null && totalCents > 0;
  const diffCents = hasPositiveTotal ? totalCents - sumCents : null;
  return {
    totalCents,
    sumCents,
    diffCents,
    hasPositiveTotal,
    allLinesValid,
    isBalanced: hasPositiveTotal && allLinesValid && diffCents === 0,
  };
}

function defaultProfileUuid(context) {
  const profiles = Array.isArray(context?.allocation_profiles) ? context.allocation_profiles : [];
  return profiles.find((p) => p.is_default)?.allocation_profile_uuid || "";
}

export function createInitialLine(job, context, lang, prefillAmount = null) {
  const payload = job?.extracted_payload || {};
  const isAptScope = job?.scope_type === "apartment";
  const apartments = Array.isArray(context?.split_apartments) ? context.split_apartments : [];
  const defaultProf = isAptScope ? "" : defaultProfileUuid(context);
  const amountSeed = prefillAmount ?? payload.amount ?? payload.total_amount ?? "";
  return {
    title: payload.title || payload.provider_name || "",
    amountRaw: amountSeed !== "" && amountSeed !== null && amountSeed !== undefined
      ? formatDecimalDisplay(amountSeed, lang, { decimals: 2 })
      : "",
    billing_year: Number(payload.billing_year || context?.year || new Date().getFullYear()),
    billing_month: Number(payload.billing_month || context?.month || new Date().getMonth() + 1),
    collection_mode: isAptScope ? "standalone" : "common_charges",
    beneficiary_type: "building",
    payer_responsibility: "tenant",
    allocation_profile_uuid: defaultProf,
    apartment_uuid: isAptScope ? (job?.scope_uuid || "") : (apartments[0]?.apartment_uuid || ""),
  };
}

export function buildInvoiceDetailsSection(invoiceMeta) {
  const metaSpecs = [
    { key: "provider_name", type: "text", label: "ingestion.provider_name_label" },
    { key: "payment_reference_code", type: "text", label: "ingestion.payment_ref_label" },
    { key: "contract_number", type: "text", label: "ingestion.contract_number_label" },
    { key: "bill_date", type: "date", label: "ingestion.bill_date_label" },
    { key: "due_date", type: "date", label: "ingestion.due_date_label" },
    { key: "provider_paid_date", type: "date", label: "ingestion.provider_paid_date_label" },
  ];
  const gridFields = metaSpecs.map((spec) => {
    const id = `ingestion-meta-${spec.key}`;
    return createEl("div", { className: "field" }, [
      createEl("label", { for: id, text: t(spec.label) }),
      createEl("input", {
        type: spec.type,
        id,
        value: invoiceMeta[spec.key] || "",
        onInput: (ev) => {
          invoiceMeta[spec.key] = ev.target.value;
        },
      }),
    ]);
  });
  const notesField = createEl("div", { className: "field", style: { marginBlockEnd: "0" } }, [
    createEl("label", { for: "ingestion-meta-notes", text: t("ingestion.notes_label") }),
    createEl("textarea", {
      id: "ingestion-meta-notes",
      rows: "2",
      maxlength: "2000",
      text: invoiceMeta.notes || "",
      onInput: (ev) => {
        invoiceMeta.notes = ev.target.value;
      },
    }),
  ]);
  return createEl("details", { className: "disclosure" }, [
    createEl("summary", { text: t("ingestion.drawer_invoice_details") }),
    createEl("div", { className: "stack" }, [
      createEl("div", { className: "ingestion-split-grid" }, gridFields),
      notesField,
    ]),
  ]);
}

export function buildSplitLineCard({
  line,
  index,
  totalLines,
  job,
  context,
  lang,
  onAmountChange,
  onModeChange,
  onRemove,
  onClearError,
}) {
  const isAptScope = job?.scope_type === "apartment";
  const apartments = Array.isArray(context?.split_apartments) ? context.split_apartments : [];
  const profiles = Array.isArray(context?.allocation_profiles) ? context.allocation_profiles : [];
  const baseYear = Number(context?.year || new Date().getFullYear());

  const yearOpts = [];
  for (let y = baseYear + 2; y >= baseYear - 3; y -= 1) {
    yearOpts.push(createEl("option", { value: String(y), text: String(y) }));
  }
  const monthOpts = Array.from({ length: 12 }, (_, i) =>
    createEl("option", { value: String(i + 1), text: formatLocalizedMonth(i + 1, lang) }),
  );

  const titleIn = createEl("input", {
    type: "text",
    id: `split-title-${index}`,
    required: true,
    maxlength: "200",
    value: line.title,
    placeholder: t("ingestion.line_title_placeholder"),
    onInput: (ev) => {
      line.title = ev.target.value;
      onClearError();
    },
  });
  const amountIn = createEl("input", {
    type: "text",
    inputmode: "decimal",
    id: `split-amount-${index}`,
    required: true,
    autocomplete: "off",
    "data-line-amount-idx": String(index),
    value: line.amountRaw,
    placeholder: t("ingestion.total_amount_placeholder"),
    onInput: (ev) => {
      const prev = line.amountRaw;
      line.amountRaw = ev.target.value;
      onAmountChange(line.amountRaw, prev);
    },
  });

  const beneficiarySelect = /** @type {HTMLSelectElement} */ (
    createEl(
      "select",
      { id: `split-beneficiary-${index}`, onChange: (ev) => { line.beneficiary_type = ev.target.value; } },
      BENEFICIARY_TYPES.map((b) => createEl("option", { value: b, text: t(`ingestion.beneficiary_${b}`) })),
    )
  );
  beneficiarySelect.value = line.beneficiary_type || "building";

  const payerSelect = /** @type {HTMLSelectElement} */ (
    createEl(
      "select",
      { id: `split-payer-${index}`, onChange: (ev) => { line.payer_responsibility = ev.target.value; } },
      PAYER_RESPONSIBILITIES.map((p) => createEl("option", { value: p, text: t(`ingestion.payer_${p}`) })),
    )
  );
  payerSelect.value = line.payer_responsibility;

  const monthSelect = /** @type {HTMLSelectElement} */ (
    createEl("select", { id: `split-month-${index}`, onChange: (ev) => { line.billing_month = Number(ev.target.value); } }, monthOpts)
  );
  monthSelect.value = String(line.billing_month);

  const yearSelect = /** @type {HTMLSelectElement} */ (
    createEl("select", { id: `split-year-${index}`, onChange: (ev) => { line.billing_year = Number(ev.target.value); } }, yearOpts)
  );
  yearSelect.value = String(line.billing_year);

  const modeSelect = /** @type {HTMLSelectElement} */ (
    createEl(
      "select",
      {
        id: `split-mode-${index}`,
        disabled: isAptScope,
        onChange: (ev) => {
          line.collection_mode = ev.target.value;
          onModeChange();
        },
      },
      [
        isAptScope ? null : createEl("option", { value: "common_charges", text: t("ingestion.mode_common_charges") }),
        createEl("option", {
          value: "standalone",
          disabled: !isAptScope && apartments.length === 0 && profiles.length === 0,
          text: t("ingestion.mode_standalone"),
        }),
      ],
    )
  );
  modeSelect.value = isAptScope ? "standalone" : (line.collection_mode || "common_charges");

  const targetFields = [];
  if (!isAptScope && line.collection_mode === "common_charges") {
    const profSelect = /** @type {HTMLSelectElement} */ (
      createEl(
        "select",
        { id: `split-profile-${index}`, onChange: (ev) => { line.allocation_profile_uuid = ev.target.value; } },
        [
          createEl("option", { value: "", text: t("ingestion.profile_default_auto") }),
          ...profiles.map((p) => createEl("option", { value: p.allocation_profile_uuid, text: p.name })),
        ],
      )
    );
    profSelect.value = line.allocation_profile_uuid || "";
    targetFields.push(createEl("div", { className: "field" }, [
      createEl("label", { for: `split-profile-${index}`, text: t("ingestion.line_profile_label") }),
      profSelect,
    ]));
  } else if (!isAptScope && line.collection_mode === "standalone") {
    const aptSelect = /** @type {HTMLSelectElement} */ (
      createEl(
        "select",
        {
          id: `split-apt-${index}`,
          required: true,
          onChange: (ev) => {
            line.apartment_uuid = ev.target.value;
            onClearError();
          },
        },
        [
          createEl("option", { value: "", text: t("ingestion.select_apartment_placeholder") }),
          ...apartments.map((a) => createEl("option", { value: a.apartment_uuid, text: a.name })),
        ],
      )
    );
    aptSelect.value = line.apartment_uuid || "";
    targetFields.push(createEl("div", { className: "field" }, [
      createEl("label", { for: `split-apt-${index}`, text: t("ingestion.line_apartment_label") }),
      aptSelect,
    ]));
  }

  const removeBtn = totalLines > 1
    ? createEl("button", {
        type: "button",
        className: "btn btn-ghost text-sm",
        text: t("ingestion.remove_split_line"),
        onClick: () => onRemove(index),
      })
    : null;

  return createEl("article", { className: "ingestion-split-line stack" }, [
    createEl("div", { className: "ingestion-split-line-head" }, [
      createEl("strong", { text: t("ingestion.line_number_label", { num: index + 1 }) }),
      removeBtn,
    ]),
    createEl("div", { className: "ingestion-split-grid" }, [
      createEl("div", { className: "field" }, [createEl("label", { for: `split-title-${index}`, text: t("ingestion.line_title_label") }), titleIn]),
      createEl("div", { className: "field" }, [createEl("label", { for: `split-amount-${index}`, text: t("ingestion.line_amount_label") }), amountIn]),
      createEl("div", { className: "field" }, [createEl("label", { for: `split-beneficiary-${index}`, text: t("ingestion.line_beneficiary_label") }), beneficiarySelect]),
      createEl("div", { className: "field" }, [createEl("label", { for: `split-payer-${index}`, text: t("ingestion.line_payer_label") }), payerSelect]),
      createEl("div", { className: "field" }, [createEl("label", { for: `split-month-${index}`, text: t("ingestion.line_period_month_label") }), monthSelect]),
      createEl("div", { className: "field" }, [createEl("label", { for: `split-year-${index}`, text: t("ingestion.line_period_year_label") }), yearSelect]),
      createEl("div", { className: "field" }, [createEl("label", { for: `split-mode-${index}`, text: t("ingestion.line_mode_label") }), modeSelect]),
      ...targetFields,
    ]),
  ]);
}

export function validateAndBuildConfirmPayload({ job, totalAmountRaw, lines, invoiceMeta, currency, lang }) {
  const totalCents = decimalStrToCents(totalAmountRaw);
  if (totalCents === null || totalCents <= 0) {
    return { ok: false, errorMessage: t("ingestion.error_total_invalid"), focusTotal: true };
  }

  const isAptScope = job.scope_type === "apartment";
  const builtLines = [];
  let sumCents = 0;

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    if (!line.title.trim()) {
      return { ok: false, errorMessage: t("ingestion.error_line_title_required", { num: i + 1 }) };
    }
    const lineCents = decimalStrToCents(line.amountRaw);
    if (lineCents === null || lineCents <= 0) {
      return { ok: false, errorMessage: t("ingestion.error_line_amount_invalid", { num: i + 1 }) };
    }
    const mode = isAptScope ? "standalone" : (line.collection_mode || "common_charges");
    if (!isAptScope && mode === "standalone" && !line.apartment_uuid && !line.allocation_profile_uuid) {
      return { ok: false, errorMessage: t("ingestion.error_line_apartment_required", { num: i + 1 }) };
    }
    sumCents += lineCents;
    builtLines.push({
      title: line.title.trim(),
      amount_base: centsToCanonicalStr(lineCents),
      billing_year: Number(line.billing_year),
      billing_month: Number(line.billing_month),
      payer_responsibility: line.payer_responsibility || "tenant",
      collection_mode: mode,
      silo: line.beneficiary_type === "unit_owner" ? "ownership" : "building",
      beneficiary_type: line.beneficiary_type || "building",
      apartment_uuid: mode === "standalone" && !isAptScope && line.apartment_uuid ? line.apartment_uuid : null,
      allocation_profile_uuid: mode === "common_charges" && !isAptScope && line.allocation_profile_uuid ? line.allocation_profile_uuid : null,
      bill_date: invoiceMeta.bill_date || null,
      due_date: invoiceMeta.due_date || null,
      provider_name: invoiceMeta.provider_name.trim() || null,
      provider_paid_date: invoiceMeta.provider_paid_date || null,
      contract_number: invoiceMeta.contract_number.trim() || null,
      payment_reference_code: invoiceMeta.payment_reference_code.trim() || null,
      currency_original: currency,
      base_currency: currency,
      notes: invoiceMeta.notes.trim() || null,
    });
  }

  if (sumCents !== totalCents) {
    return {
      ok: false,
      errorMessage: t("ingestion.error_sum_mismatch", {
        sum: formatCurrency(centsToCanonicalStr(sumCents), currency, lang),
        total: formatCurrency(centsToCanonicalStr(totalCents), currency, lang),
      }),
    };
  }

  return {
    ok: true,
    payload: {
      total_amount: centsToCanonicalStr(totalCents),
      lines: builtLines,
    },
  };
}
