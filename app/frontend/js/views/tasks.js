/**
 * Koinohrista v2 — Building Tasks View (Vanilla ES6+ Modules).
 * Enforces Read-Only UI for non-admin roles and keeps data-guide-id outside <dialog>.
 */
import {
  ApiError,
  createBuildingTask,
  deleteBuildingTask,
  fetchBuildingTasks,
  updateBuildingTask,
  withButtonLock,
} from "../core/api.js";
import { getLanguage, t } from "../core/i18n.js";
import { closeDialog, createEl, openDialog, renderSkeleton, setChildren, setupDialog, showToast } from "../core/ui_primitives.js";
import { applyTableCardsMode, createViewModeToggle, getStoredViewMode } from "../core/view_mode_toggle.js";
import { formatCurrency, formatDecimalDisplay, parseDecimalInput } from "../utils.js";

const CATEGORIES = ["maintenance", "repair", "inspection", "cleaning", "legal", "other"];
const PRIORITIES = ["low", "normal", "high", "urgent"];
const STATUSES = ["open", "in_progress", "completed", "cancelled"];

function canManageTasks(ctx) {
  const role = String(ctx?.active_role || "").toLowerCase();
  if (role !== "org_admin" && role !== "building_admin") return false;
  const navItem = Array.isArray(ctx?.navigation_items)
    ? ctx.navigation_items.find((item) => item?.id === "tasks")
    : null;
  return !navItem?.is_read_only;
}

function createTaskModalController({ dialogHost, buildingUuid, onSaved }) {
  let editingTask = null;
  const titleEl = createEl("h2", { id: "building-task-modal-title" });
  const closeBtn = createEl("button", {
    type: "button",
    className: "btn btn-ghost btn-icon",
    "data-dialog-close": true,
    "aria-label": t("actions.close"),
    text: "×",
  });
  const errorEl = createEl("div", { className: "alert alert-danger", role: "alert", hidden: true });
  const bodyEl = createEl("div", { className: "dialog-body stack" });
  const cancelBtn = createEl("button", {
    type: "button",
    className: "btn btn-secondary",
    "data-dialog-close": true,
    text: t("actions.cancel"),
  });
  const saveBtn = createEl("button", { type: "submit", className: "btn btn-primary", text: t("actions.save") });

  const formEl = /** @type {HTMLFormElement} */ (
    createEl("form", { id: "building-task-form", novalidate: true }, [
      bodyEl,
      createEl("div", { className: "dialog-footer" }, [cancelBtn, saveBtn]),
    ])
  );
  const dialogEl = /** @type {HTMLDialogElement} */ (
    createEl("dialog", { id: "building-task-modal", "aria-labelledby": "building-task-modal-title" }, [
      createEl("div", { className: "dialog-header" }, [titleEl, closeBtn]),
      formEl,
    ])
  );
  dialogHost.appendChild(dialogEl);
  const teardown = setupDialog(dialogEl, { closeOnBackdrop: true });

  let titleInput = null;
  let categorySelect = null;
  let prioritySelect = null;
  let statusSelect = null;
  let dueDateInput = null;
  let assigneeInput = null;
  let costInput = null;
  let descInput = null;

  function showError(msg) {
    errorEl.textContent = msg || "";
    errorEl.hidden = !msg;
  }

  function buildSelect(id, options, selected, prefix) {
    return createEl(
      "select",
      { id },
      options.map((opt) =>
        createEl("option", { value: opt, selected: opt === selected, text: t(`${prefix}${opt}`) }),
      ),
    );
  }

  function renderFields(task) {
    const lang = getLanguage();
    titleInput = createEl("input", {
      type: "text",
      id: "task-f-title",
      required: true,
      maxlength: "200",
      value: task?.title || "",
      placeholder: t("tasks.title_placeholder"),
    });
    categorySelect = buildSelect("task-f-category", CATEGORIES, task?.category || "maintenance", "tasks.cat_");
    prioritySelect = buildSelect("task-f-priority", PRIORITIES, task?.priority || "normal", "tasks.prio_");
    statusSelect = buildSelect("task-f-status", STATUSES, task?.status || "open", "tasks.status_");
    dueDateInput = createEl("input", { type: "date", id: "task-f-due", value: task?.due_date || "" });
    assigneeInput = createEl("input", {
      type: "text",
      id: "task-f-assignee",
      maxlength: "150",
      value: task?.assignee_name || "",
    });
    costInput = createEl("input", {
      type: "text",
      id: "task-f-cost",
      inputmode: "decimal",
      value: task?.estimated_cost != null ? formatDecimalDisplay(task.estimated_cost, lang, { decimals: 2 }) : "",
    });
    descInput = createEl("textarea", {
      id: "task-f-desc",
      rows: "3",
      maxlength: "2000",
      text: task?.description || "",
    });

    setChildren(bodyEl, [
      errorEl,
      createEl("div", { className: "field" }, [
        createEl("label", { for: "task-f-title", text: t("tasks.field_title") }),
        titleInput,
      ]),
      createEl("div", { className: "form-grid-3" }, [
        createEl("div", { className: "field" }, [
          createEl("label", { for: "task-f-category", text: t("tasks.field_category") }),
          categorySelect,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "task-f-priority", text: t("tasks.field_priority") }),
          prioritySelect,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "task-f-status", text: t("tasks.field_status") }),
          statusSelect,
        ]),
      ]),
      createEl("div", { className: "form-grid-3" }, [
        createEl("div", { className: "field" }, [
          createEl("label", { for: "task-f-due", text: t("tasks.field_due_date") }),
          dueDateInput,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "task-f-assignee", text: t("tasks.field_assignee") }),
          assigneeInput,
        ]),
        createEl("div", { className: "field" }, [
          createEl("label", { for: "task-f-cost", text: t("tasks.field_estimated_cost") }),
          costInput,
        ]),
      ]),
      createEl("div", { className: "field" }, [
        createEl("label", { for: "task-f-desc", text: t("tasks.field_description") }),
        descInput,
      ]),
    ]);
    applyTableCardsMode(root, getStoredViewMode("tasks") === "bento_cards");
  }

  formEl.addEventListener("submit", async (event) => {
    event.preventDefault();
    showError("");
    const title = titleInput?.value.trim() || "";
    if (!title) {
      showError(t("tasks.title_required"));
      return;
    }
    const rawCost = costInput?.value.trim() || "";
    const parsedCost = rawCost ? parseDecimalInput(rawCost) : null;
    if (rawCost && (parsedCost === null || Number(parsedCost) < 0)) {
      showError(t("tasks.invalid_cost"));
      return;
    }

    const payload = {
      title,
      category: categorySelect?.value || "maintenance",
      priority: prioritySelect?.value || "normal",
      status: statusSelect?.value || "open",
      due_date: dueDateInput?.value || null,
      assignee_name: assigneeInput?.value.trim() || null,
      estimated_cost: parsedCost,
      description: descInput?.value.trim() || null,
    };

    await withButtonLock(saveBtn, async () => {
      try {
        if (editingTask) {
          await updateBuildingTask(buildingUuid, editingTask.public_uuid, payload);
          showToast(t("tasks.updated_toast"), { variant: "success" });
        } else {
          await createBuildingTask(buildingUuid, payload);
          showToast(t("tasks.created_toast"), { variant: "success" });
        }
        closeDialog(dialogEl, "saved");
        await onSaved?.();
      } catch (err) {
        showError(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"));
      }
    });
  });

  return {
    open(task = null) {
      editingTask = task;
      titleEl.textContent = task ? t("tasks.edit_title") : t("tasks.add_title");
      showError("");
      renderFields(task);
      openDialog(dialogEl);
    },
    destroy() {
      teardown();
      dialogEl.remove();
    },
  };
}

