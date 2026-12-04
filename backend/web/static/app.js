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
    const result = await api(`${qrUrl}/${encodeURIComponent(qr.id)}`, "POST");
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

let platformUser = null;
let registration = false;
const inviteStatuses = { pending: "待使用", used: "已使用", expired: "已过期", revoked: "已撤销" };

function setAuthMode(register) {
  registration = register;
  byId("auth-title").textContent = register ? "接受邀请" : "登录签到台";
  byId("auth-submit").textContent = register ? "注册并登录" : "登录";
  byId("auth-switch").textContent = register ? "已有账号，去登录" : "使用邀请码注册";
  byId("invite-label").hidden = !register;
  byId("invite-code").hidden = !register;
  byId("invite-code").required = register;
  byId("password-hint").hidden = !register;
  byId("platform-password").autocomplete = register ? "new-password" : "current-password";
  byId("platform-password").minLength = register ? 12 : 0;
  notice(byId("auth-status"), "");
}

function showWorkspace() {
  const admin = platformUser?.role === "admin";
  const viewingAdmin = admin && location.hash === "#admin";
  byId("platform-auth").hidden = true;
  byId("workspace").hidden = viewingAdmin;
  byId("workspace-nav").hidden = false;
  byId("sign-out").hidden = !platformUser;
  byId("admin-link").hidden = !admin;
  byId("admin").hidden = !viewingAdmin;
  if (viewingAdmin) {
    void refreshAdmin();
    return;
  }
  loadAccounts().catch(error => {
    byId("account-count").textContent = "账号读取失败";
    notice(byId("account-status"), error.message, true);
  });
  void loadHistory();
}

function clearInviteLink() {
  const parameters = new URLSearchParams(location.hash.slice(1));
  const code = parameters.get("invite");
  if (code) window.history.replaceState(null, "", location.pathname);
  return code;
}

async function initializePlatform() {
  const code = clearInviteLink();
  try {
    const mode = await api("/api/platform");
    if (mode.login_required) {
      try {
        platformUser = await api("/api/auth/me");
      } catch (error) {
        if (error.status !== 401) throw error;
        byId("platform-auth").hidden = false;
        setAuthMode(Boolean(code));
        byId("invite-code").value = code || "";
        return;
      }
    }
    showWorkspace();
  } catch (error) {
    notice(byId("platform-status"), error.message, true);
    return;
  } finally {
    if (!byId("platform-status").classList.contains("error")) notice(byId("platform-status"), "");
  }
}

function adminDialog(title, ...content) {
  byId("admin-dialog-title").textContent = title;
  byId("admin-dialog-body").replaceChildren(...content);
  if (!byId("admin-dialog").open) byId("admin-dialog").showModal();
}

function adminRow(title, detail, action) {
  const entry = node("div", "", "history-row");
  const information = node("div", "", "history-row-body");
  information.append(node("strong", title), node("p", detail, "muted"));
  entry.append(information);
  if (action) entry.append(action);
  return entry;
}

async function inspectPlatformUser(id) {
  try {
    const data = await api(`/api/admin/users/${encodeURIComponent(id)}`);
    const bindings = data.bindings.map(binding => adminRow(binding.name, binding.module_id));
    const roles = data.accounts.map(account => adminRow(account.name,
      [account.metadata.game_name, account.metadata.region_name, account.external_uid].filter(Boolean).join(" · ")));
    const runs = data.runs.map(run => adminRow(run.task_id,
      [dateFormat.format(new Date(run.started_at)), statusLabels[run.status], run.summary].filter(Boolean).join(" · ")));
    adminDialog(data.user.username, node("p", data.user.id, "muted"),
      node("h3", "绑定账号"), ...(bindings.length ? bindings : [node("p", "暂无绑定", "muted")]),
      ...roles, node("h3", "最近运行"), ...(runs.length ? runs : [node("p", "暂无运行记录", "muted")]));
  } catch (error) {
    notice(byId("admin-status"), error.message, true);
  }
}

