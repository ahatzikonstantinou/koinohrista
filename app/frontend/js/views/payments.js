import {
  ApiError,
  deletePayment,
  fetchPayments,
  rejectPayment,
  verifyPayment,
  withButtonLock,
} from "../core/api.js";
import { formatLocalizedDate, getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createEl, renderSkeleton, setChildren, showToast } from "../core/ui_primitives.js";
import { createTableWithViewToggle } from "../core/view_mode_toggle.js";
import { formatCurrency } from "../utils.js";
import { createRentPaymentDialog } from "./_rent_payment_dialog.js";
import {
  openApplyCreditDialog, openCreatePaymentDialog, openEditPaymentDialog,
  openInterSiloCashDialog, openInterSiloOffsetDialog, openRefundCreditDialog,
  openReverseCreditSourceDialog, openReverseInterSiloDialog, openReversePaymentDialog,
} from "./_payments_modals.js";
import { renderUncollectedSection } from "./_payments_uncollected.js";

const FILTER_SPECS = [
  { key: "all", status: null, labelKey: "payments.filter_all" },
  { key: "pending_review", status: "pending_review", labelKey: "payments.filter_pending" },
  { key: "verified", status: "verified", labelKey: "payments.filter_verified" },
  { key: "rejected", status: "rejected", labelKey: "payments.filter_rejected" },
];
const DOMAIN_SPECS = [
  { key: "all", domain: null, labelKey: "payments.domain_all" },
  { key: "common_charges", domain: "common_charges", labelKey: "payments.domain_common_charges" },
  { key: "private_bill", domain: "private_bill", labelKey: "payments.domain_private_bill" },
  { key: "rent", domain: "rent", labelKey: "payments.domain_rent" },
];

function statusBadgeClass(status) {
  if (status === "verified") return "status-badge is-verified";
  if (status === "rejected") return "status-badge is-rejected";
  return "status-badge is-pending";
}

function statusLabel(status) {
  if (status === "verified") return t("payments.status_verified");
  if (status === "rejected") return t("payments.status_rejected");
  return t("payments.status_pending_review");
}

function methodLabel(method) {
  const key = `quick_payment.method_${method}`;
  return t(key) === key ? method : t(key);
}

function allocationLabel(allocation) {
  if (allocation.expense_bill_title) return allocation.expense_bill_title;
  const key = allocation.target_type === "rent"
    ? "payments.allocation_target_rent"
    : allocation.target_type === "specific_bill"
      ? "payments.allocation_target_bill"
      : allocation.target_type === "advance_request_payer"
        ? "finance_v2.filter_advances"
        : allocation.common_charge_assessment_uuid
          ? "payments.allocation_target_common_charges"
          : "payments.allocation_target_unassigned";
  const period = allocation.billing_year && allocation.billing_month
    ? ` (${String(allocation.billing_month).padStart(2, "0")}/${allocation.billing_year})`
    : "";
  return `${t(key)}${period}`;
}

function buildAllocationTargets(item) {
  const allocations = Array.isArray(item.allocations) ? item.allocations : [];
  if (!allocations.length) {
    return createEl("span", { className: "text-muted", text: t("payments.allocation_none") });
  }
  return createEl("div", { className: "stack-2xs" }, allocations.map((allocation) =>
    createEl("span", {
      className: "text-xs",
      text: `${allocationLabel(allocation)} · ${formatCurrency(allocation.allocated_amount ?? 0, item.base_currency || "EUR", getLanguage())}`,
    }),
  ));
}

