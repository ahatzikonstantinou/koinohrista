import { t } from "./i18n.js";

let activeMenu = null;
let listenersBound = false;

export function closeActiveTableActionMenu({ restoreFocus = false } = {}) {
  if (!activeMenu) return;
  const { menuEl, triggerBtn, host } = activeMenu;
  activeMenu = null;
  menuEl.hidden = true;
  if (host && host.isConnected && menuEl.parentElement !== host) {
    host.appendChild(menuEl);
  } else if (!host?.isConnected) {
    menuEl.remove();
  }
  triggerBtn.setAttribute("aria-expanded", "false");
  if (restoreFocus && triggerBtn.isConnected) {
    triggerBtn.focus();
  }
}

function positionMenu(menuEl, triggerBtn) {
  const rect = triggerBtn.getBoundingClientRect();
  const win = triggerBtn.ownerDocument.defaultView || globalThis;
  const vw = win.innerWidth || 1024;
  const vh = win.innerHeight || 768;
  const gap = 4;

  menuEl.style.top = "0px";
  menuEl.style.left = "0px";
  const menuRect = menuEl.getBoundingClientRect();

  let top = rect.bottom + gap;
  if (top + menuRect.height > vh - 8 && rect.top - menuRect.height - gap >= 8) {
    top = rect.top - menuRect.height - gap;
  }
  let left = rect.right - menuRect.width;
  if (left < 8) left = 8;
  if (left + menuRect.width > vw - 8) {
    left = Math.max(8, vw - menuRect.width - 8);
  }

  menuEl.style.top = `${Math.round(top)}px`;
  menuEl.style.left = `${Math.round(left)}px`;
}

function bindGlobalMenuListeners(doc) {
  if (listenersBound || !doc) return;
  listenersBound = true;
  const win = doc.defaultView || globalThis;

  doc.addEventListener("click", (event) => {
    if (!activeMenu) return;
    const target = event.target;
    if (activeMenu.triggerBtn.contains(target)) return;
    if (activeMenu.menuEl.contains(target)) {
      if (target.closest("button, a.btn")) {
        queueMicrotask(() => closeActiveTableActionMenu());
      }
      return;
    }
    closeActiveTableActionMenu();
  });

  doc.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && activeMenu) {
      event.preventDefault();
      closeActiveTableActionMenu({ restoreFocus: true });
    }
  });

  win?.addEventListener?.("resize", () => closeActiveTableActionMenu(), { passive: true });
  win?.addEventListener?.("scroll", (event) => {
    if (activeMenu && event.target === activeMenu.menuEl) return;
    closeActiveTableActionMenu();
  }, { passive: true, capture: true });
}

function findActionHost(td) {
  const cluster = td.querySelector(":scope > .cluster");
  if (cluster) return cluster;
  return td;
}

/**
 * Compact table action cells: show up to 2 buttons directly; for 3+ buttons,
 * keep the first button visible and move the rest into a 3-dots menu.
 * @param {ParentNode | null | undefined} root
 */
export function enhanceTableActions(root = globalThis.document) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  const doc = root.ownerDocument || (root.nodeType === 9 ? root : globalThis.document);
  if (!doc) return;
  bindGlobalMenuListeners(doc);

  const cells = root.querySelectorAll("table.data-table tbody td, table.table tbody td");
  for (const td of cells) {
    if (td.dataset.actionsCompacted === "1") continue;
    const host = findActionHost(td);
    const buttons = Array.from(host.children).filter(
      (el) => el.matches("button, a.btn") && !el.classList.contains("table-actions-more-btn"),
    );
    if (buttons.length < 3) continue;

    td.dataset.actionsCompacted = "1";
    host.classList.add("table-actions-cell");

    const triggerBtn = doc.createElement("button");
    triggerBtn.type = "button";
    triggerBtn.className = "btn btn-secondary btn-sm table-actions-more-btn";
    triggerBtn.setAttribute("aria-haspopup", "menu");
    triggerBtn.setAttribute("aria-expanded", "false");
    triggerBtn.setAttribute("aria-label", t("actions.more_actions"));
    triggerBtn.textContent = "⋯";

    const menuEl = doc.createElement("div");
    menuEl.className = "table-actions-menu";
    menuEl.setAttribute("role", "menu");
    menuEl.hidden = true;

    for (const extraBtn of buttons.slice(1)) {
      extraBtn.setAttribute("role", "menuitem");
      menuEl.appendChild(extraBtn);
    }

    triggerBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      const isOpen = activeMenu && activeMenu.menuEl === menuEl;
      closeActiveTableActionMenu();
      if (isOpen) return;
      doc.body.appendChild(menuEl);
      menuEl.hidden = false;
      triggerBtn.setAttribute("aria-expanded", "true");
      activeMenu = { menuEl, triggerBtn, host };
      positionMenu(menuEl, triggerBtn);
    });

    host.appendChild(triggerBtn);
    host.appendChild(menuEl);
  }
}
