import { fetchPayments, fetchRentTabOverview } from "../core/api.js";
import { formatLocalizedDate, formatLocalizedMonth, t } from "../core/i18n.js";
import { createEl, makeFieldHelp } from "../core/ui_primitives.js";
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
  state, apartmentUuid, signal,
}) {
  const { buildingUuid, year, month } = state;
  const windowStart = monthBoundary(year, month, 1);
  const windowEnd = monthBoundary(year, month + 1, 1);
  const dateTo = monthBoundary(year, month + 1, 0);

  const receipts = fetchPayments({
    buildingUuid, apartmentUuid: apartmentUuid || null, year, month, scope: "range",
    dateFrom: windowStart, dateTo, verificationStatus: "verified", paymentDomain: "rent",
  }, { signal }).then(({ items = [] }) => {
    const cashTotals = new Map();
    for (const payment of items) {
      const code = payment.currency_original;
      cashTotals.set(code, (cashTotals.get(code) || 0) + Number(payment.amount_original));
    }
    return { cashTotals, cashPending: false };
  }, () => ({ cashPending: false, cashUnavailable: true }));
  const overview = await fetchRentTabOverview(
    { buildingUuid, apartmentUuid: apartmentUuid || null, windowStart, windowEnd }, { signal },
  );

  const totals = new Map();
  const rows = [];
  const earlierRows = [];
  const reviewEntries = [];
  for (const item of overview.items) {
    const lease = {
      public_uuid: item.lease_uuid, apartment_uuid: item.apartment_uuid,
      apartment_name: item.apartment_name, tenant_name: item.tenant_name,
    };
    const payableCharges = new Set(item.targets.map((target) => target.target_uuid));
    for (const total of item.totals || []) {
      const sum = totals.get(total.currency) || {};
      for (const field of KPI_FIELDS) sum[field] = (sum[field] || 0) + Number(total[field]);
      totals.set(total.currency, sum);
    }
    for (const charge of item.charges) rows.push({ lease, charge, payable: payableCharges.has(charge.public_uuid) });
    for (const charge of item.earlier_charges) earlierRows.push({ lease, charge, payable: payableCharges.has(charge.public_uuid) });
    for (const review of item.reviews || []) reviewEntries.push({ lease, review });
  }

  return {
    year, month, totals, rows, earlierRows, receipts, cashTotals: new Map(), cashPending: true,
    payment: { buildingUuid, year, month, windowEnd },
    profileDestinations: overview.profile_destinations,
    reviews: reviewEntries,
    reviewsUnavailable: Boolean(overview.reviews_unavailable),
  };
}

function renderChargeTable(rows, lang, onPayment, onPaymentProfiles) {
  const showActions = rows.some(({ payable, profiles }) => (onPayment && payable) || profiles.length);
  const columns = ["leases.apartment_label", "leases.tenant_label", "rent_ledger.period",
    ...CHARGE_FIELDS.map((field) => `rent_ledger.${field}`), ...(showActions ? ["leases.actions_label"] : [])];
  return createEl("div", { className: "data-table-wrap" }, [
    createEl("table", { className: "data-table" }, [
      createEl("thead", {}, [
        createEl("tr", {}, columns.map((key) => createEl("th", { scope: "col", text: t(key) }))),
      ]),
      createEl("tbody", {}, rows.map(({ lease, charge, payable, profiles }) => {
        const values = [
          lease.apartment_name, lease.tenant_name || "—",
          formatRentCoverage(charge.coverage_from, charge.coverage_to, lang),
          ...CHARGE_FIELDS.map((field) => formatCurrency(charge[field], charge.currency, lang)),
        ];
        const cells = values.map((value, index) => createEl("td", {
          "data-label": t(columns[index]), className: index >= 3 ? "num" : "", text: value,
        }));
        if (showActions) cells.push(createEl("td", { "data-label": t(columns.at(-1)) }, [
          onPayment && payable ? createEl("button", {
            type: "button", className: "btn btn-secondary btn-sm", "aria-controls": "rent-payment",
            text: t("actions.record_collection"),
            onClick: (event) => onPayment({ lease, currency: charge.currency,
              chargeUuid: charge.public_uuid, returnFocusTo: event.currentTarget }),
          }) : null,
          ...profiles.map((profile) => buildPaymentProfileAction({
            targetUuid: profile.owner_uuid,
            text: t("payment_profiles.for_owner", { owner: profile.owner_name }),
            onOpen: onPaymentProfiles,
          })),
        ]));
        return createEl("tr", {}, cells);
      })),
    ]),
  ]);
}

