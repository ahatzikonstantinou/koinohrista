/**
 * Koinohrista v2 — Unit Card Side Drawer Section Builders.
 * Renders Owners, Rent Summary, Read-Only Period Assessments (`<details>` breakdown),
 * and Specific Bills (`<details>` per-payer shares) inside `<dialog class="dialog-drawer">`.
 * Keeps guide attributes strictly outside `<dialog>`.
 */

import { formatLocalizedDate, formatLocalizedMonth, t } from "../core/i18n.js";
import { createEl } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";

const STATUS_BADGE_MAP = {
  paid: "badge badge-success",
  partially_paid: "badge badge-warning",
  unpaid: "badge badge-danger",
  not_applicable: "badge badge-neutral",
};

function responsibilityLabel(resp) {
  if (resp === "owner") {
    return t("unit_card.responsibility_owner");
  }
  if (resp === "shared") {
    return t("unit_card.responsibility_shared");
  }
  return t("unit_card.responsibility_tenant");
}

function ownershipLabel(type) {
  if (type === "usufruct") {
    return t("unit_card.usufruct_label");
  }
  if (type === "bare_ownership") {
    return t("unit_card.bare_ownership_label");
  }
  return t("unit_card.full_ownership_label");
}

export function buildMetricCell(label, valueText) {
  return createEl("div", { className: "summary-metric" }, [
    createEl("span", { className: "text-xs text-secondary", text: label }),
    createEl("strong", { className: "num", text: valueText }),
  ]);
}

export function buildOwnersSection(card, lang, ownerActions = null) {
  const canEdit = Boolean(ownerActions?.canEdit);
  const owners = card.owners || [];
  if (owners.length === 0 && !canEdit) {
    return null;
  }
  const rows = owners.map((own) => {
    const badges = [
      createEl("span", { className: own.is_operational ? "badge badge-info" : "badge badge-neutral", text: ownershipLabel(own.ownership_type) }),
      createEl("span", { className: "badge badge-neutral num", text: `${formatDecimalDisplay(own.ownership_share_pct, lang, { decimals: 2 })}%` }),
    ];
    if (!own.is_operational) {
      badges.push(createEl("span", { className: "badge badge-warning", text: t("status.bare_ownership_exempt") }));
    }
    if (canEdit && ownerActions?.onEditOwner) {
      badges.push(
        createEl("button", {
          type: "button",
          className: "btn btn-ghost",
          text: t("actions.edit"),
          onClick: (ev) => ownerActions.onEditOwner(own, ev.currentTarget),
        }),
      );
    }
    return createEl("div", { className: "bill-row" }, [
      createEl("strong", { text: own.owner_name }),
      createEl("div", { className: "cluster" }, badges),
    ]);
  });

  const hasAnyOwner = owners.length > 0;
  const sectionTitle = hasAnyOwner ? t("unit_card.owners_title") : t("unit_card.owner_single_title");
  const addBtnLabel = hasAnyOwner ? t("owners_crud.add_btn") : t("owners_crud.add_owner_btn");

  const headerNode = canEdit && ownerActions?.onAddOwner
    ? createEl("div", { className: "card-header" }, [
        createEl("h3", { text: sectionTitle }),
        createEl("button", {
          type: "button",
          className: "btn btn-secondary",
          text: addBtnLabel,
          onClick: (ev) => ownerActions.onAddOwner(ev.currentTarget),
        }),
      ])
    : createEl("h3", { text: sectionTitle });

  return createEl("section", { className: "unit-card-section stack" }, [
    headerNode,
    rows.length > 0 ? createEl("div", {}, rows) : createEl("p", { className: "text-sm text-secondary", text: t("owners_crud.empty") }),
  ]);
}

export function buildRentSection(card, lang, onRecordPayment) {
  const rent = card.rent_summary;
  if (!rent) {
    return null;
  }
  const cur = rent.currency || card.base_currency;
  const actions = rent.can_record_payment
    ? [
        createEl("button", {
          type: "button",
          className: "btn btn-primary",
          text: t("actions.record_payment"),
          onClick: () =>
            onRecordPayment({
              apartment_uuid: card.apartment_uuid,
              amount: rent.balance_due,
              currency: cur,
              target_type: "rent",
              target_uuid: rent.lease_uuid,
              year: card.year,
              month: card.month,
              unit_card: card,
            }),
        }),
      ]
    : [];

  return createEl("section", { className: "unit-card-section stack" }, [
    createEl("div", { className: "card-header" }, [
      createEl("h3", { text: t("unit_card.section_rent") }),
      createEl("span", { className: STATUS_BADGE_MAP[rent.status] || "badge badge-neutral", text: t(`status.${rent.status || "unpaid"}`) }),
    ]),
    createEl("p", { className: "text-sm text-secondary", text: rent.tenant_name }),
    createEl("div", { className: "summary-metrics" }, [
      buildMetricCell(t("unit_card.monthly_rent_label"), formatCurrency(rent.monthly_rent, cur, lang)),
      buildMetricCell(t("unit_card.amount_due"), formatCurrency(rent.amount_due, cur, lang)),
      buildMetricCell(t("unit_card.amount_paid"), formatCurrency(rent.amount_paid, cur, lang)),
      buildMetricCell(t("unit_card.balance_due"), formatCurrency(rent.balance_due, cur, lang)),
    ]),
    actions.length > 0 ? createEl("div", { className: "cluster" }, actions) : null,
  ]);
}

