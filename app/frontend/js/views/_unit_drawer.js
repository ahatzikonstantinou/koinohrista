/**
 * Koinohrista v2 — Unit Card Native Side Drawer (`<dialog class="dialog-drawer">`).
 * Coordinates fetching `UnitCardViewModel`, skeleton states, and rendering sections
 * from `./_unit_drawer_sections.js`.
 * Keeps guide attributes strictly outside `<dialog>` per Top-Layer guide contract.
 */

import { ApiError, fetchUnitCard } from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, renderSkeleton, setChildren, setupDialog } from "../core/ui_primitives.js";
import { formatCurrency, formatDecimalDisplay } from "../utils.js";
import { createOwnerCrudDialog } from "./_unit_crud_modals.js";
import { createPaymentProfilesDialog } from "./_payment_profiles.js";
import {
  buildAssessmentCard,
  buildMetricCell,
  buildOwnersSection,
  buildPayerBalancesSection,
  buildRentSection,
  buildSpecificBillCard,
} from "./_unit_drawer_sections.js";

const PAYMENT_LABELS = {
  rent: "quick_payment.target_rent",
  common_charge_assessment: "quick_payment.target_common_charges",
  specific_bill: "quick_payment.target_specific_bill",
};

/**
 * Create a Unit Card Side Drawer controller mounted inside `hostContainer`.
 *
 * @param {{
 *   hostContainer: HTMLElement,
 *   store: any,
 *   getPaymentTargetTypes: (card: Record<string, any>) => Set<string>,
 *   onRecordPayment: (prefill: Record<string, any>, triggerBtn: HTMLElement) => void,
 *   onEditApartment?: (card: Record<string, any>, perms: { canEditBuildingFields: boolean, canEditOwnershipFields: boolean }, triggerBtn?: HTMLElement) => void,
 *   onUnitsChanged?: () => void,
 * }} opts
 */
