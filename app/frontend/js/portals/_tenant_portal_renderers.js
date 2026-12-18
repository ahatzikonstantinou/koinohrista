/**
 * Koinohrista v2 — Minimal Tenant Portal Pure DOM Renderers.
 * Builds the Anti-Phishing Trust Banner, 1-Tap Smart Copy-Helpers (`2s ✓`),
 * `<details>` Period Charges Breakdown, PDF Links, and Static PWA Install Card.
 * Zero HTML string injection, zero frameworks, zero admin chrome.
 */

import { formatLocalizedDate, formatLocalizedMonth, t } from "../core/i18n.js";
import { bindCopyHelper, createEl } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";

const STATUS_BADGE_MAP = {
  paid: "badge badge-success",
  partially_paid: "badge badge-warning",
  unpaid: "badge badge-danger",
  not_applicable: "badge badge-neutral",
};

function buildMetric(label, valueText) {
  return createEl("div", { className: "portal-metric" }, [
    createEl("span", { className: "text-xs text-secondary", text: label }),
    createEl("strong", { className: "num", text: valueText }),
  ]);
}

export function renderPortalIdentityCard(vm, lang) {
  const unitLabel = vm.floor
    ? `${vm.apartment_name} (${t("units.floor_label", { floor: vm.floor })})`
    : vm.apartment_name;
  const periodLabel = `${formatLocalizedMonth(vm.month, lang)} ${vm.year}`;
  const badges = [
    createEl("span", { className: "badge badge-info", text: periodLabel }),
  ];
  if (vm.has_overdue) {
    badges.push(createEl("span", { className: "badge badge-danger", text: t("status.overdue") }));
  }

  return createEl("section", { className: "card stack", "data-portal-section": "identity" }, [
    createEl("div", { className: "card-header", style: { marginBlockEnd: "0" } }, [
      createEl("div", {}, [
        createEl("h1", {
          text: t("tenant_portal.unit_summary", {
            building: vm.building_name,
            apartment: unitLabel,
          }),
        }),
        createEl("p", {
          className: "text-sm text-secondary",
          style: { marginBlockEnd: "0" },
          text: t("tenant_portal.tenant_greeting", { name: vm.tenant_name }),
        }),
      ]),
      createEl("div", { className: "cluster" }, badges),
    ]),
  ]);
}

export function renderTrustBanner(vm, lang) {
  const trust = vm.trust_banner;
  const verified = Boolean(trust?.iban_lock_verified);
  const bannerCls = verified
    ? "trust-banner trust-banner--verified"
    : "trust-banner trust-banner--unverified";

  const lastPaymentText =
    !trust?.is_first_payment &&
    trust?.last_payment_amount !== null &&
    trust?.last_payment_amount !== undefined &&
    trust?.last_payment_date
      ? t("tenant_portal.last_payment_value", {
          amount: formatCurrency(
            trust.last_payment_amount,
            trust.last_payment_currency || vm.base_currency,
            lang,
          ),
          date: formatLocalizedDate(trust.last_payment_date, lang),
        })
      : t("tenant_portal.first_payment_notice");

  const metaMetrics = [
    buildMetric(t("tenant_portal.beneficiary_label"), trust?.beneficiary_name || vm.building_name),
    buildMetric(t("tenant_portal.building_label"), trust?.building_name || vm.building_name),
  ];
  if (trust?.iban_masked) {
    metaMetrics.push(buildMetric(t("tenant_portal.iban_label"), trust.iban_masked));
  }

  return createEl(
    "section",
    {
      className: bannerCls,
      "data-portal-section": "trust-banner",
      "data-iban-verified": String(verified),
    },
    [
      createEl("div", { className: "trust-banner-header" }, [
        createEl("h2", {
          style: { marginBlockEnd: "0" },
          text: verified
            ? t("tenant_portal.trust_banner_verified")
            : t("tenant_portal.trust_banner_unverified"),
        }),
        createEl("span", {
          className: verified ? "badge badge-success" : "badge badge-warning",
          text: verified
            ? t("tenant_portal.iban_lock_verified_badge")
            : t("tenant_portal.iban_lock_unverified_badge"),
        }),
      ]),
      createEl("div", { className: "portal-metrics-grid" }, metaMetrics),
      createEl("div", { className: "trust-last-payment" }, [
        createEl("span", {
          className: "text-secondary",
          text: `${t("tenant_portal.last_payment_title")}: `,
        }),
        createEl("strong", { text: lastPaymentText }),
      ]),
    ],
  );
}