function buildExpenseBreakdownDetails(lines, fallbackCurrency, lang) {
  if (!lines || lines.length === 0) {
    return null;
  }
  const rows = lines.map((ln) => {
    const cur = ln.currency || fallbackCurrency;
    const grpLabel = ln.display_group === "heating" ? t("unit_card.display_group_heating") : t("unit_card.display_group_general");
    const metaParts = [grpLabel];
    if (ln.provider_name) {
      metaParts.push(`${t("unit_card.provider_label")}: ${ln.provider_name}`);
    }
    if (ln.effective_share_pct !== null && ln.effective_share_pct !== undefined) {
      metaParts.push(`${t("unit_card.share_label")}: ${formatDecimalDisplay(ln.effective_share_pct, lang, { decimals: 2 })}%`);
    }
    metaParts.push(`${t("unit_card.bill_total_label")}: ${formatCurrency(ln.bill_total_amount, cur, lang)}`);

    const statusBadges = [
      createEl("span", {
        className: ln.is_provider_paid ? "badge badge-success" : "badge badge-neutral",
        text: ln.is_provider_paid ? t("status.provider_paid") : t("status.provider_unpaid"),
      }),
    ];
    if (ln.has_receipt_document) {
      statusBadges.push(createEl("span", { className: "badge badge-info", text: t("status.has_receipt") }));
    }

    const shareVal =
      ln.apartment_share_amount !== null && ln.apartment_share_amount !== undefined
        ? formatCurrency(ln.apartment_share_amount, cur, lang)
        : formatCurrency(ln.bill_total_amount, cur, lang);

    return createEl("div", { className: "bill-row" }, [
      createEl("div", { className: "stack", style: { gap: "var(--space-1)" } }, [
        createEl("strong", { text: ln.title }),
        createEl("span", { className: "text-xs text-secondary", text: metaParts.join(" · ") }),
        createEl("div", { className: "cluster" }, statusBadges),
      ]),
      createEl("strong", { className: "num", text: shareVal }),
    ]);
  });

  return createEl("details", { className: "disclosure" }, [
    createEl("summary", {}, [
      createEl("span", { text: t("unit_card.expenses_breakdown") }),
      createEl("span", { className: "badge badge-neutral num", text: String(lines.length) }),
    ]),
    createEl("div", {}, rows),
  ]);
}

export function buildAssessmentCard(assess, card, lang, onRecordPayment) {
  const cur = assess.currency || card.base_currency;
  const periodTitle = `${formatLocalizedMonth(assess.month, lang)} ${assess.year}`;
  const badges = [
    createEl("span", { className: STATUS_BADGE_MAP[assess.status] || "badge badge-neutral", text: t(`status.${assess.status || "unpaid"}`) }),
  ];
  if (assess.is_overdue && assess.days_overdue) {
    badges.push(createEl("span", { className: "badge badge-danger", text: t("dashboard.days_overdue", { days: assess.days_overdue }) }));
  }

  const subParts = [responsibilityLabel(assess.payer_responsibility)];
  if (assess.payer_name) {
    subParts.push(assess.payer_name);
  }
  if (assess.due_date) {
    subParts.push(`${t("unit_card.due_date")}: ${formatLocalizedDate(assess.due_date, lang)}`);
  }

  const children = [
    createEl("div", { className: "card-header" }, [
      createEl("div", {}, [
        createEl("strong", { text: periodTitle }),
        createEl("div", { className: "text-xs text-secondary", text: subParts.join(" · ") }),
      ]),
      createEl("div", { className: "cluster" }, badges),
    ]),
    createEl("div", { className: "summary-metrics" }, [
      buildMetricCell(t("unit_card.amount_due"), formatCurrency(assess.amount_due, cur, lang)),
      buildMetricCell(t("unit_card.amount_paid"), formatCurrency(assess.amount_paid, cur, lang)),
      buildMetricCell(t("unit_card.balance_due"), formatCurrency(assess.balance_due, cur, lang)),
    ]),
  ];

  if (Number(assess.pending_review_amount) > 0) {
    children.push(
      createEl("div", { className: "text-xs text-secondary" }, [
        `${t("status.pending_review")}: `,
        createEl("strong", { className: "num", text: formatCurrency(assess.pending_review_amount, cur, lang) }),
      ]),
    );
  }

  if (assess.can_record_payment) {
    children.push(
      createEl("div", { className: "cluster" }, [
        createEl("button", {
          type: "button",
          className: "btn btn-primary",
          text: t("actions.record_payment"),
          onClick: () =>
            onRecordPayment({
              apartment_uuid: card.apartment_uuid,
              amount: assess.balance_due,
              currency: cur,
              target_type: "common_charge_assessment",
              target_uuid: assess.assessment_uuid,
              year: assess.year,
              month: assess.month,
              unit_card: card,
            }),
        }),
      ]),
    );
  }

  const breakdownEl = buildExpenseBreakdownDetails(assess.expense_breakdown, cur, lang);
  if (breakdownEl) {
    children.push(breakdownEl);
  }
  return createEl("article", { className: "card stack" }, children);
}

