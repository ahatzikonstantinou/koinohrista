/**
 * Koinohrista v2 — Payments & Receipts View (Vanilla ES6+).
 * Responds to `periodChanged` & `buildingChanged`, supports status filters
 * (all / pending_review / verified / rejected), Table-to-Card (<768px),
 * 8s Delayed-Commit Undo Toast payment recording, Verify/Reject approvals,
 * per-payment Receipt PDF downloads, and `data-guide-id` hooks outside `<dialog>`.
 */

import {
  ApiError,
  fetchPayments,
  rejectPayment,
  verifyPayment,
  withButtonLock,
} from "../core/api.js";
import { formatLocalizedDate, getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren, showToast } from "../core/ui_primitives.js";
import { formatCurrency } from "../utils.js";
import { openCreatePaymentDialog } from "./_payments_modals.js";

const FILTER_SPECS = [
  { key: "all", status: null, labelKey: "payments.filter_all" },
  { key: "pending_review", status: "pending_review", labelKey: "payments.filter_pending" },
  { key: "verified", status: "verified", labelKey: "payments.filter_verified" },
  { key: "rejected", status: "rejected", labelKey: "payments.filter_rejected" },
];

function statusBadgeClass(status) {
  if (status === "verified") {
    return "status-badge is-verified";
  }
  if (status === "rejected") {
    return "status-badge is-rejected";
  }
  return "status-badge is-pending";
}

function statusLabel(status) {
  if (status === "verified") {
    return t("payments.status_verified");
  }
  if (status === "rejected") {
    return t("payments.status_rejected");
  }
  return t("payments.status_pending_review");
}

function methodLabel(method) {
  const key = `quick_payment.method_${method}`;
  return t(key) === key ? method : t(key);
}

function buildPaymentsTable(items, lang, { onVerify, onReject }) {
  const rows = items.map((item) => {
    const currency = item.base_currency || "EUR";
    const actionBtns = [];

    if (item.receipt_pdf_url) {
      actionBtns.push(
        createEl("a", {
          className: "btn btn-secondary btn-sm",
          href: item.receipt_pdf_url,
          target: "_blank",
          rel: "noopener",
          text: t("payments.action_receipt_pdf"),
        }),
      );
    }
    if (item.can_verify && item.verification_status === "pending_review") {
      actionBtns.push(
        createEl("button", {
          type: "button",
          className: "btn btn-success btn-sm",
          text: t("payments.action_verify"),
          onClick: (ev) => onVerify(item, ev.currentTarget),
        }),
        createEl("button", {
          type: "button",
          className: "btn btn-danger btn-sm",
          text: t("payments.action_reject"),
          onClick: (ev) => onReject(item, ev.currentTarget),
        }),
      );
    }

    const payerText = item.payer_name || item.payer_type;
    const referenceSub = item.reference_code
      ? createEl("div", { className: "text-xs text-muted", text: item.reference_code })
      : null;

    return createEl("tr", {}, [
      createEl("td", {
        "data-label": t("payments.col_date"),
        text: formatLocalizedDate(item.payment_date, lang),
      }),
      createEl("td", {
        "data-label": t("payments.col_apartment"),
        text: item.apartment_name,
      }),
      createEl("td", { "data-label": t("payments.col_payer") }, [
        createEl("span", { text: payerText }),
        referenceSub,
      ]),
      createEl("td", {
        "data-label": t("payments.col_method"),
        text: methodLabel(item.payment_method),
      }),
      createEl("td", {
        "data-label": t("payments.col_amount"),
        className: "numeric",
        text: formatCurrency(item.amount_base ?? 0, currency, lang),
      }),
      createEl("td", { "data-label": t("payments.col_status") }, [
        createEl("span", {
          className: statusBadgeClass(item.verification_status),
          text: statusLabel(item.verification_status),
        }),
      ]),
      createEl("td", { "data-label": t("payments.col_actions") }, [
        createEl("div", { className: "cluster" }, actionBtns),
      ]),
    ]);
  });

  const headers = [
    t("payments.col_date"),
    t("payments.col_apartment"),
    t("payments.col_payer"),
    t("payments.col_method"),
    t("payments.col_amount"),
    t("payments.col_status"),
    t("payments.col_actions"),
  ];

  return createEl("div", { className: "card table-wrap" }, [
    createEl("table", { className: "table table-responsive-cards" }, [
      createEl(
        "thead",
        {},
        [createEl("tr", {}, headers.map((label) => createEl("th", { text: label })))],
      ),
      createEl("tbody", {}, rows),
    ]),
  ]);
}

/**
 * Mount the Payments view.
 * @param {{ root: HTMLElement, store: any }} ctx
 * @returns {Promise<() => void>}
 */