function buildCopyHelperButton({ kind, fieldLabel, displayValue, copyValue, actionLabel, enabled }) {
  const statusEl = createEl("span", { className: "copy-helper-status", text: actionLabel });
  const btn = createEl(
    "button",
    {
      type: "button",
      className: "copy-helper-btn",
      "data-copy-kind": kind,
      disabled: !enabled,
    },
    [
      createEl("span", { className: "stack", style: { gap: "var(--space-1)" } }, [
        createEl("span", { className: "copy-helper-label", text: fieldLabel }),
        createEl("span", { className: "copy-helper-value", text: displayValue }),
      ]),
      statusEl,
    ],
  );
  if (enabled && copyValue) {
    bindCopyHelper(btn, copyValue, { statusEl });
  }
  return btn;
}

export function renderCopyHelpersCard(vm, lang) {
  const helpers = vm.copy_helpers;
  const currency = helpers?.currency || vm.base_currency;
  const totalDueNum = Number(vm.total_balance_due || 0);
  const formattedTotal = formatCurrency(vm.total_balance_due, currency, lang);

  const heroBadges = [];
  if (totalDueNum <= 0) {
    heroBadges.push(createEl("span", { className: "badge badge-success", text: t("status.paid") }));
  } else if (vm.has_overdue) {
    heroBadges.push(createEl("span", { className: "badge badge-danger", text: t("status.overdue") }));
  }
  if (Number(vm.pending_review_amount || 0) > 0) {
    heroBadges.push(
      createEl("span", {
        className: "badge badge-info",
        text: `${t("status.pending_review")}: ${formatCurrency(vm.pending_review_amount, currency, lang)}`,
      }),
    );
  }

  const canCopyIban = Boolean(helpers?.can_copy_iban && helpers?.iban_display);
  const canCopyAmount = Boolean(helpers?.can_copy_amount && Number(helpers?.amount_due || 0) > 0);
  const plainAmountCopy = formatDecimalDisplay(helpers?.amount_due ?? 0, lang, {
    decimals: 2,
    useGrouping: false,
  });

  const ibanBtn = buildCopyHelperButton({
    kind: "iban",
    fieldLabel: t("tenant_portal.iban_label"),
    displayValue: canCopyIban ? helpers.iban_display : t("tenant_portal.iban_unavailable"),
    copyValue: canCopyIban ? helpers.iban_display : "",
    actionLabel: t("actions.copy_iban"),
    enabled: canCopyIban,
  });

  const amountBtn = buildCopyHelperButton({
    kind: "amount",
    fieldLabel: t("tenant_portal.amount_due_title"),
    displayValue: canCopyAmount
      ? formatCurrency(helpers.amount_due, currency, lang)
      : t("tenant_portal.no_balance_to_copy"),
    copyValue: canCopyAmount ? plainAmountCopy : "",
    actionLabel: t("actions.copy_amount"),
    enabled: canCopyAmount,
  });

  const referenceValue = helpers?.payment_reference || "";
  const referenceBtn = buildCopyHelperButton({
    kind: "reference",
    fieldLabel: t("tenant_portal.reference_label"),
    displayValue: referenceValue,
    copyValue: referenceValue,
    actionLabel: t("actions.copy_reference"),
    enabled: Boolean(referenceValue),
  });

  return createEl("section", { className: "card stack", "data-portal-section": "copy-helpers" }, [
    createEl("div", { className: "portal-balance-hero" }, [
      createEl("div", { className: "stack", style: { gap: "var(--space-1)" } }, [
        createEl("span", { className: "text-sm text-secondary", text: t("tenant_portal.amount_due_title") }),
        createEl("strong", { className: "portal-balance-amount", text: formattedTotal }),
      ]),
      heroBadges.length > 0 ? createEl("div", { className: "cluster" }, heroBadges) : null,
    ]),
    createEl("h2", { style: { marginBlockEnd: "0" }, text: t("tenant_portal.payment_details_title") }),
    createEl("div", { className: "copy-helpers-grid" }, [ibanBtn, amountBtn, referenceBtn]),
  ]);
}

