"use strict";

const byId = (id) => document.getElementById(id);
const credentialUrl = "/api/modules/mihoyo/credentials";
const qrUrl = "/api/modules/mihoyo/qr";
const taskUrl = "/api/tasks/mihoyo.game_checkin/run";
const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium", hourCycle: "h23",
});
const statusLabels = { success: "成功", failed: "失败", skipped: "跳过", running: "运行中" };
const accounts = byId("account-list");
const history = byId("run-list");
const loginDialog = byId("login-dialog");
const loginStatus = byId("login-status");
const cookieInput = byId("cookie-value");
const qrImage = byId("qr-image");
const pending = new Set();
const roleMessages = new Map();
let credentials = [];
let profiles = [];
let running = false;
let login = null;
let loadingHistory = false;

function node(tag, value = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = value;
  element.className = className;
  return element;
}

function button(label, action, disabled = false) {
  const element = node("button", label);
  element.type = "button";
  element.disabled = disabled;
  element.addEventListener("click", action);
  return element;
}

function notice(element, message, error = false) {
  element.textContent = message;
  element.classList.toggle("error", error);
}

function empty(title, detail = "") {
  const element = node("div", "", "empty");
  element.append(node("p", title));
  if (detail) element.append(node("p", detail, "muted"));
  return element;
}

async function api(path, method = "GET", data) {
  const options = { method, cache: "no-store", credentials: "same-origin" };
  if (data !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options).catch(() => {
    throw new Error("无法连接管理台，请确认本地服务仍在运行");
  });
  const result = await response.json().catch(() => null);
  if (!response.ok || result === null) {
    const error = new Error(result?.detail || "服务暂时无法处理请求，请稍后重试");
    error.status = response.status;
    throw error;
  }
  return result;
}

function stateLabel(status) {
  return node("span", statusLabels[status] || "未知", `status ${status}`);
}

function renderAccounts() {
  byId("account-count").textContent = `${credentials.length} 个账号 · ${profiles.length} 个游戏角色`;
  byId("run-all").disabled = !credentials.length || running || pending.size > 0;
  byId("add-account").disabled = running || pending.size > 0;
  accounts.replaceChildren();
  if (!credentials.length) {
    const placeholder = empty("还没有添加米游社账号", "添加后即可查询绑定的游戏角色并运行签到。");
    placeholder.classList.add("panel");
    accounts.append(placeholder);
    return;
  }
  for (const credential of credentials) {
    const id = credential.credential_id;
    const roles = profiles.filter((role) => role.credential_id === id);
    const card = node("article", "", "account-card");
    const heading = node("div", "", "card-heading");
    const identity = node("div");
    identity.append(node("h3", credential.name), node("p", `${roles.length} 个游戏角色`, "muted"));
    const actions = node("div", "", "actions");
    const busy = running || pending.size > 0;
    actions.append(
      button("更新登录", () => openLogin(credential), busy),
      button(pending.has(id) ? "查询中…" : "刷新角色", () => syncAccount(id), busy),
      button("签到此账号", () => runCheckin(id), busy),
    );
    heading.append(identity, actions);
    card.append(heading);
    if (roleMessages.has(id)) {
      const { message, error } = roleMessages.get(id);
      card.append(node("p", message, `no-roles ${error ? "status failed" : "muted"}`));
    } else if (!roles.length) {
      card.append(node("p", "点击「刷新角色」查询已绑定的游戏。", "muted no-roles"));
    }
    if (roles.length) {
      const list = node("ul", "", "role-list");
      for (const role of roles) {
        const row = node("li", "", "role");
        const { game_name: game, region, region_name: regionName } = role.metadata || {};
        row.append(node("strong", game || "游戏角色"), node("div", role.name));
        const location = node("div", "", "muted");
        if (regionName || region) location.append(document.createTextNode(`${regionName || region} · `));
        location.append(node("span", `UID ${role.external_uid}`, "uid"));
        row.append(location);
        list.append(row);
      }
      card.append(list);
    }
    accounts.append(card);
  }
}

async function loadAccounts() {
  accounts.setAttribute("aria-busy", "true");
  try {
    const [saved, roles] = await Promise.all([api("/api/credentials"), api("/api/accounts?module_id=mihoyo")]);
    credentials = saved.filter((credential) => credential.module_id === "mihoyo");
    profiles = roles;
    renderAccounts();
  } finally {
    accounts.setAttribute("aria-busy", "false");
  }
}