async function refreshAdmin() {
  try {
    const query = encodeURIComponent(byId("user-query").value);
    const [users, invites] = await Promise.all([api(`/api/admin/users?q=${query}`), api("/api/admin/invites")]);
    byId("admin-users").replaceChildren(...users.map(user => adminRow(user.username,
      `${user.binding_count} 个绑定 · ${user.id}`, button("查看资料", () => inspectPlatformUser(user.id)))));
    if (!users.length) byId("admin-users").append(node("p", "没有找到匹配的用户", "muted"));
    byId("admin-invites").replaceChildren(...invites.map(invite => adminRow(
      inviteStatuses[invite.status], invite.used_by || dateFormat.format(new Date(invite.expires_at * 1000)),
      invite.status === "pending" ? button("撤销", async () => {
        try {
          await api(`/api/admin/invites/${encodeURIComponent(invite.id)}`, "DELETE");
          await refreshAdmin();
        } catch (error) {
          notice(byId("admin-status"), error.message, true);
        }
      }) : null)));
    if (!invites.length) byId("admin-invites").append(node("p", "暂无邀请", "muted"));
  } catch (error) {
    notice(byId("admin-status"), error.message, true);
  }
}

function copyField(id, label, value) {
  const field = node("div");
  const caption = node("label", label);
  caption.htmlFor = id;
  const input = node("input");
  input.id = id;
  input.readOnly = true;
  input.value = value;
  const copy = button("复制", async () => {
    input.select();
    try {
      await navigator.clipboard.writeText(value);
      copy.textContent = "已复制";
    } catch {
      copy.textContent = "请复制选中文本";
    }
  });
  field.append(caption, input, copy);
  return field;
}

byId("platform-login").addEventListener("submit", async event => {
  event.preventDefault();
  const password = byId("platform-password");
  const data = { username: byId("platform-name").value, password: password.value };
  if (registration) data.code = byId("invite-code").value;
  byId("auth-submit").disabled = true;
  try {
    platformUser = await api(registration ? "/api/auth/register" : "/api/auth/login", "POST", data);
    byId("platform-login").reset();
    showWorkspace();
  } catch (error) {
    notice(byId("auth-status"), error.message, true);
  } finally {
    password.value = "";
    byId("auth-submit").disabled = false;
  }
});
byId("auth-switch").addEventListener("click", () => setAuthMode(!registration));
byId("sign-out").addEventListener("click", async () => {
  try {
    await api("/api/auth/logout", "POST");
    location.replace(location.pathname);
  } catch (error) {
    notice(byId("platform-status"), error.message, true);
  }
});
byId("user-search").addEventListener("submit", event => {
  event.preventDefault();
  void refreshAdmin();
});
byId("create-invite").addEventListener("click", async () => {
  byId("create-invite").disabled = true;
  try {
    const invite = await api("/api/admin/invites", "POST");
    const link = new URL(location.pathname, location.origin);
    link.hash = "invite=" + encodeURIComponent(invite.code);
    adminDialog("邀请用户", node("p", "24 小时有效，可注册一位用户。", "muted"),
      copyField("new-invite-link", "邀请链接", link.href),
      copyField("new-invite-code", "邀请码", invite.code));
    await refreshAdmin();
  } catch (error) {
    notice(byId("admin-status"), error.message, true);
  } finally {
    byId("create-invite").disabled = false;
  }
});
byId("admin-dialog").addEventListener("close", () => byId("admin-dialog-body").replaceChildren());
window.addEventListener("hashchange", () => {
  if (platformUser) {
    showWorkspace();
  } else if (!byId("platform-auth").hidden) {
    const code = clearInviteLink();
    if (code) {
      setAuthMode(true);
      byId("invite-code").value = code;
    }
  }
});
void initializePlatform();