function buildExpenseBreakdownDisclosure(lines, fallbackCurrency, lang) {
  if (!Array.isArray(lines) || lines.length === 0) {
    return null;
  }
  const rows = lines.map((ln) => {
    const cur = ln.currency || fallbackCurrency;
    const grp =
      ln.display_group === "heating"
        ? t("unit_card.display_group_heating")
        : t("unit_card.display_group_general");
    const meta = [grp];
    if (ln.effective_share_pct !== null && ln.effective_share_pct !== undefined) {
      meta.push(
        `${t("unit_card.share_label")}: ${formatDecimalDisplay(ln.effective_share_pct, lang, { decimals: 2 })}%`,
      );
    }
    meta.push(`${t("unit_card.bill_total_label")}: ${formatCurrency(ln.bill_total_amount, cur, lang)}`);
    const shareAmount =
      ln.apartment_share_amount !== null && ln.apartment_share_amount !== undefined
        ? ln.apartment_share_amount
        : ln.bill_total_amount;

    return createEl("div", { className: "portal-breakdown-row" }, [
      createEl("div", {}, [
        createEl("strong", { text: ln.title }),
        createEl("div", { className: "text-xs text-secondary", text: meta.join(" · ") }),
      ]),
      createEl("strong", { className: "num", text: formatCurrency(shareAmount, cur, lang) }),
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

export function renderChargesBreakdown(vm, lang) {
  const currency = vm.base_currency;
  const blocks = [];

  if (vm.rent_summary && vm.rent_summary.status !== "not_applicable") {
    const rent = vm.rent_summary;
    const rCur = rent.currency || currency;
    blocks.push(
      createEl("article", { className: "card stack" }, [
        createEl("div", { className: "card-header", style: { marginBlockEnd: "0" } }, [
          createEl("h3", { style: { marginBlockEnd: "0" }, text: t("unit_card.section_rent") }),
          createEl("span", {
            className: STATUS_BADGE_MAP[rent.status] || "badge badge-neutral",
            text: t(`status.${rent.status || "unpaid"}`),
          }),
        ]),
        createEl("div", { className: "portal-metrics-grid" }, [
          buildMetric(t("unit_card.monthly_rent_label"), formatCurrency(rent.monthly_rent, rCur, lang)),
          buildMetric(t("unit_card.amount_paid"), formatCurrency(rent.amount_paid, rCur, lang)),
          buildMetric(t("unit_card.balance_due"), formatCurrency(rent.balance_due, rCur, lang)),
        ]),
      ]),
    );
  }

  const allAssessments = [
    ...(Array.isArray(vm.unpaid_period_assessments) ? vm.unpaid_period_assessments : []),
    ...(Array.isArray(vm.settled_period_assessments)
      ? vm.settled_period_assessments.filter((a) => a.year === vm.year && a.month === vm.month)
      : []),
  ];
  for (const assess of allAssessments) {
    const aCur = assess.currency || currency;
    const title = `${t("nav.common_charges")} — ${formatLocalizedMonth(assess.month, lang)} ${assess.year}`;
    const breakdown = buildExpenseBreakdownDisclosure(assess.expense_breakdown, aCur, lang);
    blocks.push(
      createEl("article", { className: "card stack" }, [
        createEl("div", { className: "card-header", style: { marginBlockEnd: "0" } }, [
          createEl("h3", { style: { marginBlockEnd: "0" }, text: title }),
          createEl("span", {
            className: STATUS_BADGE_MAP[assess.status] || "badge badge-neutral",
            text: t(`status.${assess.status || "unpaid"}`),
          }),
        ]),
        createEl("div", { className: "portal-metrics-grid" }, [
          buildMetric(t("unit_card.amount_due"), formatCurrency(assess.amount_due, aCur, lang)),
          buildMetric(t("unit_card.amount_paid"), formatCurrency(assess.amount_paid, aCur, lang)),
          buildMetric(t("unit_card.balance_due"), formatCurrency(assess.balance_due, aCur, lang)),
        ]),
        breakdown,
      ]),
    );
  }

  for (const bill of Array.isArray(vm.specific_bills) ? vm.specific_bills : []) {
    const bCur = bill.currency || currency;
    const periodSub = `${formatLocalizedMonth(bill.billing_month, lang)} ${bill.billing_year}`;
    blocks.push(
      createEl("article", { className: "card stack" }, [
        createEl("div", { className: "card-header", style: { marginBlockEnd: "0" } }, [
          createEl("div", {}, [
            createEl("h3", { style: { marginBlockEnd: "0" }, text: bill.title }),
            createEl("span", { className: "text-xs text-secondary", text: periodSub }),
          ]),
          createEl("span", {
            className: STATUS_BADGE_MAP[bill.status] || "badge badge-neutral",
            text: t(`status.${bill.status || "unpaid"}`),
          }),
        ]),
        createEl("div", { className: "portal-metrics-grid" }, [
          buildMetric(t("unit_card.amount_due"), formatCurrency(bill.amount_due, bCur, lang)),
          buildMetric(t("unit_card.amount_paid"), formatCurrency(bill.amount_paid, bCur, lang)),
          buildMetric(t("unit_card.balance_due"), formatCurrency(bill.balance_due, bCur, lang)),
        ]),
      ]),
    );
  }

  const body =
    blocks.length > 0
      ? createEl("div", { className: "stack" }, blocks)
      : createEl("p", {
          className: "text-secondary",
          style: { marginBlockEnd: "0" },
          text: t("tenant_portal.charges_breakdown_empty"),
        });

  return createEl(
    "details",
    {
      id: "tenant-charges-breakdown",
      className: "disclosure",
      "data-portal-section": "charges-breakdown",
      open: Number(vm.total_balance_due || 0) > 0,
    },
    [
      createEl("summary", {}, [
        createEl("span", { text: t("tenant_portal.charges_breakdown_title") }),
        createEl("span", {
          className: "badge badge-neutral num",
          text: formatCurrency(vm.total_balance_due, currency, lang),
        }),
      ]),
      body,
    ],
  );
}

export function renderOilAnchorCard(vm) {
  if (!vm?.has_oil_tank) return null;
  return createEl("section", { id: "tenant-oil-anchor", className: "card stack", "data-portal-section": "oil-anchor" }, [
    createEl("div", { className: "card-header", style: { marginBlockEnd: "0" } }, [
      createEl("h2", { style: { marginBlockEnd: "0" }, text: t("tenant_portal.oil_anchor_title") }),
      createEl("span", { className: "badge badge-info", text: t("tenant_portal.oil_anchor_badge") }),
    ]),
    createEl("p", { className: "text-sm text-secondary", style: { marginBlockEnd: "0" }, text: t("tenant_portal.oil_anchor_desc") }),
    createEl("div", { className: "cluster" }, [
      createEl("a", {
        href: "#tenant-charges-breakdown",
        className: "btn btn-secondary",
        text: t("tenant_portal.oil_anchor_cta"),
        onClick: () => {
          const el = globalThis.document?.getElementById("tenant-charges-breakdown");
          if (el && "open" in el) el.open = true;
        },
      }),
    ]),
  ]);
}

export function renderDocumentsCard(vm) {
  const links = [];
  if (vm.receipt_pdf_url) {
    links.push(createEl("a", { href: vm.receipt_pdf_url, className: "btn btn-secondary", target: "_blank", rel: "noopener noreferrer", "data-pdf-kind": "receipt", text: t("tenant_portal.receipt_pdf") }));
  }
  if (vm.notice_pdf_url) {
    links.push(createEl("a", { href: vm.notice_pdf_url, className: "btn btn-secondary", target: "_blank", rel: "noopener noreferrer", "data-pdf-kind": "notice", text: t("tenant_portal.notice_pdf") }));
  }
  if (links.length === 0) return null;
  return createEl("section", { className: "card stack", "data-portal-section": "documents" }, [
    createEl("h2", { style: { marginBlockEnd: "0" }, text: t("tenant_portal.documents_title") }),
    createEl("div", { className: "portal-pdf-actions" }, links),
  ]);
}

export function renderUpgradeCard(vm, { onOpenUpgrade = null } = {}) {
  if (!vm?.is_magic_link) return null;
  return createEl("section", { className: "card stack", "data-portal-section": "upgrade" }, [
    createEl("h2", { style: { marginBlockEnd: "0" }, text: t("tenant_portal.upgrade_title") }),
    createEl("p", { className: "text-sm text-secondary", style: { marginBlockEnd: "0" }, text: t("tenant_portal.upgrade_desc") }),
    createEl("div", { className: "cluster" }, [
      createEl("button", {
        type: "button",
        className: "btn btn-primary",
        "data-upgrade-cta": "true",
        text: t("tenant_portal.upgrade_cta"),
        onClick: onOpenUpgrade,
      }),
    ]),
  ]);
}

export function renderPwaInstallCard({ isStandalone = false, canPromptInstall = false, onPromptInstall = null } = {}) {
  if (isStandalone) return null;
  const children = [
    createEl("h2", { style: { marginBlockEnd: "0" }, text: t("tenant_portal.pwa_install_title") }),
    createEl("p", { className: "text-sm text-secondary", style: { marginBlockEnd: "0" }, text: t("tenant_portal.pwa_install_desc") }),
  ];
  if (canPromptInstall && typeof onPromptInstall === "function") {
    children.push(createEl("div", { className: "cluster" }, [
      createEl("button", { type: "button", className: "btn btn-primary", "data-pwa-install-btn": "true", text: t("tenant_portal.pwa_install_button"), onClick: onPromptInstall }),
    ]));
  } else {
    children.push(createEl("p", { className: "text-xs text-muted", style: { marginBlockEnd: "0" }, text: t("tenant_portal.pwa_install_hint") }));
  }
  return createEl("aside", { className: "pwa-install-card stack", "data-portal-section": "pwa-install" }, children);
}
