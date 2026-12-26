/**
 * Koinohrista v2 — Common Charges View (Vanilla ES6+).
 * Responds to `periodChanged` & `buildingChanged`, enforces Read-Only guards
 * (`vm.can_write`), supports Calculate, Issue, Recalculate & Transfer Adjustment,
 * Manual +/- Adjustment, PDF downloads, 1-tap Web Share, and Table-to-Card (<768px).
 */

import {
  ApiError,
  calculateCommonCharges,
  fetchCommonCharges,
  issueCommonChargesStatement,
  recalculateCommonChargesAdjustment,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, onLanguageChange, t } from "../core/i18n.js";
import { createTableWithViewToggle } from "../core/view_mode_toggle.js";
import {
  canWebShare,
  createEl,
  renderSkeleton,
  setChildren,
  shareContent,
  showToast,
} from "../core/ui_primitives.js";
import {
  STATUS_FILTER_KEYS,
  buildAdjustmentBanner,
  buildApartmentsTable,
  buildAssessmentsTable,
  buildSummaryCards,
  filterApartmentsByStatus,
  filterAssessmentsByStatus,
  openManualAdjustmentDialog,
} from "./_common_charges_renderers.js";

function resolveTargetOpenPeriod(sourceYear, sourceMonth) {
  const now = new Date();
  let targetYear = now.getFullYear();
  let targetMonth = now.getMonth() + 1;
  if (targetYear === sourceYear && targetMonth === sourceMonth) {
    targetMonth = sourceMonth === 12 ? 1 : sourceMonth + 1;
    targetYear = sourceMonth === 12 ? sourceYear + 1 : sourceYear;
  }
  return { targetYear, targetMonth };
}

/**
 * Mount the Common Charges view.
 * @param {{ root: HTMLElement, store: any }} ctx
 * @returns {Promise<() => void>}
 */
