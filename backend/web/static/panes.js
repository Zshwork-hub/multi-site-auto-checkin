"use strict";

// 仅保存在当前页面内。历史条目只记录面板名称，不携带用户、账号或凭据。
const compactView = matchMedia("(max-width: 740px)");
const paneStates = new Map();

function paneState(id) {
  if (!paneStates.has(id)) paneStates.set(id, { key: null, scroll: 0 });
  return paneStates.get(id);
}

function paneRow(title, meta, badge, problem = "") {
  const text = node("span", "", "entry-text");
  text.append(node("strong", title));
  if (meta) text.append(node("span", meta, "entry-meta"));
  if (problem) text.append(node("span", problem, "entry-problem"));
  const arrow = node("span", "", "entry-arrow");
  arrow.setAttribute("aria-hidden", "true");
  return [text, ...(badge ? [badge] : []), arrow];
}

function markStatus(status, label) {
  return node("span", label || statusLabels[status], "entry-state " + status);
}

function facts(...pairs) {
  const list = node("dl", "", "facts");
  for (const [key, value] of pairs) {
    if (value) list.append(node("dt", key), node("dd", value));
  }
  return list;
}

function refocusAfterRender(root) {
  const active = document.activeElement;
  const target = root.contains(active) && (active.dataset.action || active.dataset.entry);
  const opened = new Set([...root.querySelectorAll("details[open][data-fold]")].map(d => d.dataset.fold));
  return () => {
    for (const d of root.querySelectorAll("details[data-fold]")) {
      if (opened.has(d.dataset.fold)) d.open = true;
    }
    if (target) [...root.querySelectorAll("[data-action],[data-entry]")]
      .find(el => (el.dataset.action || el.dataset.entry) === target)?.focus({preventScroll:true});
  };
}

function rowAction(text, run, disabled, key = text) {
  const btn = button(text, run, disabled);
  btn.dataset.action = key;
  return btn;
}

function paneOpen(root) {
  return compactView.matches && window.history.state?.pane === root.id;
}

function backToList(root) {
  if (!confirmLeavingSettings(root)) return;
  if (window.history.state?.pane === root.id) window.history.back();
}

// 桌面点选时只切换右栏；手机用同一个详情节点，返回原列表并恢复焦点和滚动。
function renderPanes(root, label, rows, fallback, preferred) {
  const state = paneState(root.id);
  const recover = refocusAfterRender(root);
  root.classList.add("panes");
  const list = node("div", "", "entries");
  list.setAttribute("role", "group");
  list.setAttribute("aria-label", label);
  const panel = node("div", "", "entry-detail");
  const back = button("返回" + label, () => backToList(root));
  back.className = "pane-back";
  let display;
  panel.append(back);
  const choices = new Map();
  const select = (key, clicked = false) => {
    const item = rows.find(row => row.key === key);
    if (!item) return;
    const updated = state.key !== key;
    if (clicked && updated && !confirmLeavingSettings(root)) return;
    if (clicked && compactView.matches && !paneOpen(root)) {
      state.scroll = window.scrollY;
      window.history.pushState({ pane: root.id }, "");
    }
    state.key = key;
    root.classList.toggle("single", paneOpen(root));
    for (const [id, control] of choices) {
      if (id === key) control.setAttribute("aria-current", "true");
      else control.removeAttribute("aria-current");
    }
    if (!clicked || updated || !display || display.childElementCount < 2) {
      // 让旧请求持有的节点脱离文档，迟到的响应不能覆盖新选中的用户或记录。
      display = node("div", "", "entry-content");
      display.tabIndex = -1;
      display.append(node("h2", item.heading || item.title));
      panel.replaceChildren(back, display);
      if (!compactView.matches || paneOpen(root)) item.show(display);
    }
    if (clicked && paneOpen(root)) {
      window.scrollTo(0, 0);
      display.focus({preventScroll:true});
    }
  };
  for (const item of rows) {
    const control = button("", () => select(item.key, true));
    control.className = "entry" + (item.problem ? " problem" : "");
    control.dataset.entry = item.key;
    control.append(...paneRow(item.title, item.meta, item.badge, item.problem));
    choices.set(item.key, control);
    list.append(control);
  }
  state.select = select;
  state.sync = () => {
    root.classList.toggle("single", Boolean(rows.length) && paneOpen(root));
    if (rows.length && display.childElementCount < 2 && (paneOpen(root) || !compactView.matches)) select(state.key);
  };
  state.restore = () => {
    state.sync();
    if (!compactView.matches) return;
    if (paneOpen(root)) {
      display.focus({preventScroll:true});
      window.scrollTo(0, 0);
    } else {
      choices.get(state.key)?.focus({preventScroll:true});
      window.scrollTo(0, state.scroll);
    }
  };
  if (!rows.length) {
    root.classList.remove("single");
    root.replaceChildren(fallback || empty("暂无记录"));
    return;
  }
  root.replaceChildren(list, panel);
  const key = [preferred, state.key].find(k => choices.has(k)) ?? rows[0].key;
  select(key);
  recover();
}

compactView.addEventListener("change", () => {
  for (const state of paneStates.values()) state.sync?.();
});
window.addEventListener("popstate", event => {
  const root = [...document.querySelectorAll(".panes.single")].find(p => p.getClientRects().length) || byId(event.state?.pane);
  if (!root || !root.getClientRects().length) return;
  if (!confirmLeavingSettings(root)) {
    window.history.pushState({pane:root.id}, "");
    return;
  }
  paneState(root.id).restore?.();
});