export async function mount({ root, store }) {
  const state = store.getState();
  const buildingUuid = state.buildingUuid;
  const ctx = state.context;
  const canEdit = canManageTasks(ctx);
  const currency = ctx?.base_currency || "EUR";
  const lang = getLanguage();

  if (!buildingUuid) {
    setChildren(root, [
      createEl("section", { className: "card stack" }, [
        createEl("h1", { text: t("tasks.title") }),
        createEl("p", { className: "text-secondary", text: t("topbar.select_building_hint") }),
      ]),
    ]);
    return () => {};
  }

  let activeFilter = "all";
  let tasksList = [];
  const dialogHost = globalThis.document?.getElementById("shell-dialog-host") || globalThis.document?.body;
  const taskModal = canEdit
    ? createTaskModalController({ dialogHost, buildingUuid, onSaved: () => loadTasks() })
    : null;

  function render() {
    const filtered = activeFilter === "all"
      ? tasksList
      : tasksList.filter((item) => item.status === activeFilter);

    const filterButtons = ["all", ...STATUSES].map((filterKey) =>
      createEl("button", {
        type: "button",
        className: "filter-pill",
        "aria-pressed": String(activeFilter === filterKey),
        text: filterKey === "all" ? t("tasks.filter_all") : t(`tasks.status_${filterKey}`),
        onClick: () => {
          activeFilter = filterKey;
          render();
        },
      }),
    );

    const rows = filtered.map((task) =>
      createEl("tr", {}, [
        createEl("td", { "data-label": t("tasks.field_title") }, [
          createEl("strong", { text: task.title }),
          task.description ? createEl("div", { className: "text-xs text-secondary", text: task.description }) : null,
        ]),
        createEl("td", { "data-label": t("tasks.field_category"), text: t(`tasks.cat_${task.category}`) }),
        createEl("td", { "data-label": t("tasks.field_priority") }, [
          createEl("span", {
            className: task.priority === "urgent" || task.priority === "high" ? "badge badge-warning" : "badge",
            text: t(`tasks.prio_${task.priority}`),
          }),
        ]),
        createEl("td", { "data-label": t("tasks.field_status") }, [
          createEl("span", {
            className: task.status === "completed" ? "badge badge-success" : "badge",
            text: t(`tasks.status_${task.status}`),
          }),
        ]),
        createEl("td", { "data-label": t("tasks.field_due_date"), text: task.due_date || "—" }),
        createEl("td", { "data-label": t("tasks.field_assignee"), text: task.assignee_name || "—" }),
        createEl("td", {
          className: "num",
          "data-label": t("tasks.field_estimated_cost"),
          text: task.estimated_cost != null ? formatCurrency(task.estimated_cost, currency, lang) : "—",
        }),
        canEdit
          ? createEl("td", { "data-label": t("actions.edit") }, [
            createEl("div", { className: "cluster" }, [
              createEl("button", {
                type: "button",
                className: "btn btn-secondary btn-sm",
                text: t("actions.edit"),
                onClick: () => taskModal?.open(task),
              }),
              createEl("button", {
                type: "button",
                className: "btn btn-ghost btn-sm",
                text: t("actions.delete"),
                onClick: async (ev) => {
                  const btn = /** @type {HTMLElement} */ (ev.currentTarget);
                  await withButtonLock(btn, async () => {
                    try {
                      await deleteBuildingTask(buildingUuid, task.public_uuid);
                      showToast(t("tasks.deleted_toast"), { variant: "success" });
                      await loadTasks();
                    } catch (err) {
                      showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), {
                        variant: "danger",
                      });
                    }
                  });
                },
              }),
            ]),
          ])
          : null,
      ]),
    );

    const viewToggle = createViewModeToggle({
      pageKey: "tasks",
      mode: getStoredViewMode("tasks"),
      guideId: "tasks-density-toggle",
      onChange: () => render(),
    });

    const headerActions = canEdit
      ? createEl("button", {
        type: "button",
        className: "btn btn-primary",
        "data-guide-id": "tasks-add-btn",
        text: t("tasks.add_btn"),
        onClick: () => taskModal?.open(null),
      })
      : createEl("span", { className: "badge", text: t("status.read_only") });

    const pageHeader = createEl("section", { className: "page-header" }, [
      createEl("div", { className: "page-header-main" }, [
        createEl("h1", { text: t("tasks.title") }),
        createEl("p", { className: "text-secondary", text: t("tasks.subtitle") }),
      ]),
      createEl("div", { className: "page-header-actions" }, [headerActions]),
    ]);

    setChildren(root, [
      createEl("div", { className: "stack", "data-guide-id": "building-tasks-view" }, [
        pageHeader,
        createEl("section", { className: "card stack" }, [
          createEl("div", { className: "view-toolbar" }, [
            createEl("div", { className: "filter-pills" }, filterButtons),
            viewToggle,
          ]),
          filtered.length === 0
            ? createEl("p", { className: "text-secondary", text: t("tasks.empty_state") })
            : createEl("div", { className: "data-table-wrap" }, [
              createEl("table", { className: "data-table" }, [
                createEl("thead", {}, [
                  createEl("tr", {}, [
                    createEl("th", { scope: "col", text: t("tasks.field_title") }),
                    createEl("th", { scope: "col", text: t("tasks.field_category") }),
                    createEl("th", { scope: "col", text: t("tasks.field_priority") }),
                    createEl("th", { scope: "col", text: t("tasks.field_status") }),
                    createEl("th", { scope: "col", text: t("tasks.field_due_date") }),
                    createEl("th", { scope: "col", text: t("tasks.field_assignee") }),
                    createEl("th", { scope: "col", text: t("tasks.field_estimated_cost") }),
                    canEdit ? createEl("th", { scope: "col", text: t("actions.edit") }) : null,
                  ]),
                ]),
                createEl("tbody", {}, rows),
              ]),
            ]),
        ]),
      ]),
    ]);
    applyTableCardsMode(root, getStoredViewMode("tasks") === "bento_cards");
  }

  async function loadTasks() {
    renderSkeleton(root, 3, "card");
    try {
      tasksList = await fetchBuildingTasks(buildingUuid);
      render();
    } catch (err) {
      showToast(err instanceof ApiError ? err.userMessage : t("errors.unknown_error"), { variant: "danger" });
    }
  }

  await loadTasks();
  return () => {
    taskModal?.destroy();
  };
}
