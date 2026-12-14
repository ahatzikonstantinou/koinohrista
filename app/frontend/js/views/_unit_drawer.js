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
import {
  buildAssessmentCard,
  buildMetricCell,
  buildOwnersSection,
  buildRentSection,
  buildSpecificBillCard,
} from "./_unit_drawer_sections.js";

/**
 * Create a Unit Card Side Drawer controller mounted inside `hostContainer`.
 *
 * @param {{ hostContainer: HTMLElement, store: any, onRecordPayment: (prefill: Record<string, any>) => void }} opts
 */
export function createUnitDrawerController({ hostContainer, store, onRecordPayment }) {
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
  let activeController = null;
  let destroyed = false;

  const teardownDialog = setupDialog(dialogEl, {
    closeOnBackdrop: true,
    onClose: () => {
      activeController?.abort();
    },
  });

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
    techParts.push(`${t("unit_card.general_mills")}: ${formatDecimalDisplay(card.general_mills, lang, { decimals: 0 })}‰`);
    techParts.push(`${t("unit_card.heating_mills")}: ${formatDecimalDisplay(card.heating_mills, lang, { decimals: 0 })}‰`);

    const nodes = [
      createEl("div", { className: "cluster" }, metaBadges),
      createEl("p", { className: "text-sm text-secondary", text: techParts.join(" · ") }),
    ];

    if (!card.show_financials) {
      nodes.push(createEl("div", { className: "alert alert-info", text: t("units.non_financial_notice") }));
      setChildren(bodyEl, nodes);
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

    if (card.quick_action?.action_type === "record_payment" && !card.is_read_only) {
      nodes.push(
        createEl("div", { className: "cluster" }, [
          createEl("button", {
            type: "button",
            className: "btn btn-primary btn-block",
            text: t(card.quick_action.label_key || "actions.record_payment"),
            onClick: () =>
              onRecordPayment({
                apartment_uuid: card.apartment_uuid,
                amount: card.quick_action.smart_prefill_amount,
                currency: card.quick_action.smart_prefill_currency || cur,
                payment_date: card.quick_action.smart_prefill_date,
                payment_method: card.quick_action.smart_prefill_method,
                target_type: card.quick_action.smart_prefill_target_type || "mixed",
                target_uuid: card.quick_action.smart_prefill_target_uuid,
                year: card.year,
                month: card.month,
                unit_card: card,
              }),
          }),
        ]),
      );
    }

    const ownersSection = buildOwnersSection(card, lang);
    if (ownersSection) {
      nodes.push(ownersSection);
    }
    const rentSection = buildRentSection(card, lang, onRecordPayment);
    if (rentSection) {
      nodes.push(rentSection);
    }

    const unpaidCards = (card.unpaid_period_assessments || []).map((a) => buildAssessmentCard(a, card, lang, onRecordPayment));
    const periodChildren = [
      createEl("h3", { text: t("unit_card.section_period_assessments") }),
      createEl("p", { className: "text-sm text-secondary", text: t("unit_card.section_period_assessments_desc") }),
      ...(unpaidCards.length > 0 ? unpaidCards : [createEl("p", { className: "text-secondary", text: t("unit_card.no_unpaid_assessments") })]),
    ];
    if (card.settled_period_assessments && card.settled_period_assessments.length > 0) {
      periodChildren.push(
        createEl("details", { className: "disclosure" }, [
          createEl("summary", {}, [
            createEl("span", { text: t("unit_card.settled_assessments_title", { count: card.settled_period_assessments.length }) }),
          ]),
          createEl("div", { className: "stack" }, card.settled_period_assessments.map((a) => buildAssessmentCard(a, card, lang, onRecordPayment))),
        ]),
      );
    }
    nodes.push(createEl("section", { className: "unit-card-section stack" }, periodChildren));

    const billCards = (card.specific_bills || []).map((b) => buildSpecificBillCard(b, card, lang, onRecordPayment));
    nodes.push(
      createEl("section", { className: "unit-card-section stack" }, [
        createEl("h3", { text: t("unit_card.section_specific_bills") }),
        createEl("p", { className: "text-sm text-secondary", text: t("unit_card.section_specific_bills_desc") }),
        ...(billCards.length > 0 ? billCards : [createEl("p", { className: "text-secondary", text: t("unit_card.no_specific_bills") })]),
      ]),
    );

    setChildren(bodyEl, nodes);
  }

  async function loadCard(apartmentUuid) {
    if (destroyed || !apartmentUuid) {
      return;
    }
    currentApartmentUuid = apartmentUuid;
    const { year, month } = store.getPeriod();
    activeController?.abort();
    const controller = new AbortController();
    activeController = controller;
    renderSkeleton(bodyEl, 3, "card");

    try {
      const card = await fetchUnitCard(apartmentUuid, { year, month }, { signal: controller.signal });
      if (destroyed || controller.signal.aborted) {
        return;
      }
      renderCardContent(card);
    } catch (err) {
      if (destroyed || (err instanceof ApiError && (err.isAborted || err.isAuthError))) {
        return;
      }
      setChildren(bodyEl, [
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
      openDialog(dialogEl, { closeOnBackdrop: true, returnFocusTo });
      loadCard(apartmentUuid);
    },
    refreshIfOpen() {
      if (!destroyed && dialogEl.open && currentApartmentUuid) {
        loadCard(currentApartmentUuid);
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
      closeDialog(dialogEl, "destroy");
      teardownDialog();
      dialogEl.remove();
    },
  };
}
