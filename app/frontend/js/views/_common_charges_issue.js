import {
  ApiError,
  calculateCommonCharges,
  fetchCommonCharges,
  issueCommonChargesStatement,
  recalculateCommonChargesAdjustment,
  reissueCommonChargesStatement,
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
  buildSummaryCards,
  filterApartmentsByStatus,
  openManualAdjustmentDialog,
} from "./_common_charges_renderers.js";

const ISSUED_STATUSES = new Set(["issued", "partially_paid", "paid"]);

export function mountIssueTab({ root, store }) {
  const mainArea = createEl("div", { className: "stack" });
  const dialogHost = createEl("div", {});
  setChildren(root, [mainArea, dialogHost]);

  let unmounted = false;
  let requestId = 0;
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

  async function handleIssue(btn, vm, reissue = false) {
    await withButtonLock(btn, async () => {
      try {
        const statement = reissue
          ? await reissueCommonChargesStatement(vm.statement_uuid)
          : await issueCommonChargesStatement(vm.statement_uuid);
        showToast(t(reissue ? "common_charges.reissued_toast" : "common_charges.issued_toast", {
          revision: statement.revision_number,
        }), { variant: "success" });
        await loadAndRender();
        if (lastVm?.statement_uuid === vm.statement_uuid) {
          mainArea.querySelector('[data-guide-id="common-charges-apartments-table"]')?.focus();
        }
      } catch (err) {
        showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
          variant: "danger",
        });
      }
    });
  }

  async function handleRecalculateAdjustment(btn, vm) {
    const targetYear = vm.billing_month === 12 ? vm.billing_year + 1 : vm.billing_year;
    const targetMonth = (vm.billing_month % 12) + 1;
    await withButtonLock(btn, async () => {
      try {
        const res = await recalculateCommonChargesAdjustment({
          building_uuid: vm.building_uuid,
          source_year: vm.billing_year,
          source_month: vm.billing_month,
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
    const issued = ISSUED_STATUSES.has(vm.statement_status);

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
            onClick: (ev) => handleIssue(ev.currentTarget, vm),
          }),
        );
      }
      if (issued && vm.post_issue_correction_mode === "reissue") {
        headerActions.push(createEl("button", {
          type: "button",
          className: "btn btn-primary",
          "data-guide-id": "common-charges-reissue-btn",
          text: t("common_charges.reissue_btn", { revision: vm.revision_number + 1 }),
          onClick: (ev) => handleIssue(ev.currentTarget, vm, true),
        }));
      }
      if (canCalc) headerActions.push(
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

    const header = createEl("div", { className: "page-header" }, [
      createEl("div", { className: "page-header-main" }, [
        createEl("span", { className: "badge badge-neutral", text: issued
          ? t("common_charges.issued_revision", { revision: vm.revision_number })
          : t("common_charges.status_draft") }),
        createEl("p", { className: "text-muted", text: t("common_charges.subtitle") }),
      ]),
      createEl("div", { className: "page-header-actions" }, headerActions),
    ]);

    const summary = buildSummaryCards(vm, lang);
    const banner = issued && vm.post_issue_correction_mode === "carryover_adjustment"
      ? buildAdjustmentBanner(vm, {
          onRecalculateAdjustment: (btn) => handleRecalculateAdjustment(btn, vm),
        })
      : null;

    const filteredApartments = filterApartmentsByStatus(vm.apartments, activeStatusFilter);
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
        text: `${t(`common_charges.filter_${key}`)} (${count})`,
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
    const shareNotice = (row, button) => withButtonLock(button, async () => {
      try {
        const response = await fetch(`${row.notice_pdf_url}&lang=${encodeURIComponent(lang)}`);
        if (!response.ok) throw new Error();
        const period = `${vm.billing_year}-${String(vm.billing_month).padStart(2, "0")}`;
        const filename = `${t("common_charges.notice_file_name")} - ${row.apartment_name} - ${period} v${vm.revision_number}.pdf`;
        const blob = await response.blob();
        const files = [new File([blob], filename, { type: "application/pdf" })];
        if (canWebShare({ files })) {
          try {
            await navigator.share({ files });
            return;
          } catch (err) {
            if (err.name === "AbortError") return;
          }
        }
        const url = URL.createObjectURL(blob);
        createEl("a", { href: url, download: filename }).click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch {
        showToast(t("errors.unknown_error"), { variant: "danger" });
      }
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
          tableEl: buildApartmentsTable(vm, lang, {
            apartments: filteredApartments,
            onShareNotice: shareNotice,
          }),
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
    setChildren(mainArea, nodes);
  }

  async function loadAndRender() {
    if (unmounted) {
      return;
    }
    const loadId = ++requestId;
    const state = store.getState();
    lastVm = null;
    if (!state.buildingUuid) return;
    renderSkeleton(mainArea, 4, "card");
    try {
      const vm = await fetchCommonCharges({
        buildingUuid: state.buildingUuid,
        year: state.year,
        month: state.month,
      });
      if (unmounted || loadId !== requestId) {
        return;
      }
      lastVm = vm;
      renderView();
    } catch (err) {
      if (unmounted || loadId !== requestId) {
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

  const unsubPeriod = store.on("periodChanged", loadAndRender);
  const unsubBuilding = store.on("buildingChanged", loadAndRender);
  const unsubLang = onLanguageChange(() => renderView());

  void loadAndRender();

  return () => {
    unmounted = true;
    unsubPeriod();
    unsubBuilding();
    unsubLang();
  };
}
