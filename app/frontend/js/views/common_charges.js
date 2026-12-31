import { onLanguageChange, t } from "../core/i18n.js";
import { createEl, setChildren } from "../core/ui_primitives.js";
import { mountIssueTab } from "./_common_charges_issue.js";
import { mountExpensesTab } from "./expenses.js";
import { mountCollectionsTab } from "./payments.js";

const TABS = [
  { id: "expenses", label: "finance_v2.tab_expenses_list", mount: mountExpensesTab },
  { id: "issue", label: "common_charges.tab_issue", mount: mountIssueTab },
  { id: "collections", label: "nav.payments", mount: mountCollectionsTab },
];

export function mount({ root, store }) {
  const params = new URLSearchParams(location.hash.split("?")[1]);
  let activeTab = TABS.find((tab) => tab.id === params.get("tab")) ?? TABS[0];
  let cleanup;
  const title = createEl("h1", {
    className: "view-title",
    text: t("nav.common_charges"),
  });
  const tabBar = createEl("div", {
    className: "page-tabs common-charges-tabs",
    role: "tablist",
    "aria-label": t("nav.common_charges"),
  });
  const panel = createEl("div", { id: "common-charges-panel", role: "tabpanel" });
  setChildren(root, [
    createEl("div", { className: "stack common-charges-workflow", "data-guide-id": "common-charges-header" }, [
      title, tabBar, panel,
    ]),
  ]);

  function renderTabs() {
    title.textContent = t("nav.common_charges");
    tabBar.setAttribute("aria-label", title.textContent);
    setChildren(tabBar, TABS.map((tab, index) => {
      const selected = tab === activeTab;
      return createEl("button", {
        id: `common-charges-tab-${tab.id}`,
        type: "button",
        className: "page-tab",
        role: "tab",
        "aria-selected": String(selected),
        "aria-controls": panel.id,
        tabindex: selected ? "0" : "-1",
        text: t(tab.label),
        onClick: () => selectTab(tab),
        onKeydown: (event) => {
          const last = TABS.length - 1;
          const next = {
            ArrowLeft: (index + last) % TABS.length,
            ArrowRight: (index + 1) % TABS.length,
            Home: 0,
            End: last,
          }[event.key];
          if (next === undefined) return;
          event.preventDefault();
          selectTab(TABS[next]);
        },
      });
    }));
  }

  function mountTab() {
    cleanup?.();
    panel.setAttribute("aria-labelledby", `common-charges-tab-${activeTab.id}`);
    cleanup = activeTab.mount({ root: panel, store });
  }

  function selectTab(tab) {
    if (activeTab === tab) return;
    activeTab = tab;
    history.pushState(null, "", `#common-charges?tab=${tab.id}`);
    renderTabs();
    mountTab();
    tabBar.querySelector('[aria-selected="true"]')?.focus();
  }

  renderTabs();
  mountTab();
  const unsubscribe = onLanguageChange(renderTabs);
  return () => {
    cleanup?.();
    unsubscribe();
  };
}