function renderMetric(code, field, value, busy = false) {
  const title = t(`rent_ledger.${field}`);
  const [helpButton, helpPopover] = makeFieldHelp(
    `rent-metric-${code}-${field}`, title, t(`rent_ledger.help.${field}`),
  );
  return createEl("div", { className: "summary-metric" }, [
    createEl("dt", { className: "rent-metric-label text-sm text-secondary" }, [title, helpButton]),
    createEl("dd", {}, [createEl("span", { className: "num", "aria-busy": String(busy), text: value }), helpPopover]),
  ]);
}

export function renderRentSummary(data, { currency, baseCurrency, onCurrencyChange, lang }) {
  const { year, month, totals } = data;
  const currencies = [...new Set([...totals.keys(), ...data.cashTotals.keys()])].sort();
  if (!currencies.length && baseCurrency) currencies.push(baseCurrency);
  const shownCurrencies = currency ? [currency] : currencies;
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
    ...shownCurrencies.map((code) =>
      createEl("section", { className: "card stack" }, [
        createEl("h3", { text: code }),
        createEl("dl", { className: "summary-metrics" }, [
          ...(totals.has(code) ? KPI_FIELDS.map((field) =>
            renderMetric(code, field, formatCurrency(totals.get(code)[field], code, lang)),
          ) : []),
          renderMetric(code, "cash_received",
            data.cashPending ? t("rent_ledger.cash_loading") : data.cashUnavailable ? t("rent_ledger.cash_unavailable")
              : formatCurrency(data.cashTotals.get(code) || 0, code, lang),
            Boolean(data.cashPending),
          ),
        ]),
      ]),
    ),
  ];
}

export function renderRentTab(data, options) {
  const { currency, onReviewChanged, onPayment, onPaymentProfiles, lang } = options;
  const { rows, earlierRows } = data;
  const profilesByApartment = new Map();
  if (onPaymentProfiles) {
    for (const profile of data.profileDestinations) {
      const profiles = profilesByApartment.get(profile.apartment_uuid) || [];
      profiles.push(profile);
      profilesByApartment.set(profile.apartment_uuid, profiles);
    }
  }
  const visible = (source) => source.filter(({ charge }) => !currency || charge.currency === currency).map((row) => {
    const apartmentUuid = row.lease.apartment_uuid;
    const profiles = profilesByApartment.get(apartmentUuid) || [];
    profilesByApartment.delete(apartmentUuid);
    return { ...row, profiles };
  });
  const visibleRows = visible(rows);
  const visibleEarlier = visible(earlierRows);
  const recordPayment = onPayment && ((options) => onPayment({ ...data.payment, ...options }));
  const chargesHeading = createEl("h3", { text: t("rent_ledger.charges") });
  return [
    createEl("div", { className: "stack", "data-rent-summary": "" }, renderRentSummary(data, options)),
    createEl("section", { className: "card stack-sm lease-list-section" }, [
      ...(visibleRows.length
        ? [createTableWithViewToggle({
          tableKey: "leases_rent_charges",
          leftContent: chargesHeading,
          tableEl: renderChargeTable(visibleRows, lang, recordPayment, onPaymentProfiles),
          guideId: "leases-rent-density-toggle",
        })]
        : [chargesHeading, createEl("p", {
          className: "text-secondary", text: t("rent_ledger.no_charges"),
        })]),
      visibleEarlier.length ? createEl("details", { className: "disclosure" }, [
        createEl("summary", { text: t("rent_ledger.earlier_outstanding") }),
        renderChargeTable(visibleEarlier, lang, recordPayment, onPaymentProfiles),
      ]) : null,
    ]),
    renderLeaseReviews(data.reviews, {
      lang, unavailable: data.reviewsUnavailable, onChanged: async (request) => {
        await request;
        await onReviewChanged?.();
      },
    }),
  ];
}