async function syncAccount(id, justSaved = false) {
  pending.add(id);
  roleMessages.delete(id);
  renderAccounts();
  const area = byId("account-status");
  notice(area, justSaved ? "登录已保存，正在查找游戏角色…" : "正在查询游戏角色…");
  try {
    const { role_count: count, warning } = await api(`/api/credentials/${encodeURIComponent(id)}/sync`, "POST");
    if (warning) roleMessages.set(id, { message: warning, error: true });
    else if (!count) roleMessages.set(id, { message: "没有找到绑定的游戏角色。" });
    notice(area, warning || (count ? `已找到 ${count} 个游戏角色。` : "角色查询已完成。"), Boolean(warning));
  } catch (error) {
    roleMessages.set(id, { message: error.message, error: true });
    notice(area, justSaved ? `登录已保存。${error.message}` : error.message, true);
  } finally {
    try {
      await loadAccounts();
    } catch (error) {
      notice(area, error.message, true);
    } finally {
      pending.delete(id);
      renderAccounts();
    }
  }
}

function itemList(items) {
  const list = node("ul", "", "item-list");
  for (const item of items) {
    const row = node("li");
    row.append(stateLabel(item.status), document.createTextNode(` · ${item.game || "签到"}`));
    if (item.role_uid) row.append(document.createTextNode(` · UID ${item.role_uid}`));
    row.append(node("p", [item.message, item.reward].filter(Boolean).join(" · "), "muted"));
    list.append(row);
  }
  return list;
}

async function runCheckin(id) {
  if (running || pending.size) return;
  running = true;
  renderAccounts();
  const area = byId("account-status");
  const resultPanel = byId("run-result");
  resultPanel.hidden = true;
  notice(area, "正在查找角色并签到，请稍候…");
  try {
    const query = id ? `?credential_id=${encodeURIComponent(id)}` : "";
    const report = await api(`${taskUrl}${query}`, "POST");
    notice(area, report.status === "failed" ? "签到完成，部分操作失败。" : "签到任务已结束。", report.status === "failed");
    resultPanel.replaceChildren(stateLabel(report.status), node("p", report.message));
    if (report.items.length) resultPanel.append(itemList(report.items));
    resultPanel.hidden = false;
    await Promise.all([loadAccounts(), loadHistory()]);
  } catch (error) {
    notice(area, error.message, true);
  } finally {
    running = false;
    renderAccounts();
  }
}

async function showRun(runId) {
  const dialog = byId("run-dialog");
  const detail = byId("run-detail");
  detail.replaceChildren(node("p", "正在读取签到详情…", "muted"));
  dialog.showModal();
  const request = Symbol();
  dialog.request = request;
  try {
    const run = await api(`/api/runs/${encodeURIComponent(runId)}`);
    if (dialog.request !== request) return;
    detail.replaceChildren(stateLabel(run.status), node("p", run.summary));
    if (run.items.length) detail.append(itemList(run.items));
  } catch (error) {
    if (dialog.request === request) detail.replaceChildren(node("p", error.message, "status failed"));
  }
}

async function loadHistory() {
  if (loadingHistory) return;
  loadingHistory = true;
  byId("refresh-history").disabled = true;
  history.setAttribute("aria-busy", "true");
  try {
    const runs = await api("/api/runs");
    history.replaceChildren();
    if (!runs.length) history.append(empty("暂无运行记录"));
    for (const run of runs) {
      const row = node("div", "", "history-row");
      const body = node("div", "", "history-row-body");
      const time = node("time", dateFormat.format(new Date(run.started_at)), "muted");
      time.dateTime = run.started_at;
      body.append(stateLabel(run.status), document.createTextNode(" · "), time);
      body.append(node("p", run.summary || (run.task_id === "mihoyo.game_checkin" ? "米游社游戏签到" : run.task_id)));
      row.append(body, button("查看详情", () => showRun(run.run_id)));
      history.append(row);
    }
  } catch (error) {
    history.replaceChildren(empty("运行记录读取失败", error.message));
  } finally {
    history.setAttribute("aria-busy", "false");
    byId("refresh-history").disabled = false;
    loadingHistory = false;
  }
}

function cancelQr(sessionId) {
  if (sessionId) void api(`${qrUrl}/${encodeURIComponent(sessionId)}/cancel`, "POST").catch(() => {});
}

function clearQr() {
  const qr = login?.qr;
  if (qr) {
    login.qr = null;
    clearTimeout(qr.timer);
    cancelQr(qr.id);
  }
  qrImage.hidden = true;
  qrImage.removeAttribute("src");
  byId("qr-help").hidden = false;
  byId("account-name").disabled = false;
  byId("make-qr").disabled = false;
  byId("make-qr").textContent = "生成二维码";
  byId("make-qr").classList.add("primary");
}