export function createUnitDrawerController({
  hostContainer, store, getPaymentTargetTypes, onRecordPayment, onEditApartment, onUnitsChanged,
}) {
  const titleEl = createEl("h2", { id: "unit-drawer-title", text: t("nav.units") });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const bodyEl = createEl("div", { className: "dialog-body stack" });
  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "unit-card-drawer", className: "dialog-drawer", "aria-labelledby": "unit-drawer-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      bodyEl,
    ])
  );

  hostContainer.appendChild(dialogEl);

  let currentApartmentUuid = null;
  let lastCard = null;
  let activeTab = "debts";
  let activeController = null;
  let destroyed = false;

  const ownerCrudCtrl = createOwnerCrudDialog({
    hostContainer,
    onSaved: () => {
      if (currentApartmentUuid) {
        loadCard(currentApartmentUuid);
      }
      onUnitsChanged?.();
    },
  });
  const paymentProfiles = createPaymentProfilesDialog({ hostContainer });

  const teardownDialog = setupDialog(dialogEl, {
    closeOnBackdrop: true,
    onClose: () => {
      if (!dialogEl.open) {
        activeController?.abort();
        paymentProfiles.close();
      }
    },
  });

  function replaceCardBody(nodes) {
    const focused = dialogEl.ownerDocument.activeElement;
    const restoreFocus = bodyEl.contains(focused);
    const focusKey = focused?.dataset?.drawerFocus;
    setChildren(bodyEl, nodes);
    if (restoreFocus) {
      const replacement = focusKey
        ? bodyEl.querySelector(`[data-drawer-focus="${CSS.escape(focusKey)}"]`)
        : null;
      (replacement || bodyEl.querySelector('[role="tab"][aria-selected="true"]') || closeBtn).focus();
    }
  }

  function renderCardContent(card) {
    lastCard = card;
    const lang = getLanguage();
    const cur = card.base_currency || "EUR";
    titleEl.textContent = `${card.apartment_name} · ${card.building_name}`;

    const metaBadges = [
      createEl("span", {
        className: card.is_occupied ? "badge badge-success" : "badge badge-neutral",
        text: card.is_occupied ? t("status.occupied") : t("status.vacant"),
      }),
    ];
    if (card.is_first_month) {
      metaBadges.push(createEl("span", { className: "badge badge-info", text: t("status.first_month") }));
    }
    if (card.is_read_only) {
      metaBadges.push(createEl("span", { className: "badge badge-neutral", text: t("status.read_only") }));
    }

    const techParts = [];
    if (card.floor) {
      techParts.push(t("units.floor_label", { floor: card.floor }));
    }
    if (card.sqm !== null && card.sqm !== undefined) {
      techParts.push(t("units.sqm_unit", { sqm: formatDecimalDisplay(card.sqm, lang, { decimals: 1 }) }));
    }
    const nodes = [
      createEl("div", { className: "cluster" }, metaBadges),
      createEl("p", { className: "text-sm text-secondary", text: techParts.join(" · ") }),
    ];

    const role = card.effective_role || card.active_role;
    const silos = card.visible_silos || [];
    const canEditBuildingFields =
      !card.is_magic_link &&
      !card.is_read_only &&
      silos.includes("BUILDING_SILO") &&
      !["field_staff", "accountant", "agent", "tenant", "co_tenant", "magic_link"].includes(role);
    const canEditOwnershipFields =
      !card.is_magic_link &&
      !card.is_read_only &&
      (role === "org_admin" ||
        (silos.includes("OWNERSHIP_SILO") && ["unit_owner", "co_owner"].includes(role)));

    if (!card.show_financials) {
      if ((canEditBuildingFields || canEditOwnershipFields) && onEditApartment) {
        nodes.push(
          createEl("div", { className: "cluster" }, [
            createEl("button", {
              type: "button",
              className: "btn btn-secondary",
              text: t("unit_crud.edit_apartment"),
              onClick: (ev) => onEditApartment(card, { canEditBuildingFields, canEditOwnershipFields }, ev.currentTarget),
            }),
          ]),
        );
      }
      nodes.push(createEl("div", { className: "alert alert-info", text: t("units.non_financial_notice") }));
      replaceCardBody(nodes);
      return;
    }

    if (card.actor_is_bare_owner || card.bare_ownership_excluded) {
      nodes.push(createEl("div", { className: "alert alert-warning", text: t("unit_card.bare_ownership_notice") }));
    }

    const summaryMetrics = [
      buildMetricCell(t("units.col_total_balance"), formatCurrency(card.total_balance_due ?? 0, cur, lang)),
      buildMetricCell(t("units.col_common_charges"), formatCurrency(card.common_charges_balance_due ?? 0, cur, lang)),
      buildMetricCell(t("units.col_specific_bills"), formatCurrency(card.specific_bills_balance_due ?? 0, cur, lang)),
    ];
    if (card.rent_balance_due !== null && card.rent_balance_due !== undefined) {
      summaryMetrics.push(buildMetricCell(t("units.col_rent"), formatCurrency(card.rent_balance_due, cur, lang)));
    }
    nodes.push(createEl("div", { className: "summary-metrics" }, summaryMetrics));

    const ownersList = card.owners || [];
    const isCoOwner = ownersList.length > 0;
    const ownerActions = canEditOwnershipFields
      ? {
          canEdit: true,
          onAddOwner: (triggerBtn) =>
            ownerCrudCtrl.openCreate(
              { buildingUuid: card.building_uuid, apartmentUuid: card.apartment_uuid, isCoOwner },
              triggerBtn,
            ),
          onEditOwner: (own, triggerBtn) =>
            ownerCrudCtrl.openEdit(
              { buildingUuid: card.building_uuid, apartmentUuid: card.apartment_uuid, owner: own, isCoOwner: ownersList.length > 1 },
              triggerBtn,
            ),
        }
      : null;
    const ownersSection = buildOwnersSection(card, lang, {
      ...ownerActions,
      onPaymentProfiles: (owner, trigger) => paymentProfiles.open(owner.unit_owner_uuid, trigger),
    });

    const tabs = [
      { id: "debts", label: t("unit_card.tab_debts") },
      ...(ownersSection
        ? [{ id: "owners", label: `${isCoOwner ? t("unit_card.tab_co_owners") : t("unit_card.tab_owners")} (${ownersList.length})` }]
        : []),
      { id: "details", label: t("unit_card.tab_details") },
    ];
    if (!tabs.some((tb) => tb.id === activeTab)) {
      activeTab = "debts";
    }

    nodes.push(
      createEl(
        "div",
        { className: "density-toggle", role: "tablist" },
        tabs.map((tb) =>
          createEl("button", {
            type: "button",
            role: "tab",
            "aria-selected": String(activeTab === tb.id),
            "aria-pressed": String(activeTab === tb.id),
            "data-drawer-focus": tb.id,
            text: tb.label,
            onClick: () => {
              activeTab = tb.id;
              renderCardContent(card);
            },
          }),
        ),
      ),
    );

    if (activeTab === "owners" && ownersSection) {
      nodes.push(ownersSection);
    } else if (activeTab === "details") {
      const unitFacts = [
        { label: t("unit_crud.floor_label"), value: card.floor || "—" },
        { label: t("unit_crud.sqm_label"), value: card.sqm !== null && card.sqm !== undefined ? `${card.sqm} m²` : "—" },
        { label: t("unit_crud.occupants_label"), value: String(card.occupant_count ?? 0) },
      ];

      const propIds = card.property_identifiers || {};
      Object.entries(propIds).forEach(([k, v]) => {
        if (v !== null && v !== undefined && String(v).trim() !== "") {
          unitFacts.push({ label: k, value: String(v) });
        }
      });

      const detailsChildren = [
        createEl("div", { className: "card-header" }, [
          createEl("h3", { text: card.apartment_name }),
          (canEditBuildingFields || canEditOwnershipFields) && onEditApartment
            ? createEl("button", {
                type: "button",
                className: "btn btn-secondary",
                text: t("unit_crud.edit_apartment"),
                onClick: (ev) => onEditApartment(card, { canEditBuildingFields, canEditOwnershipFields }, ev.currentTarget),
              })
            : null,
        ].filter(Boolean)),
        createEl(
          "div",
          { className: "summary-metrics" },
          unitFacts.map((f) => buildMetricCell(f.label, f.value)),
        ),
      ];
      nodes.push(createEl("section", { className: "unit-card-section stack" }, detailsChildren));

      const rs = card.rent_summary;
      const leaseInfoChildren = [
        createEl("div", { className: "card-header" }, [
          createEl("h3", { text: t("nav.leases") }),
          createEl("a", {
            href: `#leases?apartment=${encodeURIComponent(card.apartment_uuid)}`,
            className: "btn btn-secondary",
            text: t("nav.leases"),
          }),
        ]),
      ];
      if (rs) {
        const isExpiredLease = Boolean(rs.end_date && rs.end_date < card.reference_date);
        const leaseWrap = createEl("div", {
          className: "stack-sm",
          style: isExpiredLease ? "color: var(--text-muted);" : "color: var(--text-primary);",
        });
        const periodRangeText = rs.start_date
          ? `${rs.start_date}${rs.end_date ? ` – ${rs.end_date}` : ""}`
          : "—";
        const leaseMetrics = [
          buildMetricCell(t("unit_card.tenant_label"), rs.tenant_name || "—"),
          buildMetricCell(t("unit_card.monthly_rent"), formatCurrency(rs.monthly_rent, cur, lang)),
          buildMetricCell(t("leases.period_label"), periodRangeText),
        ];
        leaseWrap.appendChild(createEl("div", { className: "summary-metrics" }, leaseMetrics));
        leaseInfoChildren.push(leaseWrap);

        if (rs.payers && rs.payers.length > 0) {
          leaseInfoChildren.push(
            createEl("p", {
              className: "text-sm text-secondary",
              text: `${t("unit_card.payers_title")}: ${rs.payers.map((p) => `${p.payer_name} (${p.share_pct}%)`).join(", ")}`,
            }),
          );
        }
      } else {
        leaseInfoChildren.push(
          createEl("p", { className: "text-secondary", text: t("unit_card.no_active_lease") }),
        );
      }
      nodes.push(createEl("section", { className: "unit-card-section stack" }, leaseInfoChildren));
    } else {
      const paymentTypes = !card.is_read_only && card.capabilities?.can_record_payment
        ? getPaymentTargetTypes(card)
        : new Set();
      const paymentAction = (targetType) => paymentTypes.has(targetType) ? createEl("button", {
        type: "button",
        className: "btn btn-primary",
        "aria-controls": "quick-payment-dialog",
        "aria-label": `${t("actions.record_payment")} · ${t(PAYMENT_LABELS[targetType])}`,
        "data-drawer-focus": targetType,
        text: t("actions.record_payment"),
        onClick: (event) => onRecordPayment({
          apartment_uuid: card.apartment_uuid,
          year: card.year,
          month: card.month,
          target_type: targetType,
          unit_card: card,
        }, event.currentTarget),
      }) : null;
      const payerBalancesSection = buildPayerBalancesSection(card, lang);
      if (payerBalancesSection) nodes.push(payerBalancesSection);
      const rentSection = buildRentSection(card, lang, createEl("div", { className: "cluster" }, [
        paymentAction("rent"),
        createEl("a", {
          href: `#leases?apartment=${encodeURIComponent(card.apartment_uuid)}&tab=rent`,
          className: "btn btn-secondary",
          "data-drawer-focus": "rent-lease-link",
          text: t("nav.leases"),
        }),
      ]));
      if (rentSection) {
        nodes.push(rentSection);
      }
      const unpaidCards = (card.unpaid_period_assessments || []).map((a) => buildAssessmentCard(a, card, lang));
      const periodChildren = [
        createEl("div", { className: "cluster" }, [
          createEl("h3", { text: t("unit_card.section_period_assessments") }),
          paymentAction("common_charge_assessment"),
        ]),
        createEl("p", { className: "text-sm text-secondary", text: t("unit_card.section_period_assessments_desc") }),
        ...(unpaidCards.length > 0 ? unpaidCards : [createEl("p", { className: "text-secondary", text: t("unit_card.no_unpaid_assessments") })]),
      ];
      if (card.settled_period_assessments && card.settled_period_assessments.length > 0) {
        periodChildren.push(
          createEl("details", { className: "disclosure" }, [
            createEl("summary", {}, [
              createEl("span", { text: t("unit_card.settled_assessments_title", { count: card.settled_period_assessments.length }) }),
            ]),
            createEl("div", { className: "stack" }, card.settled_period_assessments.map((a) => buildAssessmentCard(a, card, lang))),
          ]),
        );
      }
      nodes.push(createEl("section", { className: "unit-card-section stack" }, periodChildren));

      const billCards = (card.specific_bills || []).map((b) => buildSpecificBillCard(b, card, lang));
      nodes.push(
        createEl("section", { className: "unit-card-section stack" }, [
          createEl("div", { className: "cluster" }, [
            createEl("h3", { text: t("unit_card.section_specific_bills") }),
            paymentAction("specific_bill"),
          ]),
          createEl("p", { className: "text-sm text-secondary", text: t("unit_card.section_specific_bills_desc") }),
          ...(billCards.length > 0 ? billCards : [createEl("p", { className: "text-secondary", text: t("unit_card.no_specific_bills") })]),
        ]),
      );
    }

    replaceCardBody(nodes);
  }

  async function loadCard(apartmentUuid, { keepContent = false } = {}) {
    if (destroyed || !apartmentUuid) {
      return;
    }
    currentApartmentUuid = apartmentUuid;
    const { year, month } = store.getPeriod();
    activeController?.abort();
    const controller = new AbortController();
    activeController = controller;
    if (!keepContent) {
      lastCard = null;
      renderSkeleton(bodyEl, 3, "card");
    }

    try {
      const card = await fetchUnitCard(apartmentUuid, { year, month }, { signal: controller.signal });
      if (destroyed || !dialogEl.open || controller.signal.aborted) {
        return;
      }
      renderCardContent(card);
    } catch (err) {
      if (destroyed || !dialogEl.open || controller.signal.aborted || (err instanceof ApiError && (err.isAborted || err.isAuthError))) {
        return;
      }
      lastCard = null;
      replaceCardBody([
        createEl("div", {
          className: "alert alert-danger",
          role: "alert",
          text: err instanceof ApiError ? err.userMessage : t("unit_card.loading_error"),
        }),
        createEl("button", { type: "button", className: "btn btn-primary", text: t("actions.retry"), onClick: () => loadCard(apartmentUuid) }),
      ]);
    }
  }

  return {
    open(apartmentUuid, returnFocusTo = null) {
      if (destroyed || !apartmentUuid) {
        return;
      }
      if (currentApartmentUuid !== apartmentUuid) activeTab = "debts";
      openDialog(dialogEl, { closeOnBackdrop: true, returnFocusTo });
      loadCard(apartmentUuid);
    },
    refreshIfOpen(paidApartmentUuid) {
      if (!destroyed && dialogEl.open && currentApartmentUuid &&
          (!paidApartmentUuid || paidApartmentUuid === currentApartmentUuid)) {
        loadCard(currentApartmentUuid, { keepContent: Boolean(paidApartmentUuid) });
      }
    },
    rerenderLocale() {
      closeBtn.setAttribute("aria-label", t("actions.close"));
      if (!destroyed && dialogEl.open && lastCard) {
        renderCardContent(lastCard);
      }
    },
    close() {
      closeDialog(dialogEl, "close");
    },
    destroy() {
      destroyed = true;
      activeController?.abort();
      ownerCrudCtrl.destroy();
      paymentProfiles.destroy();
      closeDialog(dialogEl, "destroy");
      teardownDialog();
      dialogEl.remove();
    },
  };
}