export async function mount({ root, store }) {
  const mainArea = createEl("div", { className: "stack" });
  const dialogHost = createEl("div", {});
  setChildren(root, [mainArea, dialogHost]);

  let unmounted = false;
  let lastVm = null;
  let activeStatusFilter = "all";

  async function handleCalculate(btn) {
    const state = store.getState();
    if (!state.buildingUuid) {
      return;
    }
    await withButtonLock(btn, async () => {
      try {
        await calculateCommonCharges({
          building_uuid: state.buildingUuid,
          year: state.year,
          month: state.month,
        });
        showToast(t("common_charges.calculated_toast"), { variant: "success" });
        await loadAndRender();
      } catch (err) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
          variant: "danger",
        });
      }
    });
  }

  async function handleIssue(btn) {
    if (!lastVm?.statement_uuid) {
      return;
    }
    await withButtonLock(btn, async () => {
      try {
        await issueCommonChargesStatement(lastVm.statement_uuid, {});
        showToast(t("common_charges.issued_toast"), { variant: "success" });
        await loadAndRender();
      } catch (err) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
          variant: "danger",
        });
      }
    });
  }

  async function handleRecalculateAdjustment(btn) {
    if (!lastVm) {
      return;
    }
    const { targetYear, targetMonth } = resolveTargetOpenPeriod(
      lastVm.billing_year,
      lastVm.billing_month,
    );
    await withButtonLock(btn, async () => {
      try {
        const res = await recalculateCommonChargesAdjustment({
          building_uuid: lastVm.building_uuid,
          source_year: lastVm.billing_year,
          source_month: lastVm.billing_month,
          target_year: targetYear,
          target_month: targetMonth,
        });
        showToast(
          t("common_charges.adjustment_transferred_toast", {
            count: Number(res?.transferred_count || 0),
          }),
          { variant: "success" },
        );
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
    if (vm.can_write) {
      const canCalc = vm.statement_status === "preview" || vm.statement_status === "draft";
      if (canCalc) {
        headerActions.push(
          createEl("button", {
            type: "button",
            className: "btn btn-primary",
            "data-guide-id": "common-charges-calculate-btn",
            text: t("common_charges.calculate_btn"),
            onClick: (ev) => handleCalculate(ev.currentTarget),
          }),
        );
      }
      if (vm.statement_uuid && vm.statement_status === "draft") {
        headerActions.push(
          createEl("button", {
            type: "button",
            className: "btn btn-success",
            "data-guide-id": "common-charges-issue-btn",
            text: t("common_charges.issue_btn"),
            onClick: (ev) => handleIssue(ev.currentTarget),
          }),
        );
      }
      headerActions.push(
        createEl("button", {
          type: "button",
          className: "btn btn-secondary",
          "data-guide-id": "common-charges-manual-adjustment-btn",
          text: t("common_charges.manual_adjustment_btn"),
          onClick: () =>
            openManualAdjustmentDialog({
              dialogHost,
              vm,
              onSaved: () => loadAndRender(),
            }),
        }),
      );
    }

    if (vm.utilities_table_pdf_url) {
      headerActions.push(
        createEl("a", {
          className: "btn btn-secondary",
          href: vm.utilities_table_pdf_url,
          target: "_blank",
          rel: "noopener",
          "data-guide-id": "common-charges-pdf-table-btn",
          text: t("common_charges.pdf_table_btn"),
        }),
      );
      if (canWebShare()) {
        headerActions.push(
          createEl("button", {
            type: "button",
            className: "btn btn-ghost",
            text: t("common_charges.share_btn"),
            onClick: () =>
              shareContent({
                title: `${t("common_charges.title")} (${vm.building_name})`,
                url: `${globalThis.location?.origin || ""}${vm.utilities_table_pdf_url}`,
              }),
          }),
        );
      }
    }

    const header = createEl("div", { className: "page-header", "data-guide-id": "common-charges-header" }, [
      createEl("div", { className: "page-header-main" }, [
        createEl("h1", { className: "view-title", text: t("common_charges.title") }),
        createEl("p", { className: "text-muted", text: t("common_charges.subtitle") }),
      ]),
      createEl("div", { className: "page-header-actions" }, headerActions),
    ]);

    const summary = buildSummaryCards(vm, lang);
    const banner = buildAdjustmentBanner(vm, {
      onRecalculateAdjustment: handleRecalculateAdjustment,
    });

    const filteredApartments = filterApartmentsByStatus(vm.apartments, activeStatusFilter);
    const filteredAssessments = filterAssessmentsByStatus(vm.assessments, activeStatusFilter);
    const filterButtons = STATUS_FILTER_KEYS.map((key, idx) => {
      const count = filterApartmentsByStatus(vm.apartments, key).length;
      const isSelected = activeStatusFilter === key;
      return createEl("button", {
        type: "button",
        role: "tab",
        "aria-selected": String(isSelected),
        "aria-pressed": String(isSelected),
        tabindex: isSelected ? "0" : "-1",
        "data-filter": key,
        className: "filter-pill",
        text: `${t(`finance_v2.filter_${key}`)} (${count})`,
        onClick: () => {
          activeStatusFilter = key;
          renderView();
        },
        onKeydown: (ev) => {
          let nextIdx = idx;
          if (ev.key === "ArrowRight") nextIdx = (idx + 1) % STATUS_FILTER_KEYS.length;
          else if (ev.key === "ArrowLeft") nextIdx = (idx - 1 + STATUS_FILTER_KEYS.length) % STATUS_FILTER_KEYS.length;
          else if (ev.key === "Home") nextIdx = 0;
          else if (ev.key === "End") nextIdx = STATUS_FILTER_KEYS.length - 1;
          else return;
          ev.preventDefault();
          activeStatusFilter = STATUS_FILTER_KEYS[nextIdx];
          renderView();
          mainArea.querySelector(`[data-filter="${activeStatusFilter}"]`)?.focus();
        },
      });
    });
    const shareNotice = (row) =>
      shareContent({
        title: `${t("common_charges.notice_pdf_btn")} — ${row.display_name || row.apartment_name}`,
        url: `${globalThis.location?.origin || ""}${row.notice_pdf_url}`,
      });

    const apartmentsSection =
      filteredApartments.length > 0
        ? createTableWithViewToggle({
          tableKey: "common_charges_apartments",
          guideId: "common-charges-apartments-density-toggle",
          leftContent: createEl("div", {
            className: "filter-pills",
            role: "tablist",
            "aria-label": t("common_charges.col_status"),
            "data-guide-id": "common-charges-filters",
          }, filterButtons),
          tableEl: buildApartmentsTable(vm, lang, { onShareNotice: shareNotice, apartments: filteredApartments }),
        })
        : createEl("div", { className: "stack-sm" }, [
          createEl("section", {
            className: "view-toolbar",
            "data-guide-id": "common-charges-filters",
          }, [
            createEl("div", {
              className: "filter-pills",
              role: "tablist",
              "aria-label": t("common_charges.col_status"),
            }, filterButtons),
          ]),
          createEl("div", { className: "card empty-state" }, [
            createEl("p", { className: "text-muted", text: t("common_charges.empty_state") }),
          ]),
        ]);

    const nodes = [header, summary];
    if (banner) {
      nodes.push(banner);
    }
    nodes.push(apartmentsSection);
    if (filteredAssessments.length > 0) {
      nodes.push(createEl("section", { className: "stack-sm" }, [
        createTableWithViewToggle({
          tableKey: "common_charges_assessments",
          guideId: "common-charges-assessments-density-toggle",
          leftContent: createEl("h2", { className: "section-title", text: t("unit_card.section_period_assessments") }),
          tableEl: buildAssessmentsTable(vm, filteredAssessments, lang, { onShareNotice: shareNotice }),
        }),
      ]));
    }
    setChildren(mainArea, nodes);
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
      const vm = await fetchCommonCharges({
        buildingUuid: state.buildingUuid,
        year: state.year,
        month: state.month,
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
