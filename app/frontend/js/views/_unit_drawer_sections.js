/**
 * Koinohrista v2 — Unit Card Side Drawer Section Builders.
 * Renders Owners, Rent Summary, Read-Only Period Assessments (`<details>` breakdown),
 * and Specific Bills (`<details>` per-payer shares) inside `<dialog class="dialog-drawer">`.
 * Keeps guide attributes strictly outside `<dialog>`.
 */

import { formatLocalizedDate, formatLocalizedMonth, t } from "../core/i18n.js";
import { createEl } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";
import { buildPaymentProfileAction } from "./_payment_profiles.js";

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
    if (ownerActions?.onPaymentProfiles && !card.is_magic_link && own.can_manage_payment_profile) {
      badges.push(buildPaymentProfileAction({
        targetUuid: own.unit_owner_uuid,
        canEdit: Boolean(own.can_manage_payment_profile),
        reason: own.payment_profile_reason || t("payment_profiles.read_only_reason"),
        onOpen: (_targetUuid, trigger) => ownerActions.onPaymentProfiles(own, trigger),
      }));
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

export function buildPayerBalancesSection(card, lang) {
  const rowsData = card.payer_balances || [];
  if (rowsData.length === 0) {
    return null;
  }
  const rows = rowsData.map((row) => {
    const cur = row.currency || card.base_currency;
    const metrics = [
      ["common_charges_due", "finance_v2.filter_common_charges"],
      ["specific_bills_due", "unit_card.unit_standalone"],
      ["rent_due", "payments.domain_rent"],
    ].filter(([field]) => Number(row[field]) > 0)
      .map(([field, label]) => buildMetricCell(t(label), formatCurrency(row[field], cur, lang)));
    if (Number(row.free_credit_available || 0) > 0) {
      metrics.push(
        buildMetricCell(
          t("tenant_portal.free_credit_label"),
          formatCurrency(row.free_credit_available, cur, lang),
        ),
      );
    }
    if (Number(row.restricted_credit_amount || 0) > 0) {
      metrics.push(
        buildMetricCell(
          t("tenant_portal.restricted_credit_label"),
          formatCurrency(row.restricted_credit_amount, cur, lang),
        ),
      );
    }
    return createEl("article", { className: "card stack" }, [
      createEl("div", { className: "card-header" }, [
        createEl("strong", { text: row.payer_name }),
        createEl("span", {
          className: "badge badge-neutral",
          text: `${responsibilityLabel(row.payer_responsibility)} · ${cur}`,
        }),
      ]),
      createEl("div", { className: "summary-metrics" }, metrics),
    ]);
  });

  return createEl("details", { className: "disclosure" }, [
    createEl("summary", {}, [createEl("span", { text: t("unit_card.payer_balances_title") })]),
    createEl("div", { className: "stack" }, rows),
  ]);
}

export function buildRentSection(card, lang, rentLink, paymentAction) {
  const rent = card.rent_summary;
  if (!rent) {
    return null;
  }
  const cur = rent.currency || card.base_currency;

  return createEl("section", { className: "unit-card-section stack-sm" }, [
    createEl("div", { className: "cluster-between" }, [
      createEl("div", { className: "cluster" }, [
        createEl("h3", { text: t("unit_card.section_rent") }),
        rentLink,
      ]),
      createEl("span", { className: STATUS_BADGE_MAP[rent.status] || "badge badge-neutral", text: t(`status.${rent.status || "unpaid"}`) }),
    ]),
    createEl("p", { className: "text-sm text-secondary", text: rent.tenant_name }),
    createEl("div", { className: "summary-metrics" }, [
      buildMetricCell(t("unit_card.monthly_rent_label"), formatCurrency(rent.monthly_rent, cur, lang)),
      buildMetricCell(t("unit_card.amount_due"), formatCurrency(rent.amount_due, cur, lang)),
      buildMetricCell(t("unit_card.amount_paid"), formatCurrency(rent.amount_paid, cur, lang)),
      buildMetricCell(t("unit_card.balance_due"), formatCurrency(rent.balance_due, cur, lang)),
    ]),
    paymentAction ? createEl("div", { className: "cluster" }, [paymentAction]) : null,
  ]);
}

export function buildUnpaidRentSection(cycles, lang, formatCoverage, onCollect) {
  const unpaid = cycles.filter((cycle) => Number(cycle.balance_due) > 0);
  return createEl("section", { className: "unit-card-section stack" }, unpaid.length
    ? unpaid.map((cycle) => createEl("article", { className: "card stack-sm" }, [
      createEl("h3", { text: formatCoverage(cycle.period_start, cycle.period_end, lang) }),
      cycle.payer_name ? createEl("p", { className: "text-secondary", text: cycle.payer_name }) : null,
      createEl("div", { className: "summary-metrics" }, [
        buildMetricCell(t("unit_card.amount_due"), formatCurrency(cycle.amount_due, cycle.currency, lang)),
        buildMetricCell(t("unit_card.amount_paid"), formatCurrency(cycle.amount_paid, cycle.currency, lang)),
        buildMetricCell(t("unit_card.balance_due"), formatCurrency(cycle.balance_due, cycle.currency, lang)),
      ]),
      cycle.can_record_payment && onCollect ? createEl("button", {
        type: "button", className: "btn btn-secondary btn-sm", text: t("actions.record_collection"),
        "data-drawer-focus": `rent-${cycle.charge_uuid}-${cycle.lease_payer_uuid}`,
        onClick: (event) => onCollect(cycle, event.currentTarget),
      }) : null,
    ]))
    : [createEl("p", { className: "text-secondary", text: t("unit_card.no_unpaid_rent") })]);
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

export function buildAssessmentCard(assess, card, lang, collectAction = null) {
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

  const breakdownEl = buildExpenseBreakdownDetails(assess.expense_breakdown, cur, lang);
  if (breakdownEl) {
    children.push(breakdownEl);
  }
  if (collectAction) children.push(createEl("div", { className: "cluster" }, [collectAction]));
  return createEl("article", { className: "card stack" }, children);
}

export function buildSpecificBillCard(bill, card, lang) {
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
          createEl("span", { text: t("unit_card.bill_payers_title") }),
          createEl("span", { className: "badge badge-neutral num", text: String(bill.payer_settlements.length) }),
        ]),
        createEl("div", {}, payerRows),
      ]),
    );
  }

  return createEl("article", { className: "card stack" }, children);
}
