/**
 * Koinohrista v2 — Unit Card Native Modal Dialog (`<dialog class="dialog-wide">`).
 * Coordinates fetching `UnitCardViewModel`, skeleton states, and rendering sections
 * from `./_unit_drawer_sections.js`.
 * Keeps guide attributes strictly outside `<dialog>` per Top-Layer guide contract.
 */

import { ApiError, fetchUnitCard } from "../core/api.js";
import { formatLocalizedDate, getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, renderSkeleton, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { formatCurrency } from "../utils.js";
import { createOwnerCrudDialog } from "./_unit_crud_modals.js";
import { buildUnitContacts, occupancyLabel, openIssueJoinCodeModal, openOccupancyModal } from "./_unit_occupancy_modal.js";
import { openTenantExpenseOffset } from "./_unit_expense_offset.js";
import { createPaymentProfilesDialog } from "./_payment_profiles.js";
import { formatRentCoverage } from "./_lease_rent_tab.js";
import { buildOilSettlementHistory } from "./_building_oil_tables.js";
import {
  buildAssessmentCard,
  buildMetricCell,
  buildOwnersSection,
  buildPayerBalancesSection,
  buildRentSection,
  buildSpecificBillCard,
  buildUnpaidRentSection,
} from "./_unit_drawer_sections.js";

/**
 * Create a Unit Card Side Drawer controller mounted inside `hostContainer`.
 *
 * @param {{
 *   hostContainer: HTMLElement,
 *   store: any,
 *   onRecordPayment: (prefill: Record<string, any>, triggerBtn: HTMLElement) => void,
 *   onCollectRent: (options: Record<string, any>) => void,
 *   onEditApartment?: (card: Record<string, any>, perms: { canEditBuildingFields: boolean, canViewOwnershipFields: boolean, canEditOwnershipFields: boolean }, triggerBtn?: HTMLElement) => void,
 *   onUnitsChanged?: () => void,
 * }} opts
 */
export function createUnitDrawerController({
  hostContainer, store, onRecordPayment, onCollectRent, onEditApartment, onUnitsChanged,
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
    createEl("dialog", { id: "unit-card-drawer", className: "dialog-wide", "aria-labelledby": "unit-drawer-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      bodyEl,
    ])
  );

  hostContainer.appendChild(dialogEl);
  const roleDialogHost = createEl("div");
  hostContainer.appendChild(roleDialogHost);

  let currentApartmentUuid = null;
  let lastCard = null;
  let activeTab = null;
  let debtTab = "common";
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
        ownerCrudCtrl.close();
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
    titleEl.textContent = `${card.apartment_name} · ${card.building_name}`;

    const nodes = [];
    if (card.is_read_only) {
      nodes.push(createEl("div", { className: "cluster" }, [
        createEl("span", { className: "badge badge-neutral", text: t("status.read_only") }),
      ]));
    }

    const role = card.effective_role || card.active_role;
    const canManageOccupancy = card.show_manager_tabs && card.can_manage_occupancy;
    const silos = card.visible_silos || [];
    const canEditBuildingFields =
      !card.is_magic_link &&
      !card.is_read_only &&
      silos.includes("BUILDING_SILO") &&
      !["field_staff", "accountant", "agent", "tenant", "co_tenant", "magic_link"].includes(role);
    const canEditOwnershipFields = card.can_edit_ownership_fields;
    const canViewOwnershipFields = card.can_view_ownership_fields;

    if (card.actor_is_bare_owner || card.bare_ownership_excluded) {
      nodes.push(createEl("div", { className: "alert alert-warning", text: t("unit_card.bare_ownership_notice") }));
    }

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

    const manager = card.show_manager_tabs;
    const owner = card.show_owner_tabs;
    const canEdit = canEditBuildingFields || canEditOwnershipFields;
    const tabs = [{ id: "occupancy", label: t("unit_roles.occupancy") }];
    if (card.show_financials) tabs.push({ id: "debts", label: t("unit_card.section_period_assessments") });
    if (card.can_view_rent) {
      tabs.push({ id: "rent", label: t("unit_card.unpaid_rent_title") });
    }
    if (card.can_view_oil_settlements) {
      tabs.push({ id: "oil-settlements", label: t("oil_settlement.list_title") });
    }
    if (!tabs.some((tab) => tab.id === activeTab)) activeTab = tabs[0].id;

    function tabGroup(group, choices, selected, label, onSelect) {
      return createEl("div", {
        className: group === "debts" ? "oil-subtabs" : "page-tabs",
        role: "tablist", "aria-label": label,
      }, choices.map((tab, index) => {
        const isSelected = selected === tab.id;
        return createEl("button", {
          id: `unit-${group}-tab-${tab.id}`,
          type: "button", role: "tab", "aria-selected": String(isSelected),
          "aria-controls": `unit-${group}-panel`, tabindex: isSelected ? "0" : "-1",
          className: group === "debts" ? "oil-subtab-btn" : "page-tab",
          "data-drawer-focus": `${group}-${tab.id}`,
          text: tab.label,
          onClick: () => onSelect(tab.id),
          onKeydown: (event) => {
            const last = choices.length - 1;
            const next = {
              ArrowLeft: (index + last) % choices.length,
              ArrowRight: (index + 1) % choices.length,
              Home: 0,
              End: last,
            }[event.key];
            if (next === undefined) return;
            event.preventDefault();
            onSelect(choices[next].id);
          },
        });
      }));
    }

    nodes.push(tabGroup("card", tabs, activeTab, t("nav.units"), (id) => {
      activeTab = id;
      renderCardContent(card);
      bodyEl.querySelector(`#unit-card-tab-${id}`)?.focus();
    }));
    const sections = [];
    const refresh = () => {
      if (dialogEl.open && currentApartmentUuid === card.apartment_uuid) {
        loadCard(card.apartment_uuid, { keepContent: true });
      }
      onUnitsChanged?.();
    };
    const visibleBills = card.specific_bills || [];
    const paymentAction = (targetType, label, targetUuid = null) => createEl("button", {
      type: "button",
      className: "btn btn-primary",
      "data-drawer-focus": targetUuid || targetType,
      text: t(label),
      onClick: (event) => onRecordPayment({
        apartment_uuid: card.apartment_uuid,
        year: card.year,
        month: card.month,
        target_type: targetType,
        target_uuid: targetUuid,
      }, event.currentTarget),
    });
    const collectRent = (entry, trigger, chargeUuid = null, payerUuid = null) => onCollectRent({
      lease: {
        public_uuid: entry.lease_uuid, apartment_uuid: card.apartment_uuid, apartment_name: card.apartment_name,
        tenant_name: card.rent_summary?.lease_uuid === entry.lease_uuid ? card.rent_summary.tenant_name : null,
      },
      buildingUuid: card.building_uuid, currency: entry.currency, year: card.year, month: card.month,
      windowEnd: new Date(Date.UTC(card.year, card.month, 1)).toISOString().slice(0, 10),
      chargeUuid, payerUuid, returnFocusTo: trigger, fallbackFocus: bodyEl,
    });

    if (activeTab === "occupancy") {
      const unitFacts = [
        { label: t("unit_crud.floor_label"), value: card.floor || "—" },
        { label: t("unit_crud.sqm_label"), value: card.sqm !== null && card.sqm !== undefined ? `${card.sqm} m²` : "—" },
        ...(canViewOwnershipFields && card.occupant_count != null
          ? [{ label: t("unit_crud.occupants_label"), value: String(card.occupant_count) }]
          : []),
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
          (canEdit || canViewOwnershipFields) && onEditApartment
            ? createEl("button", {
                type: "button",
                className: "btn btn-secondary",
                text: t(canEdit ? "unit_crud.edit_apartment" : "unit_crud.view_apartment"),
                onClick: (ev) => onEditApartment(
                  card, { canEditBuildingFields, canViewOwnershipFields, canEditOwnershipFields }, ev.currentTarget,
                ),
              })
            : null,
        ].filter(Boolean)),
        createEl(
          "div",
          { className: "summary-metrics" },
          unitFacts.map((f) => buildMetricCell(f.label, f.value)),
        ),
      ];
      sections.push(createEl("section", { className: "unit-card-section stack" }, detailsChildren));

      const action = (label, open) => createEl("button", {
        type: "button", className: "btn btn-secondary", text: t(label),
        "data-drawer-focus": label,
        onClick: (event) => open({ host: roleDialogHost, card, trigger: event.currentTarget, onSaved: refresh }),
      });
      sections.unshift(createEl("section", { className: "unit-card-section stack" }, [
        createEl("div", { className: "cluster-between" }, [
          createEl("h3", { text: t("unit_roles.occupancy") }),
          canManageOccupancy && createEl("div", { className: "cluster" }, [
            action("unit_roles.edit_occupancy", openOccupancyModal),
            action("unit_roles.issue_code", openIssueJoinCodeModal),
          ]),
        ]),
        createEl("p", { text: [
          occupancyLabel(card.occupancy_kind),
          card.occupancy_valid_from && formatLocalizedDate(card.occupancy_valid_from, lang),
          card.is_first_month && t("status.first_month"),
        ].filter(Boolean).join(" · ") }),
        ...(manager ? [
          createEl("h4", { text: t("unit_roles.owner_contact") }),
          ...(card.owner_contacts?.length
            ? buildUnitContacts(card.owner_contacts)
            : [createEl("p", { text: t("unit_roles.no_contact") })]),
          createEl("h4", { text: t("unit_roles.occupant_contact") }),
          ...(card.occupant_contact
            ? buildUnitContacts([card.occupant_contact])
            : [createEl("p", { text: t("unit_roles.no_contact") })]),
        ] : []),
      ]));
      if (ownersSection) sections.push(ownersSection);
      const rentSection = card.can_view_rent && buildRentSection(card, lang,
        createEl("a", {
          href: `#leases?apartment=${encodeURIComponent(card.apartment_uuid)}&tab=rent`,
          className: "btn btn-secondary",
          "data-drawer-focus": "rent-lease-link",
        }, [t("unit_roles.open_rent"), createEl("span", { "aria-hidden": "true", text: "\u2192" })]),
        card.can_collect_rent && card.rent_summary?.can_record_payment ? createEl("button", {
          type: "button", className: "btn btn-primary", "data-drawer-focus": "collect-period-rent",
          text: t("actions.record_rent_collection"),
          onClick: (event) => collectRent(card.rent_summary, event.currentTarget),
        }) : null,
      );
      if (owner && card.can_view_rent) {
        const lease = card.active_lease;
        sections.push(createEl("section", { className: "unit-card-section stack-sm" }, [
          createEl("div", { className: "cluster" }, [
            createEl("h3", { text: t("unit_roles.active_lease") }),
            createEl("a", {
              href: `#leases?apartment=${encodeURIComponent(card.apartment_uuid)}`,
              className: "btn btn-secondary",
            }, [t("unit_roles.open_lease"), createEl("span", { "aria-hidden": "true", text: "\u2192" })]),
          ]),
          lease ? createEl("div", { className: "summary-metrics" }, [
            buildMetricCell(t("unit_card.tenant_label"), lease.tenant_name),
            buildMetricCell(t("leases.period_label"), [
              formatLocalizedDate(lease.start_date, lang),
              lease.end_date && formatLocalizedDate(lease.end_date, lang),
            ].filter(Boolean).join(" – ")),
            rentSection && lease.lease_uuid === card.rent_summary?.lease_uuid ? null
              : buildMetricCell(t("unit_card.monthly_rent_label"), formatCurrency(lease.monthly_rent, lease.currency, lang)),
          ]) : createEl("p", { text: t("unit_card.no_active_lease") }),
        ]));
      }
      if (rentSection) sections.push(rentSection);
    } else if (activeTab === "oil-settlements") {
      sections.push(buildOilSettlementHistory({
        buildingUuid: card.building_uuid, apartmentUuid: card.apartment_uuid, lang,
        apartments: [{ public_uuid: card.apartment_uuid, name: card.apartment_name }],
      }));
    } else if (activeTab === "rent") {
      sections.push(buildUnpaidRentSection(card.rent_cycles || [], lang, formatRentCoverage,
        card.can_collect_rent ? (cycle, trigger) =>
          collectRent(cycle, trigger, cycle.charge_uuid, cycle.lease_payer_uuid) : null,
      ));
    } else {
      const payerBalances = buildPayerBalancesSection(card, lang);
      const common = t("finance_v2.filter_common_charges");
      const standalone = t("unit_card.unit_standalone");
      const currency = card.base_currency;
      if (payerBalances) sections.push(payerBalances);
      sections.push(tabGroup("debts", [
        { id: "common", label: `${common} · ${formatCurrency(card.common_charges_balance_due ?? 0, currency, lang)}` },
        { id: "standalone", label: `${standalone} · ${formatCurrency(card.specific_bills_balance_due ?? 0, currency, lang)}` },
      ], debtTab, t("unit_card.section_period_assessments"), (id) => {
        debtTab = id;
        renderCardContent(card);
        bodyEl.querySelector(`#unit-debts-tab-${id}`)?.focus();
      }));
      const unpaidCards = (card.unpaid_period_assessments || []).map((assessment) =>
        buildAssessmentCard(assessment, card, lang,
          card.can_collect_common_charges && assessment.can_record_payment
            ? paymentAction("common_charge_assessment", "actions.record_common_collection", assessment.assessment_uuid)
            : null,
        ),
      );
      const periodChildren = [
        createEl("p", { className: "text-sm text-secondary", text: t("unit_card.section_period_assessments_desc") }),
        ...(unpaidCards.length ? unpaidCards : [createEl("p", { className: "text-secondary", text: t("unit_card.no_unpaid_assessments") })]),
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
      const chargeBills = visibleBills.filter((bill) => bill.entry_direction !== "refund");
      const billCards = visibleBills.filter((bill) => Number(bill.balance_due) > 0).map((bill) => buildSpecificBillCard(bill, card, lang));
      const settledBills = chargeBills.filter((bill) => Number(bill.balance_due) === 0 && Number(bill.amount_due) > 0);
      const offsetButton = owner && !card.actor_is_bare_owner && !card.rent_summary?.is_owner_occupied
        && card.quick_rent_targets?.some((target) => target.lease_uuid === card.rent_summary?.lease_uuid)
        && card.can_offset_tenant_expense
        && createEl("button", {
          type: "button", className: "btn btn-primary", text: t("unit_roles.offset"),
          "data-drawer-focus": "tenant-expense-offset",
          onClick: (event) => openTenantExpenseOffset({
            host: roleDialogHost, card, trigger: event.currentTarget, onSaved: refresh,
          }),
        });
      const billChildren = [
        ...(visibleBills.some((bill) => bill.can_record_payment && Number(bill.balance_due) > 0) ? [
          createEl("div", { className: "cluster" }, [paymentAction("specific_bill", "actions.record_collection")]),
        ] : []),
        ...(offsetButton ? [createEl("div", { className: "cluster" }, [offsetButton])] : []),
        ...(billCards.length ? billCards : [createEl("p", { className: "text-secondary", text: t("unit_card.no_specific_bills") })]),
        settledBills.length ? createEl("details", { className: "disclosure" }, [
          createEl("summary", { text: t("unit_card.settled_bills_title", { count: settledBills.length }) }),
          createEl("div", { className: "stack" }, settledBills.map((bill) => buildSpecificBillCard(bill, card, lang))),
        ]) : null,
      ];
      sections.push(createEl("section", {
        className: "unit-card-section stack", role: "tabpanel", id: "unit-debts-panel",
        "aria-labelledby": `unit-debts-tab-${debtTab}`,
      }, debtTab === "common" ? periodChildren : billChildren));
    }

    nodes.push(createEl("div", {
      className: "stack", role: "tabpanel", id: "unit-card-panel",
      "aria-labelledby": `unit-card-tab-${activeTab}`,
    }, sections));
    replaceCardBody(nodes);
  }

  async function loadCard(apartmentUuid, { keepContent = false, linkOwner = false } = {}) {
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
      if (linkOwner) {
        if (card.can_edit_ownership_fields) {
          void ownerCrudCtrl.openLink({
            buildingUuid: card.building_uuid,
            apartmentUuid: card.apartment_uuid,
            referenceDate: card.reference_date,
          }, bodyEl.querySelector("#unit-card-tab-occupancy"));
        } else {
          showToast(t("owners_crud.link_forbidden"), { variant: "warning" });
        }
      }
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
        createEl("button", {
          type: "button", className: "btn btn-primary", text: t("actions.retry"),
          onClick: () => loadCard(apartmentUuid, { linkOwner }),
        }),
      ]);
    }
  }

  return {
    open(apartmentUuid, returnFocusTo = null, { tab = null, linkOwner = false } = {}) {
      if (destroyed || !apartmentUuid) {
        return;
      }
      if (currentApartmentUuid !== apartmentUuid) {
        activeTab = null;
        debtTab = "common";
      }
      if (tab) activeTab = tab;
      openDialog(dialogEl, { closeOnBackdrop: true, returnFocusTo });
      loadCard(apartmentUuid, { linkOwner });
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
      for (const dialog of roleDialogHost.querySelectorAll("dialog[open]")) closeDialog(dialog, "destroy");
      roleDialogHost.remove();
      closeDialog(dialogEl, "destroy");
      teardownDialog();
      dialogEl.remove();
    },
  };
}