function buildPaymentsTable(items, lang, { onVerify, onReject, onEdit, onReverse, onDelete }) {
  const headers = [
    t("payments.col_date"), t("payments.col_apartment"), t("payments.col_payer"),
    t("payments.col_method"), t("payments.col_amount"), t("payments.col_allocations"),
    t("payments.col_status"), t("payments.col_actions"),
  ];
  const rows = items.map((item) => {
    const currency = item.base_currency || "EUR";
    const actionBtns = [];
    if (item.verification_status === "verified" && item.receipt_pdf_url) {
      actionBtns.push(createEl("a", {
        className: "btn btn-secondary btn-sm", href: item.receipt_pdf_url,
        target: "_blank", rel: "noopener", text: t("payments.action_receipt_pdf"),
      }));
    }
    if (item.can_verify && item.verification_status === "pending_review") {
      actionBtns.push(
        createEl("button", { type: "button", className: "btn btn-success btn-sm", text: t("payments.action_verify"), onClick: (ev) => onVerify(item, ev.currentTarget) }),
        createEl("button", { type: "button", className: "btn btn-danger btn-sm", text: t("payments.action_reject"), onClick: (ev) => onReject(item, ev.currentTarget) }),
      );
    }
    if (item.can_edit) {
      actionBtns.push(createEl("button", {
        type: "button", className: "btn btn-secondary btn-sm", text: t("actions.edit"),
        onClick: () => onEdit(item, item.has_linked_records),
      }));
    }
    if (item.can_reverse) {
      actionBtns.push(createEl("button", {
        type: "button", className: "btn btn-danger btn-sm", text: t("finance_v2.receipt_reverse_action"),
        onClick: () => onReverse(item),
      }));
    }
    if (item.can_delete || (item.can_edit && item.has_linked_records)) {
      actionBtns.push(createEl("button", {
        type: "button", className: "btn btn-danger btn-sm", disabled: !item.can_delete,
        title: t(item.can_delete ? "payments.delete_title" : "payments.delete_linked"),
        text: t("actions.delete"),
        onClick: (ev) => { if (item.can_delete) onDelete(item, ev.currentTarget); },
      }));
    }
    const payerText = item.payer_name || item.payer_type;
    const referenceSub = item.reference_code
      ? createEl("div", { className: "text-xs text-muted", text: item.reference_code })
      : null;
    return createEl("tr", {}, [
      createEl("td", { "data-label": headers[0], text: formatLocalizedDate(item.payment_date, lang) }),
      createEl("td", { "data-label": headers[1], text: item.apartment_name }),
      createEl("td", { "data-label": headers[2] }, [createEl("span", { text: payerText }), referenceSub]),
      createEl("td", { "data-label": headers[3], text: methodLabel(item.payment_method) }),
      createEl("td", { "data-label": headers[4], className: "numeric", text: formatCurrency(item.amount_base ?? 0, currency, lang) }),
      createEl("td", { "data-label": headers[5] }, [buildAllocationTargets(item)]),
      createEl("td", { "data-label": headers[6] }, [createEl("span", { className: statusBadgeClass(item.verification_status), text: statusLabel(item.verification_status) })]),
      createEl("td", { "data-label": headers[7] }, [createEl("div", { className: "cluster" }, actionBtns)]),
    ]);
  });

  return createEl("div", { className: "card table-wrap" }, [
    createEl("table", { className: "table table-responsive-cards" }, [
      createEl("thead", {}, [createEl("tr", {}, headers.map((label) => createEl("th", { text: label })))]),
      createEl("tbody", {}, rows),
    ]),
  ]);
}

