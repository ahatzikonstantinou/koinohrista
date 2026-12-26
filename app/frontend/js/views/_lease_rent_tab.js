import { fetchPayments, fetchRentTabOverview } from "../core/api.js";
import { formatLocalizedDate, formatLocalizedMonth, t } from "../core/i18n.js";
import { createEl } from "../core/ui_primitives.js";
import { createTableWithViewToggle } from "../core/view_mode_toggle.js";
import { formatCurrency } from "../utils.js";
import { renderLeaseReviews } from "./_lease_reviews.js";
import { buildPaymentProfileAction } from "./_payment_profiles.js";

const KPI_FIELDS = [
  "amount_due", "verified_paid", "settled", "pending_payment", "outstanding", "overdue",
  "earlier_outstanding", "earlier_overdue",
];
const CHARGE_FIELDS = ["amount_due", "verified_paid", "settled", "pending_payment", "outstanding", "overdue"];

function monthBoundary(year, month, day) {
  return new Date(Date.UTC(year, month - 1, day)).toISOString().slice(0, 10);
}

export function formatRentCoverage(from, to, lang) {
  const lastDay = new Date(`${to}T00:00:00Z`);
  lastDay.setUTCDate(lastDay.getUTCDate() - 1);
  return `${formatLocalizedDate(from, lang)} – ${formatLocalizedDate(lastDay.toISOString().slice(0, 10), lang)}`;
}

export async function fetchRentTab({
  state, apartmentUuid, leases, currency, signal, profileTargetUuid = null,
  canEditProfile = false, profileReason = null,
}) {
  const { buildingUuid, year, month } = state;
  const windowStart = monthBoundary(year, month, 1);
  const windowEnd = monthBoundary(year, month + 1, 1);
  const dateTo = monthBoundary(year, month + 1, 0);

  const [overview, cash] = await Promise.allSettled([
    fetchRentTabOverview(
      { buildingUuid, apartmentUuid: apartmentUuid || null, windowStart, windowEnd }, { signal },
    ),
    fetchPayments({
      buildingUuid, apartmentUuid: apartmentUuid || null, year, month, scope: "range",
      dateFrom: windowStart, dateTo, verificationStatus: "verified",
    }, { signal }),
  ]);
  if (overview.status === "rejected") throw overview.reason;

  const leaseByUuid = new Map(leases.map((lease) => [lease.public_uuid, lease]));
  const totals = new Map();
  const rows = [];
  const payableLeases = [];
  const reviewEntries = [];
  for (const item of overview.value.items || []) {
    const lease = leaseByUuid.get(item.lease_uuid);
    if (!lease) continue;
    if ((item.payable_currencies || []).includes(currency)) payableLeases.push(lease);
    for (const total of item.totals || []) {
      const sum = totals.get(total.currency) || {};
      for (const field of KPI_FIELDS) sum[field] = (sum[field] || 0) + Number(total[field]);
      totals.set(total.currency, sum);
    }
    for (const charge of item.charges || []) rows.push({ lease, charge });
    for (const review of item.reviews || []) reviewEntries.push({ lease, review });
  }

  const cashTotals = new Map();
  if (cash.status === "fulfilled") {
    for (const payment of cash.value.items) {
      if (payment.payment_domain !== "rent" || payment.verification_status !== "verified") continue;
      const currency = payment.currency_original;
      cashTotals.set(currency, (cashTotals.get(currency) || 0) + Number(payment.amount_original));
    }
  }
  return {
    year, month, totals, rows, cashTotals, cashUnavailable: cash.status === "rejected",
    payment: {
      buildingUuid, year, month, windowEnd, currency, payableLeases,
      profileTargetUuid, canEditProfile, profileReason,
    },
    reviews: reviewEntries,
    reviewsUnavailable: Boolean(overview.value.reviews_unavailable),
  };
}

function renderChargeTable(rows, lang) {
  const columns = ["leases.apartment_label", "leases.tenant_label", "rent_ledger.period",
    ...CHARGE_FIELDS.map((field) => `rent_ledger.${field}`)];
  return createEl("div", { className: "data-table-wrap" }, [
    createEl("table", { className: "data-table" }, [
      createEl("thead", {}, [
        createEl("tr", {}, columns.map((key) => createEl("th", { scope: "col", text: t(key) }))),
      ]),
      createEl("tbody", {}, rows.map(({ lease, charge }) => {
        const values = [
          lease.apartment_name, lease.tenant_name || "—",
          formatRentCoverage(charge.coverage_from, charge.coverage_to, lang),
          ...CHARGE_FIELDS.map((field) => formatCurrency(charge[field], charge.currency, lang)),
        ];
        return createEl("tr", {}, values.map((value, index) => createEl("td", {
          "data-label": t(columns[index]), className: index >= 3 ? "num" : "", text: value,
        })));
      })),
    ]),
  ]);
}