export async function mount({ root, store }) {
  const mainArea = createEl("div", { className: "stack" });
  const dialogHost = createEl("div", {});
  setChildren(root, [mainArea, dialogHost]);

  let unmounted = false;
  let activeFilter = "all";
  let activeScope = "period";
  let dateFrom = "";
  let dateTo = "";
  let lastVm = null;

  async function handleVerify(item, btn) {
    await withButtonLock(btn, async () => {
      try {
        await verifyPayment(item.public_uuid, {});
        showToast(t("payments.verified_toast"), { variant: "success" });
        await loadAndRender();
      } catch (err) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
          variant: "danger",
        });
      }
    });
  }

  async function handleReject(item, btn) {
    const reason = globalThis.prompt?.(t("payments.reject_reason_prompt")) ?? "";
    await withButtonLock(btn, async () => {
      try {
        await rejectPayment(item.public_uuid, reason.trim() || null);
        showToast(t("payments.rejected_toast"), { variant: "success" });
        await loadAndRender();
      } catch (err) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
          variant: "danger",
        });
      }
    });
  }

  function renderView() {
    if (unmounted || !lastVm) {
      return;
    }
    const vm = lastVm;
    const lang = getLanguage();

    const headerActions = [];
    if (Number(vm.pending_review_count) > 0) {
      headerActions.push(
        createEl("span", {
          className: "status-badge is-pending",
          text: t("payments.pending_badge", { count: vm.pending_review_count }),
        }),
      );
    }
    if (vm.can_write) {
      headerActions.push(
        createEl("button", {
          type: "button",
          className: "btn btn-primary",
          "data-guide-id": "payments-add-btn",
          text: t("payments.add_btn"),
          onClick: () =>
            openCreatePaymentDialog({
              dialogHost,
              vm,
              onCommitted: () => loadAndRender(),
            }),
        }),
      );
    }

    const header = createEl("div", { className: "view-header", "data-guide-id": "payments-header" }, [
      createEl("div", { className: "stack-xs" }, [
        createEl("h1", { className: "view-title", text: t("payments.title") }),
        createEl("p", { className: "text-muted", text: t("payments.subtitle") }),
      ]),
      createEl("div", { className: "cluster" }, headerActions),
    ]);

    const filterButtons = FILTER_SPECS.map((spec) =>
      createEl("button", {
        type: "button",
        className: activeFilter === spec.key ? "btn btn-primary btn-sm" : "btn btn-secondary btn-sm",
        text: t(spec.labelKey),
        onClick: () => {
          activeFilter = spec.key;
          loadAndRender();
        },
      }),
    );

    const scopeControls = ["period", "range", "all"].map((sc) =>
      createEl("button", {
        type: "button",
        className: activeScope === sc ? "btn btn-primary btn-sm" : "btn btn-ghost btn-sm",
        text: t(`period_filter.${sc}`),
        onClick: () => {
          if (activeScope !== sc) {
            activeScope = sc;
            loadAndRender();
          }
        },
      }),
    );

    if (activeScope === "range") {
      scopeControls.push(
        createEl("input", {
          type: "date",
          className: "input-sm",
          "aria-label": t("period_filter.from"),
          title: t("period_filter.from"),
          value: dateFrom,
          onChange: (ev) => {
            dateFrom = ev.target.value || "";
            loadAndRender();
          },
        }),
        createEl("input", {
          type: "date",
          className: "input-sm",
          "aria-label": t("period_filter.to"),
          title: t("period_filter.to"),
          value: dateTo,
          onChange: (ev) => {
            dateTo = ev.target.value || "";
            loadAndRender();
          },
        }),
      );
    }

    const toolbar = createEl(
      "div",
      { className: "card cluster-between", "data-guide-id": "payments-filters" },
      [
        createEl("div", { className: "cluster" }, filterButtons),
        createEl("div", { className: "cluster" }, scopeControls),
      ],
    );

    const content =
      Array.isArray(vm.items) && vm.items.length > 0
        ? buildPaymentsTable(vm.items, lang, {
            onVerify: handleVerify,
            onReject: handleReject,
          })
        : createEl("div", { className: "card empty-state" }, [
            createEl("p", { className: "text-muted", text: t("payments.empty_state") }),
          ]);

    setChildren(mainArea, [header, toolbar, content]);
  }

  async function loadAndRender() {
    if (unmounted) {
      return;
    }
    const state = store.getState();
    if (!state.buildingUuid) {
      return;
    }
    renderSkeleton(mainArea, 4, "card");
    try {
      const spec = FILTER_SPECS.find((s) => s.key === activeFilter);
      const vm = await fetchPayments({
        buildingUuid: state.buildingUuid,
        year: state.year,
        month: activeScope === "period" ? state.month : null,
        scope: activeScope,
        dateFrom: activeScope === "range" && dateFrom ? dateFrom : null,
        dateTo: activeScope === "range" && dateTo ? dateTo : null,
        verificationStatus: spec?.status || null,
      });
      if (unmounted) {
        return;
      }
      lastVm = vm;
      renderView();
    } catch (err) {
      if (unmounted) {
        return;
      }
      setChildren(mainArea, [
        createEl("div", { className: "alert alert-danger" }, [
          createEl("span", {
            text: err instanceof ApiError ? err.userMessage : t("errors.unknown_error"),
          }),
        ]),
      ]);
    }
  }

  const unsubPeriod = store.on("periodChanged", () => loadAndRender());
  const unsubBuilding = store.on("buildingChanged", () => loadAndRender());
  const unsubLang = onLanguageChange(() => renderView());

  await loadAndRender();

  return () => {
    unmounted = true;
    unsubPeriod();
    unsubBuilding();
    unsubLang();
  };
}