export async function mount({ root, store }) {
  const mainArea = createEl("div", { className: "stack" });
  const dialogHost = createEl("div", {});
  const rentDialogHost = createEl("div", {});
  setChildren(root, [mainArea, dialogHost, rentDialogHost]);

  let unmounted = false;
  let activeTab = "uncollected";
  let activeFilter = "all";
  let activeDomain = "all";
  let activeScope = "period";
  let dateFrom = "";
  let dateTo = "";
  let uncollectedFilters = { kind: "all", apartmentUuid: "", party: "", period: "all_open" };
  let lastVm = null;

  const rentPayment = createRentPaymentDialog({
    hostContainer: rentDialogHost,
    formatCoverage: (from, to, lang) => {
      const lastDay = new Date(`${to}T00:00:00Z`);
      lastDay.setUTCDate(lastDay.getUTCDate() - 1);
      return `${formatLocalizedDate(from, lang)} – ${formatLocalizedDate(lastDay.toISOString().slice(0, 10), lang)}`;
    },
    onCommitted: () => loadAndRender(),
  });

  function openRentPayment(vm) {
    const state = store.getState();
    const year = state.year ?? vm.billing_year;
    const month = state.month ?? vm.billing_month;
    const apartment = (vm.apartments || []).find((apt) =>
      apt.can_write && (apt.payers || []).some((payer) => payer.lease_uuid && payer.lease_payer_uuid),
    );
    const payer = apartment?.payers?.find((candidate) => candidate.lease_uuid && candidate.lease_payer_uuid);
    if (!apartment || !payer) return;
    const nextMonth = month === 12 ? 1 : month + 1;
    const nextYear = month === 12 ? year + 1 : year;
    rentPayment.open({
      lease: {
        public_uuid: payer.lease_uuid, apartment_uuid: apartment.public_uuid,
        apartment_name: apartment.name, tenant_name: payer.payer_name,
      },
      buildingUuid: vm.building_uuid, year, month,
      windowEnd: `${nextYear}-${String(nextMonth).padStart(2, "0")}-01`,
      currency: vm.base_currency || "EUR",
      propertyToday: new Date().toISOString().slice(0, 10),
    });
  }

  async function handleVerify(item, btn) {
    await withButtonLock(btn, async () => {
      try {
        await verifyPayment(item.public_uuid, {});
        showToast(t("payments.verified_toast"), { variant: "success" });
        await loadAndRender();
      } catch (err) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
      }
    });
  }

  async function handleReject(item, btn) {
    const reason = globalThis.prompt?.(t("payments.reject_reason_prompt"))?.trim();
    if (!reason) return;
    await withButtonLock(btn, async () => {
      try {
        await rejectPayment(item.public_uuid, reason);
        showToast(t("payments.rejected_toast"), { variant: "success" });
        await loadAndRender();
      } catch (err) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
      }
    });
  }

  function renderHistoryBody(vm, lang) {
    const filterButtons = FILTER_SPECS.map((spec) =>
      createEl("button", {
        type: "button",
        className: "filter-pill",
        "aria-pressed": String(activeFilter === spec.key),
        text: t(spec.labelKey),
        onClick: () => { activeFilter = spec.key; loadAndRender(); },
      }),
    );
    const domainButtons = DOMAIN_SPECS.map((spec) =>
      createEl("button", {
        type: "button",
        className: "filter-pill",
        "aria-pressed": String(activeDomain === spec.key),
        text: t(spec.labelKey),
        onClick: () => { activeDomain = spec.key; renderView(); },
      }),
    );
    const scopeBtns = ["period", "range", "all"].map((sc) =>
      createEl("button", {
        type: "button",
        className: "scope-pill",
        "aria-pressed": String(activeScope === sc),
        text: t(`period_filter.${sc}`),
        onClick: () => { if (activeScope !== sc) { activeScope = sc; loadAndRender(); } },
      }),
    );
    const scopeControls = [createEl("div", { className: "scope-segmented" }, scopeBtns)];
    if (activeScope === "range") {
      scopeControls.push(
        createEl("input", {
          type: "date", className: "input-sm", "aria-label": t("period_filter.from"),
          title: t("period_filter.from"), value: dateFrom,
          onChange: (ev) => { dateFrom = ev.target.value || ""; loadAndRender(); },
        }),
        createEl("input", {
          type: "date", className: "input-sm", "aria-label": t("period_filter.to"),
          title: t("period_filter.to"), value: dateTo,
          onChange: (ev) => { dateTo = ev.target.value || ""; loadAndRender(); },
        }),
      );
    }
    const toolbar = createEl("div", { className: "card filter-toolbar", "data-guide-id": "payments-filters" }, [
      createEl("div", { className: "filter-pills" }, [...filterButtons, ...domainButtons]),
      createEl("div", { className: "cluster" }, scopeControls),
    ]);
    const domain = DOMAIN_SPECS.find((spec) => spec.key === activeDomain)?.domain;
    const items = domain ? vm.items.filter((item) => item.payment_domain === domain) : vm.items;
    const tableOrEmpty = Array.isArray(items) && items.length > 0
      ? createTableWithViewToggle({
        tableKey: "payments_history",
        guideId: "payments-history-density-toggle",
        tableEl: buildPaymentsTable(items, lang, {
          onVerify: handleVerify,
          onReject: handleReject,
          onEdit: (item, linked) => openEditPaymentDialog({ dialogHost, item, linked, onCommitted: () => loadAndRender() }),
          onReverse: (item) => openReversePaymentDialog({ dialogHost, item, onCommitted: () => loadAndRender() }),
          onDelete: async (item, btn) => {
            if (!globalThis.confirm?.(t("payments.delete_confirm"))) return;
            await withButtonLock(btn, async () => {
              try {
                await deletePayment(item.public_uuid);
                showToast(t("payments.deleted_toast"), { variant: "success" });
                await loadAndRender();
              } catch (err) {
                showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
              }
            });
          },
        }),
      })
      : createEl("div", { className: "card empty-state" }, [
          createEl("p", { className: "text-muted", text: t("payments.empty_state") }),
        ]);
    return createEl("div", { className: "stack" }, [toolbar, tableOrEmpty]);
  }

  function renderCreditsBody(vm, lang) {
    const refresh = () => loadAndRender();
    const sources = (vm.credit_summaries || []).flatMap((sum) => sum.sources || []);
    const creditCard = !sources.length
      ? createEl("div", { className: "card empty-state" }, [createEl("p", { className: "text-muted", text: t("finance_v2.credits_empty") })])
      : createEl("div", { className: "card stack-sm" }, [
          createEl("h2", { className: "section-title", text: t("finance_v2.payer_credit_title") }),
          ...sources.map((src) => createEl("div", { className: "cluster-between" }, [
            createEl("div", { className: "stack-2xs" }, [
              createEl("span", { text: `${src.apartment_name} · ${src.payer_name} (${src.source_type})` }),
              createEl("span", { className: "text-xs text-muted", text: `${t("finance_v2.payer_credit_available")}: ${formatCurrency(src.available_amount, src.currency, lang)}` }),
            ]),
            createEl("div", { className: "cluster" }, [
              ...(src.can_apply ? [createEl("button", { type: "button", className: "btn btn-primary btn-sm", text: t("finance_v2.payer_credit_apply"), onClick: () => void openApplyCreditDialog({ dialogHost, source: src, vm, onCommitted: refresh }) })] : []),
              ...(src.can_refund ? [createEl("button", { type: "button", className: "btn btn-secondary btn-sm", text: t("finance_v2.payer_credit_refund"), onClick: () => void openRefundCreditDialog({ dialogHost, source: src, onCommitted: refresh }) })] : []),
              ...(src.can_inter_silo_settle ? [createEl("button", { type: "button", className: "btn btn-secondary btn-sm", text: t("finance_v2.manual_offset_title"), onClick: () => void openInterSiloOffsetDialog({ dialogHost, source: src, vm, onCommitted: refresh }) })] : []),
              ...(src.can_reverse ? [createEl("button", { type: "button", className: "btn btn-danger btn-sm", text: t("finance_v2.payer_credit_reverse"), onClick: () => openReverseCreditSourceDialog({ dialogHost, source: src, onCommitted: refresh }) })] : []),
            ]),
          ])),
        ]);
    const offsets = vm.inter_silo_settlements || [];
    const offsetCard = !offsets.length
      ? createEl("div", { className: "card empty-state" }, [createEl("p", { className: "text-muted", text: t("finance_v2.inter_silo_empty") })])
      : createEl("div", { className: "card stack-sm" }, [
          createEl("h2", { className: "section-title", text: t("finance_v2.inter_silo_title") }),
          ...offsets.map((st) => createEl("div", { className: "cluster-between" }, [
            createEl("div", { className: "stack-2xs" }, [
              createEl("span", { text: `${st.apartment_name} · ${st.from_silo} → ${st.to_silo} · ${formatCurrency(st.amount, st.currency, lang)}` }),
              createEl("span", { className: "badge badge-neutral", text: t(`finance_v2.offset_status_${st.cash_status}`) }),
            ]),
            createEl("div", { className: "cluster" }, [
              ...(st.can_settle_cash ? [createEl("button", { type: "button", className: "btn btn-primary btn-sm", text: t("finance_v2.offset_cash_settle_action"), onClick: () => openInterSiloCashDialog({ dialogHost, settlement: st, onCommitted: refresh }) })] : []),
              ...(st.can_reverse ? [createEl("button", { type: "button", className: "btn btn-danger btn-sm", text: t("finance_v2.payer_credit_reverse"), onClick: () => openReverseInterSiloDialog({ dialogHost, settlement: st, onCommitted: refresh }) })] : []),
            ]),
          ])),
        ]);
    return createEl("div", { className: "stack" }, [creditCard, offsetCard]);
  }

  function renderView() {
    if (unmounted || !lastVm) return;
    const vm = lastVm;
    const lang = getLanguage();
    const headerActions = [];
    if (Number(vm.pending_review_count) > 0) {
      headerActions.push(createEl("span", {
        className: "status-badge is-pending",
        text: t("payments.pending_badge", { count: vm.pending_review_count }),
      }));
    }
    if (vm.can_write) {
      headerActions.push(createEl("button", {
        type: "button", className: "btn btn-primary", "data-guide-id": "payments-add-btn",
        text: t("payments.add_btn"),
        onClick: () => openCreatePaymentDialog({ dialogHost, vm, onCommitted: () => loadAndRender() }),
      }));
    }
    const hasRentPayer = (vm.apartments || []).some((apt) =>
      apt.can_write && (apt.payers || []).some((payer) => payer.lease_uuid && payer.lease_payer_uuid),
    );
    if (hasRentPayer) {
      headerActions.push(createEl("button", {
        type: "button", className: "btn btn-secondary", text: t("payments.add_rent_btn"),
        onClick: () => openRentPayment(vm),
      }));
    }

    const header = createEl("div", { className: "page-header", "data-guide-id": "payments-header" }, [
      createEl("div", { className: "page-header-main" }, [
        createEl("h1", { className: "view-title", text: t("payments.title") }),
        createEl("p", { className: "text-muted", text: t("payments.subtitle") }),
      ]),
      createEl("div", { className: "page-header-actions" }, headerActions),
    ]);

    const openCount = (vm.open_receivables?.length || 0)
      + (vm.earmarked_advances || []).filter((a) => a.status === "issued" && Number(a.remaining_requested || 0) > 0).length;
    const tabBar = createEl("div", { className: "page-tabs", role: "tablist" }, [
      createEl("button", {
        type: "button", role: "tab", "aria-selected": String(activeTab === "uncollected"),
        "data-tab": "uncollected",
        className: "page-tab",
        text: `${t("finance_v2.tab_uncollected")} (${openCount})`,
        onClick: () => { activeTab = "uncollected"; renderView(); },
      }),
      createEl("button", {
        type: "button", role: "tab", "aria-selected": String(activeTab === "history"),
        "data-tab": "history",
        className: "page-tab",
        text: `${t("finance_v2.tab_history")} (${vm.items?.length || 0})`,
        onClick: () => { activeTab = "history"; renderView(); },
      }),
      createEl("button", {
        type: "button", role: "tab", "aria-selected": String(activeTab === "credits"),
        "data-tab": "credits",
        className: "page-tab",
        text: t("finance_v2.tab_credits"),
        onClick: () => { activeTab = "credits"; renderView(); },
      }),
    ]);

    const body = activeTab === "uncollected"
      ? renderUncollectedSection({
          vm,
          state: store.getState(),
          filters: uncollectedFilters,
          onFilterChange: (patch) => {
            uncollectedFilters = { ...uncollectedFilters, ...patch };
            renderView();
          },
          dialogHost,
          onCommitted: () => loadAndRender(),
        })
      : activeTab === "credits"
        ? renderCreditsBody(vm, lang)
        : renderHistoryBody(vm, lang);

    setChildren(mainArea, [header, tabBar, body]);
  }

  async function loadAndRender() {
    if (unmounted) return;
    const state = store.getState();
    if (!state.buildingUuid) return;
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
      if (unmounted) return;
      lastVm = vm;
      renderView();
    } catch (err) {
      if (unmounted) return;
      setChildren(mainArea, [
        createEl("div", { className: "alert alert-danger" }, [
          createEl("span", { text: err instanceof ApiError ? err.userMessage : t("errors.unknown_error") }),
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
    rentPayment.destroy();
  };
}