function renderCash({ cashUnavailable, cashTotals }, lang) {
  const amounts = [...cashTotals].sort(([a], [b]) => a.localeCompare(b));
  return createEl("section", { className: "card stack" }, [
    createEl("h2", { text: t("rent_ledger.cash_received") }),
    cashUnavailable || !amounts.length
      ? createEl("p", {
          className: "text-secondary",
          text: cashUnavailable ? t("rent_ledger.cash_unavailable") : t("rent_ledger.no_cash"),
        })
      : createEl("ul", { className: "cluster" }, amounts.map(([currency, value]) =>
          createEl("li", { className: "badge badge-neutral num", text: formatCurrency(value, currency, lang) }),
        )),
  ]);
}

export function renderRentTab(data, {
  currency, onCurrencyChange, onReviewChanged, onPayment, onPaymentProfiles, lang,
}) {
  const { year, month, totals, rows } = data;
  const currencies = [...new Set([...totals.keys(), ...data.cashTotals.keys()])].sort();
  const shownCurrencies = currency ? [currency] : currencies;
  const visibleRows = currency ? rows.filter(({ charge }) => charge.currency === currency) : rows;
  const cashData = currency
    ? { ...data, cashTotals: new Map([...data.cashTotals].filter(([code]) => code === currency)) }
    : data;

  return [
    createEl("div", { className: "cluster" }, [
      createEl("h2", { text: t("rent_ledger.period_heading", { month: formatLocalizedMonth(month, lang), year }) }),
      currencies.length > 1 ? createEl("select", {
        className: "form-control",
        "aria-label": t("rent_ledger.filter_currency"),
        onChange: (event) => onCurrencyChange(event.target.value),
      }, [
        createEl("option", { value: "", selected: !currency, text: t("rent_ledger.all_currencies") }),
        ...currencies.map((code) => createEl("option", { value: code, selected: code === currency, text: code })),
      ]) : null,
    ]),
    ...shownCurrencies.filter((code) => totals.has(code)).map((code) =>
      createEl("section", { className: "card stack" }, [
        createEl("h3", { text: code }),
        createEl("dl", { className: "cluster" }, KPI_FIELDS.map((field) =>
          createEl("div", { className: "stack" }, [
            createEl("dt", { className: "text-sm text-secondary", text: t(`rent_ledger.${field}`) }),
            createEl("dd", { className: "num", text: formatCurrency(totals.get(code)[field], code, lang) }),
          ]),
        )),
      ]),
    ),
    createEl("section", { className: "card stack" }, [
      createEl("h3", { text: t("rent_ledger.charges") }),
      data.payment.profileTargetUuid && onPaymentProfiles
        ? createEl("div", { className: "cluster" }, [buildPaymentProfileAction({
            targetUuid: data.payment.profileTargetUuid,
            canEdit: Boolean(data.payment.canEditProfile),
            reason: data.payment.profileReason || t("payment_profiles.read_only_reason"),
            onOpen: (targetUuid, trigger) => onPaymentProfiles(targetUuid, trigger),
          })])
        : null,
      onPayment && (!currency || currency === data.payment.currency) && data.payment.payableLeases.length
        ? createEl("div", { className: "cluster" }, data.payment.payableLeases.map((lease) =>
          createEl("button", {
            type: "button", className: "btn btn-secondary", "aria-controls": "rent-payment",
            text: t("rent_payment.open_for_lease", {
              lease: [lease.apartment_name, lease.tenant_name, formatLocalizedDate(lease.start_date, lang)]
                .filter(Boolean).join(" · "),
            }),
            onClick: (event) => onPayment({ ...data.payment, lease, returnFocusTo: event.currentTarget }),
          }),
        )) : null,
      visibleRows.length
        ? createTableWithViewToggle({
          tableKey: "leases_rent_charges",
          tableEl: renderChargeTable(visibleRows, lang),
          guideId: "leases-rent-density-toggle",
        })
        : createEl("p", {
          className: "text-secondary", text: t("rent_ledger.no_charges"),
        }),
    ]),
    renderCash(cashData, lang),
    renderLeaseReviews(data.reviews, {
      lang, unavailable: data.reviewsUnavailable, onChanged: async (request) => {
        await request;
        await onReviewChanged?.();
      },
    }),
  ];
}