export function buildSpecificBillCard(bill, card, lang, onRecordPayment) {
  const cur = bill.currency || card.base_currency;
  const badges = [
    createEl("span", { className: STATUS_BADGE_MAP[bill.status] || "badge badge-neutral", text: t(`status.${bill.status || "unpaid"}`) }),
  ];
  if (bill.is_overdue && bill.days_overdue) {
    badges.push(createEl("span", { className: "badge badge-danger", text: t("dashboard.days_overdue", { days: bill.days_overdue }) }));
  }
  badges.push(
    createEl("span", {
      className: bill.is_provider_paid ? "badge badge-success" : "badge badge-neutral",
      text: bill.is_provider_paid ? t("status.provider_paid") : t("status.provider_unpaid"),
    }),
  );
  if (bill.has_receipt_document) {
    badges.push(createEl("span", { className: "badge badge-info", text: t("status.has_receipt") }));
  }

  const metaParts = [`${formatLocalizedMonth(bill.billing_month, lang)} ${bill.billing_year}`, responsibilityLabel(bill.payer_responsibility)];
  if (bill.provider_name) {
    metaParts.push(`${t("unit_card.provider_label")}: ${bill.provider_name}`);
  }
  if (bill.due_date) {
    metaParts.push(`${t("unit_card.due_date")}: ${formatLocalizedDate(bill.due_date, lang)}`);
  }

  const children = [
    createEl("div", { className: "card-header" }, [
      createEl("div", {}, [
        createEl("strong", { text: bill.title }),
        createEl("div", { className: "text-xs text-secondary", text: metaParts.join(" · ") }),
      ]),
      createEl("div", { className: "cluster" }, badges),
    ]),
    createEl("div", { className: "summary-metrics" }, [
      buildMetricCell(t("unit_card.amount_due"), formatCurrency(bill.amount_due, cur, lang)),
      buildMetricCell(t("unit_card.amount_paid"), formatCurrency(bill.amount_paid, cur, lang)),
      buildMetricCell(t("unit_card.balance_due"), formatCurrency(bill.balance_due, cur, lang)),
    ]),
  ];

  if (bill.payer_settlements && bill.payer_settlements.length > 0) {
    const payerRows = bill.payer_settlements.map((ps) =>
      createEl("div", { className: "bill-row" }, [
        createEl("div", {}, [
          createEl("strong", { text: ps.payer_name }),
          createEl("div", {
            className: "text-xs text-secondary",
            text: `${responsibilityLabel(ps.payer_responsibility)} · ${formatDecimalDisplay(ps.share_pct, lang, { decimals: 2 })}%`,
          }),
        ]),
        createEl("div", { className: "cluster" }, [
          createEl("span", { className: STATUS_BADGE_MAP[ps.status] || "badge badge-neutral", text: t(`status.${ps.status || "unpaid"}`) }),
          createEl("strong", { className: "num", text: formatCurrency(ps.balance_due, ps.currency || cur, lang) }),
        ]),
      ]),
    );
    children.push(
      createEl("details", { className: "disclosure" }, [
        createEl("summary", {}, [
          createEl("span", { text: t("unit_card.payers_title") }),
          createEl("span", { className: "badge badge-neutral num", text: String(bill.payer_settlements.length) }),
        ]),
        createEl("div", {}, payerRows),
      ]),
    );
  }

  if (bill.can_record_payment) {
    children.push(
      createEl("div", { className: "cluster" }, [
        createEl("button", {
          type: "button",
          className: "btn btn-primary",
          text: t("actions.record_payment"),
          onClick: () =>
            onRecordPayment({
              apartment_uuid: card.apartment_uuid,
              amount: bill.balance_due,
              currency: cur,
              target_type: "specific_bill",
              target_uuid: bill.bill_uuid,
              year: bill.billing_year,
              month: bill.billing_month,
              unit_card: card,
            }),
        }),
      ]),
    );
  }

  return createEl("article", { className: "card stack" }, children);
}