function setMode(mode) {
  if (login.saving) return;
  clearQr();
  cookieInput.value = "";
  const qrMode = mode === "qr";
  byId("qr-panel").hidden = !qrMode;
  byId("cookie-panel").hidden = qrMode;
  byId("qr-mode").setAttribute("aria-pressed", String(qrMode));
  byId("cookie-mode").setAttribute("aria-pressed", String(!qrMode));
  notice(loginStatus, "");
}

function openLogin(credential = null) {
  login = { credential, qr: null, saving: false };
  byId("login-title").textContent = credential ? `更新登录 · ${credential.name}` : "添加米游社账号";
  byId("account-name").value = "";
  byId("account-name").hidden = Boolean(credential);
  byId("name-field").hidden = Boolean(credential);
  setMode("qr");
  loginDialog.showModal();
}

function closeLogin() {
  if (!login || login.saving) return;
  clearQr();
  cookieInput.value = "";
  login = null;
  loginDialog.close();
}

async function pollQr(qr) {
  try {
    const result = await api(`${qrUrl}/${encodeURIComponent(qr.id)}`);
    if (login?.qr !== qr) {
      if (result.credential_id) await loadAccounts();
      return;
    }
    if (result.status === "Confirmed" && result.credential_id) {
      login.qr = null;
      closeLogin();
      await syncAccount(result.credential_id, true);
      return;
    }
    if (!["Created", "Scanned"].includes(result.status)) throw new Error(result.message);
    notice(loginStatus, result.message);
    qr.timer = setTimeout(() => pollQr(qr), 2000);
  } catch (error) {
    if (login?.qr !== qr) return;
    clearQr();
    notice(loginStatus, error.message, true);
  }
}

async function generateQr() {
  clearQr();
  const qr = { id: "", timer: null };
  login.qr = qr;
  byId("account-name").disabled = true;
  byId("make-qr").disabled = true;
  notice(loginStatus, "正在生成登录二维码…");
  try {
    const result = await api(`${qrUrl}/start`, "POST", {
      name: byId("account-name").value.trim(), credential_id: login.credential?.credential_id || "",
    });
    qr.id = result.session_id;
    if (login?.qr !== qr) {
      cancelQr(qr.id);
      return;
    }
    qrImage.src = `data:image/png;base64,${result.qr_png_base64}`;
    qrImage.hidden = false;
    byId("qr-help").hidden = true;
    byId("make-qr").textContent = "重新生成";
    byId("make-qr").disabled = false;
    byId("make-qr").classList.remove("primary");
    notice(loginStatus, result.message);
    qr.timer = setTimeout(() => pollQr(qr), 2000);
  } catch (error) {
    if (login?.qr !== qr) return;
    clearQr();
    notice(loginStatus, error.message, true);
  }
}

async function saveCookie(event) {
  event.preventDefault();
  if (login.saving) return;
  const id = login.credential?.credential_id;
  const route = id ? `${credentialUrl}/${encodeURIComponent(id)}` : credentialUrl;
  const controls = ["save-cookie", "close-login", "qr-mode", "cookie-mode", "account-name", "cookie-value"];
  login.saving = true;
  controls.forEach((key) => { byId(key).disabled = true; });
  notice(loginStatus, "正在保存登录…");
  let result;
  try {
    result = await api(route, id ? "PUT" : "POST", {
      name: byId("account-name").value.trim() || "米游社账号", cookie: cookieInput.value,
    });
  } catch (error) {
    notice(loginStatus, error.message, true);
  } finally {
    login.saving = false;
    controls.forEach((key) => { byId(key).disabled = false; });
  }
  if (result) {
    closeLogin();
    await syncAccount(result.credential_id, true);
  }
}

byId("add-account").addEventListener("click", () => openLogin());
byId("run-all").addEventListener("click", () => runCheckin());
byId("refresh-history").addEventListener("click", loadHistory);
byId("close-login").addEventListener("click", closeLogin);
byId("qr-mode").addEventListener("click", () => setMode("qr"));
byId("cookie-mode").addEventListener("click", () => setMode("cookie"));
byId("make-qr").addEventListener("click", generateQr);
byId("cookie-panel").addEventListener("submit", saveCookie);
loginDialog.addEventListener("cancel", (event) => { event.preventDefault(); closeLogin(); });

loadAccounts().catch((error) => {
  byId("account-count").textContent = "账号读取失败";
  notice(byId("account-status"), error.message, true);
});
void loadHistory();
