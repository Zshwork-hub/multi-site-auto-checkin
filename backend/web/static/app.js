"use strict";

const byId = (id) => document.getElementById(id);
let catalog = [];
const activeModule = () => catalog.find(module => module.module_id === byId("module-select").value);
const activeTask = () => activeModule()?.tasks.find(task => task.task_id === byId("task-select").value);
const moduleUrl = id => `/api/modules/${encodeURIComponent(id)}`;
const qrUrl = id => `${moduleUrl(id)}/qr`;
const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium", hourCycle: "h23",
});
const statusLabels = { pending: "待执行", paused: "已暂停", success: "成功", failed: "失败", skipped: "跳过", running: "运行中", interrupted: "运行中断", missed: "错过定时", partial: "部分完成" };
const adminViews = [...document.querySelectorAll("[data-admin-view]")];
const accounts = byId("account-list");
const history = byId("run-list");
const loginDialog = byId("login-dialog");
const loginStatus = byId("login-status");
const cookieInput = byId("cookie-value");
const qrImage = byId("qr-image");
const pending = new Set();
const roleMessages = new Map();
const runMessages = new Map();
const taskMessages = new Map();
let credentials = [];
let profiles = [];
let running = false;
let login = null;
let historyRequest = 0;
let historyOffset = 0;
let todayRuns = [];
let weekResults = {};
let todayRequest = 0;
let scheduledToday = {};
let schedulerEnabled = false;

const beijingClock = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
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
  const options = { method, cache: "no-store", credentials: "same-origin", signal: requests.signal };
  if (data !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options).catch(() => {
    throw new Error("暂时无法连接签到台，请检查网络后重试");
  });
  const result = await response.json().catch(() => null);
  if (!response.ok || result === null) {
    if (platformUser && response.headers.get("X-Checkin-Session") === "expired") expireSession();
    const error = new Error(result?.detail || "服务暂时无法处理请求，请稍后重试");
    error.status = response.status;
    if (response.status===429) error.retryAfter = Number(response.headers.get("Retry-After"));
    throw error;
  }
  return result;
}

function stateLabel(status) {
  return node("span", statusLabels[status] || "未知", `status ${status}`);
}

function chooseTasks(preferred) {
  const tasks = activeModule()?.tasks || [];
  const picker = byId("task-select");
  picker.replaceChildren(...tasks.map(task => new Option(task.name, task.task_id)));
  if (tasks.some(task => task.task_id === preferred)) picker.value = preferred;
  picker.hidden = tasks.length < 2;
  renderAccounts();
}

let catalogRequest = 0;
async function loadCatalog() {
  const seq = ++catalogRequest;
  let modules;
  if (platformUser) {
    modules = await api("/api/catalog");
  } else {
    const [items, tasks] = await Promise.all([api("/api/modules"), api("/api/tasks")]);
    modules = items.map(module => ({ ...module, tasks: tasks.filter(task => task.module_id === module.module_id)
      .map(task => ({ ...task, enabled: true })) }));
  }
  if (seq !== catalogRequest || requests.signal.aborted) return;
  catalog = modules;
  const moduleId = byId("module-select").value;
  const taskId = byId("task-select").value;
  const picker = byId("module-select");
  picker.replaceChildren(...catalog.map(module => new Option(module.display_name, module.module_id)));
  if (catalog.some(module => module.module_id === moduleId)) picker.value = moduleId;
  picker.hidden = catalog.length < 2;
  const historyTasks = byId("history-task");
  const historyTask = historyTasks.value;
  historyTasks.replaceChildren(new Option("全部任务", ""), ...catalog.flatMap(module =>
    module.tasks.map(task => new Option(task.name, task.task_id))));
  if ([...historyTasks.options].some(option => option.value === historyTask)) historyTasks.value = historyTask;
  chooseTasks(taskId);
  renderToday();
}

let todayReady = false;
let workspaceRequest = 0;

function openAccounts(module, task, bindingId) {
  changeAccountTask();
  byId("module-select").value = module.module_id;
  byId("account-search").value = "";
  accountToReveal = bindingId || "";
  chooseTasks(task.task_id);
  location.hash = "#accounts";
}

function openTodayTask(taskId) {
  selectedTask = taskId;
  location.hash = "#today";
}

function editBinding(credential) {
  if (revealRequired()) return;
  const name = Object.assign(node("input"), {value:credential.name, placeholder:credential.name,
    autocomplete:"off",maxLength:80});
  const enabled = Object.assign(node("input"), {type:"checkbox",checked:credential.enabled});
  const form = settingForm([settingField("账号备注（留空保留原备注）", name), settingField("启用账号", enabled)],
    "保存",async ()=>{
      const before = {name:credential.name,enabled:credential.enabled};
      const next = {name:name.value.trim() || credential.name,enabled:enabled.checked};
      const apply = (from,to)=>api("/api/credentials/"+encodeURIComponent(credential.credential_id),"PATCH",
        {...to,expected_name:from.name,expected_enabled:from.enabled});
      await apply(before,next);
      delete form.dataset.dirty;
      byId("admin-dialog").close();
      await loadAccounts();
      feedbackToast("已保存账号设置",async()=>{ await apply(next,before); await loadAccounts(); });
    });
  watchChanges(form,()=>name.value!==credential.name||enabled.checked!==credential.enabled,()=>{
    name.value=credential.name; enabled.checked=credential.enabled;
  });
  const unbind = actionButton("解绑账号",()=>{
    if (confirmLeavingSettings(byId("admin-dialog"))) unbindAccount(credential);
  },"danger-link");
  adminDialog("账号设置",form,unbind);
}

function unbindAccount(credential) {
  const confirm = button("解绑账号", async () => {
    confirm.disabled = true;
    try {
      await api(`/api/credentials/${encodeURIComponent(credential.credential_id)}`, "DELETE");
      byId("admin-dialog").close();
      await loadAccounts();
      notice(byId("account-status"), "已解绑");
    } catch (error) {
      notice(byId("account-status"), error.message, true);
      byId("admin-dialog").close();
    }
  });
  adminDialog(`解绑 ${credential.name}`, node("p", "解绑会删除保存的登录凭据，历史记录仍可查看。"), confirm);
}

let accountToReveal = "";
let accountsRequest = 0;

async function loadAccounts() {
  const seq = ++accountsRequest;
  accounts.setAttribute("aria-busy","true");
  try {
    const [saved,roles] = await Promise.all([api("/api/credentials"),api("/api/accounts")]);
    if (seq !== accountsRequest || (platformRequiresLogin && !platformUser)) return;
    credentials = saved;
    profiles = roles;
    populateAccountFilter();
    renderIdentity();
    renderAccounts();
    renderToday();
  } finally {
    if (seq === accountsRequest) accounts.setAttribute("aria-busy", "false");
  }
}

async function syncAccount(id, justSaved = false) {
  if (pending.has(id)) return;
  pending.add(id);
  roleMessages.delete(id);
  renderAccounts();
  const area = byId("account-status");
  runMessages.delete(id);
  if (justSaved) {
    byId("account-search").value = "";
    accountToReveal = id;
    notice(area,"登录已保存，正在确认绑定…");
  }
  let revealRolesFor;
  try {
    const { role_count: count, warning } = await api(`/api/credentials/${encodeURIComponent(id)}/sync`, "POST");
    if (warning) roleMessages.set(id, { message: warning, error: true });
    else if (!count) roleMessages.set(id, { message: "没有找到可执行的账号或角色。" });
    else if (!justSaved) roleMessages.set(id, { message: `已更新，共 ${count} 个游戏角色。` });
    if (justSaved && count && !warning) refreshedLogins.add(id);
    if (!justSaved) revealRolesFor = id;
    if (justSaved) notice(area,warning || "绑定查询已完成。",Boolean(warning));
  } catch (error) {
    roleMessages.set(id, { message: error.message, error: true });
    if (justSaved) notice(area,"登录已保存。" + error.message,true);
  } finally {
    try {
      await loadAccounts();
    } catch (error) {
      if (revealRolesFor) {
        roleMessages.set(id, { message: "查询已完成，列表加载失败，请重试。", error: true });
        revealRolesFor = undefined;
      }
      notice(area, error.message, true);
    } finally {
      pending.delete(id);
      if (justSaved && !byId("today").hidden) {
        void showWelcome();
        feedbackToast(resultText(area.textContent,"登录信息已保存，请核对角色"));
      }
      renderAccounts(revealRolesFor);
      renderToday();
    }
  }
}

function itemList(items) {
  const list = node("ul", "", "item-list");
  for (const item of items) {
    const row = node("li");
    row.append(stateLabel(item.status), document.createTextNode(` · ${item.game || "签到"}`));
    if (!privateView && item.role_uid) row.append(document.createTextNode(` · UID ${item.role_uid}`));
    row.append(node("p", privateView ? resultText(item.message, statusLabels[item.status]) : [item.message, item.reward].filter(Boolean).join(" · "), "muted"));
    list.append(row);
  }
  return list;
}

function renderRunFeedback(panel, result) {
  const successes = result.items?.filter(item => item.status === "success").length || 0;
  panel.replaceChildren(node("div", "", "result-heading"));
  const heading = panel.firstElementChild;
  if (result.status) heading.append(stateLabel(result.status));
  heading.append(node("strong", result.status === "failed" && successes ? `部分完成 · ${successes} 项成功` : resultText(result.message,statusLabels[result.status])));
  if (result.status === "failed" && successes) panel.append(node("p", resultText(result.message), "history-error"));
  if (result.items?.length) {
    const details = node("details");
    details.append(node("summary", "查看明细"), itemList(result.items));
    panel.append(details);
  }
  panel.hidden = false;
}

async function runCheckin(id) {
  const task = activeTask();
  if (!task || running || pending.size) return;
  running = true;
  taskMessages.delete(task.task_id);
  if (id) { roleMessages.delete(id); refreshedLogins.delete(id); }
  else { roleMessages.clear(); runMessages.clear(); refreshedLogins.clear(); }
  const area = byId("account-status");
  const resultPanel = byId("run-result");
  const show = result => {
    if (id) {
      runMessages.set(id, result);
      renderAccounts();
    } else renderRunFeedback(resultPanel, result);
  };
  renderAccounts();
  notice(area, "");
  show({ status: "running", message: "正在查找角色并签到…" });
  try {
    const query = id ? `?credential_id=${encodeURIComponent(id)}` : "";
    const report = await api(`/api/tasks/${encodeURIComponent(task.task_id)}/run${query}`, "POST");
    if (platformRequiresLogin && !platformUser) return;
    show(report);
    await Promise.allSettled([loadAccounts(), loadToday()]);
  } catch (error) {
    if (!platformRequiresLogin || platformUser) show({ status: "failed", message: error.message });
  } finally {
    running = false;
    renderAccounts();
    renderToday();
  }
}

async function showRun(runId, userId) {
  const dialog = byId("run-dialog");
  const detail = byId("run-detail");
  detail.replaceChildren(node("p", "正在读取签到详情…", "muted"));
  dialog.showModal();
  const request = Symbol();
  dialog.request = request;
  dialog.querySelector(".dialog-body").scrollTop = 0;
  try {
    const response = await api(userId
      ? `/api/admin/users/${encodeURIComponent(userId)}/runs/${encodeURIComponent(runId)}`
      : `/api/runs/${encodeURIComponent(runId)}`);
    const run = response.run ? { ...response.run, items: response.items } : response;
    if (dialog.request !== request) return;
    const summary = node("div", "", "result-heading");
    if (run.items.length !== 1 || run.items[0].status !== run.status) summary.append(stateLabel(run.status));
    if (run.summary && !run.items.some(item => item.message === run.summary)) summary.append(node("p", resultText(run.summary)));
    const meta = [privateView ? "" : run.credential_name, dateFormat.format(new Date(run.started_at))].filter(Boolean).join(" · ");
    detail.replaceChildren(node("p", meta, "muted"));
    if (summary.childElementCount) detail.append(summary);
    if (run.items.length) detail.append(itemList(run.items));
    if (userId && ["failed","interrupted"].includes(run.status)) {
      detail.append(node("p","请由账号本人在「今日」查看任务，按提示更新登录或补签。","muted"));
    }
  } catch (error) {
    if (dialog.request === request) detail.replaceChildren(node("p", error.message, "status failed"));
  }
}

async function loadToday(request = workspaceRequest) {
  if (!platformUser) return;
  const seq = ++todayRequest;
  const [runs, scheduled, week] = await Promise.all([
    api("/api/runs?today=true"), api("/api/personal/scheduled-today"), api("/api/activity/week").catch(()=>null)
  ]);
  if (seq !== todayRequest || request !== workspaceRequest || !platformUser) return;
  weekResults = week;
  todayRuns = runs;
  scheduledToday = scheduled;
  todayReady = true;
  loadedDay = beijingDay();
  lastUpdate = Date.now();
  byId("today-updated").textContent = "上次更新 " + beijingClock.format(new Date(lastUpdate)) + " · 北京时间";
  if (!byId("today").hidden) void showWelcome();
  notice(byId("today-status"), "");
  renderToday();
  renderAccounts();
}

function scheduleIssueRow(issue, personal=false) {
  const module = catalog.find(m=>m.tasks.some(t=>t.task_id===issue.task_id));
  const task = module?.tasks.find(t=>t.task_id===issue.task_id);
  const scheduled = new Date(issue.planned_at);
  const detail = [dateFormat.format(scheduled),statusLabels[issue.status],
    issue.notification_status !== "failed" ? "" : ["retry","sending"].includes(issue.delivery_state)
      ? "微信通知自动重试中" : "微信通知发送失败"].filter(Boolean).join(" · ");
  const entry = adminRow(task?.name || issue.task_id, detail);
  if (issue.status==="missed") {
    const current = personal===true && task?.enabled && module?.audience!=="paused" && beijingDay(scheduled)===beijingDay();
    const action = task?.supports_makeup ? "补签" : "运行此账号";
    const note = current ? "已过自动补跑时间，请先核对站点。\n仍未完成时，选好账号点「"+action+"」。"
      : "已过自动补跑时间，请结合当日手动记录核对结果。";
    entry.querySelector(".history-row-body").append(node("p",note,"schedule-advice"));
    if (current) {
      const jump = actionButton("选择账号补跑",()=>openAccounts(module,task),"subtle-button");
      jump.append(icon("right"));
      entry.append(jump);
    }
  }
  return entry;
}

let recentIssues = [];
let issueRequest = 0;
function renderScheduleIssues() {
  const details = byId("personal-schedule-issues");
  const task = byId("history-task").value;
  const day = byId("history-date").value;
  // 定时记录按用户和任务产生，无法归属单一绑定账号。
  const matches = byId("history-account").value ? [] : recentIssues.filter(issue =>
    (!task || issue.task_id === task) && (!day || day === beijingDay(new Date(issue.planned_at))));
  byId("personal-schedule-issue-list").replaceChildren(...matches.map(row=>scheduleIssueRow(row,true)));
  details.hidden = !matches.length;
  const noBatches = !visibleRuns.length && matches.length>0;
  const placeholder = history.querySelector(".no-batches");
  if (placeholder) placeholder.hidden = noBatches;
  details.open = noBatches || Boolean(day && task && matches.length);
  const onlyMissed = noBatches && matches.every(row=>row.status==="missed") && !byId("history-failed").checked;
  details.firstElementChild.textContent = (onlyMissed ? "定时未执行" : "定时与通知异常历史")+"（"+matches.length+"）";
}

async function loadScheduleIssues() {
  const request = ++issueRequest;
  recentIssues = [];
  renderScheduleIssues();
  if (!platformUser) return;
  const issues = await api("/api/personal/schedule-issues");
  if (!platformUser || request !== issueRequest) return;
  recentIssues = issues;
  renderScheduleIssues();
}

let visibleRuns = [];


function cancelQr(qr) {
  if (qr.id) void api(`${qrUrl(qr.module)}/${encodeURIComponent(qr.id)}/cancel`, "POST").catch(() => {});
}

function clearQr() {
  const qr = login?.qr;
  if (qr) {
    login.qr = null;
    clearTimeout(qr.timer);
    cancelQr(qr);
  }
  qrImage.hidden = true;
  qrImage.removeAttribute("src");
  byId("qr-help").hidden = false;
  byId("account-name").disabled = false;
  byId("make-qr").disabled = false;
  byId("make-qr").textContent = "生成二维码";
  byId("make-qr").classList.add("primary");
}

const webLoginUrl = `${moduleUrl("mihoyo")}/web-login`;
const verificationFrame = byId("mihoyo-verification-frame");
const bindingModes = ["qr", "cookie", "sms", "mihoyo-password", "password"];

function clearWebLogin() {
  hidePasswords(loginDialog);
  clearTimeout(login.smsTimer);
  byId("code-hint").textContent = "";
  byId("mihoyo-code").removeAttribute("aria-invalid");
  byId("send-mihoyo-code").disabled = false;
  if (login.webSession) {
    api(`${webLoginUrl}/${encodeURIComponent(login.webSession)}/cancel`, "POST").catch(() => {});
  }
  login.webSession = "";
  login.challenge = null;
  byId("mihoyo-verification").hidden = true;
  byId("binding-options").hidden = false;
  verificationFrame.removeAttribute("src");
  byId("mihoyo-code-field").hidden = true;
  byId("mihoyo-code").disabled = true;
  byId("mihoyo-mobile").readOnly = false;
  byId("send-mihoyo-code").textContent = "发送验证码";
  byId("sms-panel").reset();
  byId("mihoyo-password-panel").reset();
}

function setMode(mode) {
  if (login.saving) return;
  clearQr();
  clearWebLogin();
  cookieInput.value = "";
  login.mode = mode;
  if (mode === "sms") updateResend();
  bindingModes.forEach((key) => {
    byId(`${key}-panel`).hidden = mode !== key;
    byId(`${key}-mode`)?.setAttribute("aria-pressed", String(mode === key));
  });
  notice(loginStatus, "");
}

function openLogin(credential = null, module = activeModule()) {
  if (!module || revealRequired()) return;
  login = { credential, module, qr: null, saving: false };
  byId("login-title").textContent = credential ? `更新登录 · ${credential.name}` : `绑定${module.display_name}账号`;
  byId("account-name").value = "";
  byId("account-name").hidden = Boolean(credential);
  byId("name-field").hidden = Boolean(credential);
  byId("password-panel").reset();
  const mode = credential?.credential_type === "password" || !module.credential_types.includes("manual_cookie")
    ? "password" : module.qr_login ? "qr" : "cookie";
  byId("qr-mode").hidden = mode === "password" || !module.qr_login;
  byId("cookie-mode").hidden = mode === "password";
  byId("sms-mode").hidden = !module.web_login;
  byId("mihoyo-password-mode").hidden = !module.web_login;
  loginDialog.querySelector(".dialog-body").scrollTop = 0;
  setMode(mode);
  loginDialog.showModal();
}

function closeLogin() {
  if (!login || login.saving) return;
  clearQr();
  clearWebLogin();
  cookieInput.value = "";
  byId("password-panel").reset();
  byId("account-name").value = "";
  login = null;
  loginDialog.close();
}

async function pollQr(qr) {
  try {
    const result = await api(`${qrUrl(qr.module)}/${encodeURIComponent(qr.id)}`, "POST");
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
  const qr = { id: "", timer: null, module: login.module.module_id };
  login.qr = qr;
  byId("account-name").disabled = true;
  byId("make-qr").disabled = true;
  notice(loginStatus, "正在生成登录二维码…");
  try {
    const result = await api(`${qrUrl(qr.module)}/start`, "POST", {
      name: byId("account-name").value.trim(), credential_id: login.credential?.credential_id || "",
    });
    qr.id = result.session_id;
    if (login?.qr !== qr) {
      cancelQr(qr);
      return;
    }
    qrImage.src = `data:image/png;base64,${result.qr_png_base64}`;
    qrImage.hidden = false;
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

async function saveBinding(event) {
  event.preventDefault();
  if (login.saving) return;
  const id = login.credential?.credential_id;
  const credentialUrl = `${moduleUrl(login.module.module_id)}/credentials`;
  const route = id ? `${credentialUrl}/${encodeURIComponent(id)}` : credentialUrl;
  const controls = ["save-cookie", "save-password", "close-login", "qr-mode", "cookie-mode", "sms-mode", "mihoyo-password-mode", "account-name",
    "cookie-value", "site-email", "site-password"];
  const data = { name: byId("account-name").value.trim() };
  if (event.currentTarget.id === "password-panel") {
    data.email = byId("site-email").value;
    data.password = byId("site-password").value;
  } else {
    data.cookie = cookieInput.value;
  }
  const currentLogin = login;
  currentLogin.saving = true;
  controls.forEach((key) => { byId(key).disabled = true; });
  notice(loginStatus, "正在保存登录…");
  let result;
  try {
    result = await api(route, id ? "PUT" : "POST", data);
  } catch (error) {
    notice(loginStatus, error.message, true);
  } finally {
    currentLogin.saving = false;
    controls.forEach((key) => { byId(key).disabled = false; });
  }
  if (result && login === currentLogin) {
    closeLogin();
    await syncAccount(result.credential_id, true);
  }
}

async function submitMiHoYoLogin({ restart = false, verification = null } = {}) {
  if (!login || login.saving) return;
  const sms = login.mode === "sms";
  const account = byId(sms ? "mihoyo-mobile" : "mihoyo-username");
  if (!account.reportValidity()) return;
  const password = byId("mihoyo-password");
  if (!sms && !password.reportValidity()) return;
  hidePasswords(loginDialog);
  if (sms && !verification && (restart || !login.webSession) && byId("send-mihoyo-code").disabled) return;
  const session = restart ? "" : login.webSession;
  const code = byId("mihoyo-code");
  if (session && sms && !verification && !code.reportValidity()) return;
  const controls = loginDialog.querySelectorAll("button, input");
  const disabled = Array.from(controls, (control) => control.disabled);
  const currentLogin = login;
  currentLogin.saving = true;
  controls.forEach((control) => { control.disabled = true; });
  notice(loginStatus, sms && (!session || verification) ? "正在请求短信验证码…" : "正在验证登录…");
  let result;
  let errorStatus;
  try {
    result = await api(session ? `${webLoginUrl}/${encodeURIComponent(session)}` : webLoginUrl, "POST", session ? {
      password: sms ? "" : password.value,
      code: sms && !verification ? code.value : "",
      verification,
    } : {
      method: sms ? "sms" : "password",
      account: account.value.trim(),
      password: sms ? "" : password.value,
      name: byId("account-name").value.trim(),
      credential_id: login.credential?.credential_id || "",
    });
  } catch (error) {
    errorStatus = error.status;
    notice(loginStatus, error.message, true);
  } finally {
    currentLogin.saving = false;
    controls.forEach((control, index) => { control.disabled = disabled[index]; });
  }
  if (login !== currentLogin) return;
  if (!result) {
    if (!sms || verification || [404, 409, 410].includes(errorStatus)) {
      clearWebLogin();
      byId(`${login.mode}-panel`).hidden = false;
    } else {
      code.value = "";
      updateResend();
    }
    return;
  }
  if (sms && !session) {
    login.sentTo = account.value.trim().replace(/^\+86\s*/, "");
    login.retryAt = Date.now() + 60000;
  }
  if (result.status === "confirmed") {
    login.webSession = "";
    closeLogin();
    await syncAccount(result.credential_id, true);
    return;
  }
  login.webSession = result.session_id;
  if (result.status === "verification") {
    login.challenge = result.challenge;
    byId(`${login.mode}-panel`).hidden = true;
    byId("mihoyo-verification").hidden = false;
    byId("binding-options").hidden = true;
    verificationFrame.src = "/mihoyo-verification";
    notice(loginStatus, "正在加载安全验证…");
    byId("cancel-mihoyo-verification").focus();
    return;
  }
  login.challenge = null;
  byId("mihoyo-verification").hidden = true;
  byId("binding-options").hidden = false;
  verificationFrame.removeAttribute("src");
  byId("sms-panel").hidden = false;
  byId("mihoyo-code-field").hidden = false;
  code.disabled = false;
  byId("mihoyo-mobile").readOnly = true;
  updateResend();
  code.value = "";
  code.focus();
  notice(loginStatus, "验证码已发送，请查看手机短信。");
}

verificationFrame.addEventListener("load", () => {
  if (login?.challenge) {
    verificationFrame.contentWindow.postMessage({ type: "mihoyo-challenge", challenge: login.challenge }, "*");
  }
});
window.addEventListener("message", (event) => {
  if (!login?.challenge || event.source !== verificationFrame.contentWindow || event.origin !== "null") return;
  if (event.data?.type === "mihoyo-verification-complete" && event.data.details?.result) {
    notice(loginStatus, "验证完成，正在向米游社提交…");
    submitMiHoYoLogin({ verification: event.data.details.result });
  } else if (event.data?.type === "mihoyo-verification-error") {
    const details = event.data.details || {};
    const message = details.kind === "csp"
      ? `安全验证资源加载受限（${details.host || "Geetest"}）。可返回重试或使用扫码登录。`
      : details.kind === "empty-result"
        ? "图形验证没有返回有效结果，请重新打开并完成验证。"
      : details.kind === "script"
        ? "验证脚本无法从 Geetest 加载，请检查当前网络、浏览器扩展和本机安全软件。"
        : details.kind === "timeout"
          ? "Geetest 没有在 15 秒内完成初始化。请检查网络是否能访问 Geetest 服务，再重试。"
        : `Geetest 初始化失败${details.code ? `（错误码 ${details.code}）` : ""}，请取消后重试。`;
    notice(loginStatus, message, true);
  } else if (event.data?.type === "mihoyo-verification-ready") {
    notice(loginStatus, "请点击「打开安全验证」并完成图形验证。");
  }
});

byId("add-account").addEventListener("click", () => openLogin());
byId("run-all").addEventListener("click", () => runCheckin());
byId("refresh-history").addEventListener("click", () => {
  if (!byId("push-log").hidden) return useHistory(true);
  void loadHistory();
  void loadScheduleIssues().catch(error => notice(byId("history-status"), error.message, true));
});
byId("history-more").addEventListener("click", () => void loadHistory(true));
byId("history-date").addEventListener("change", () => void loadHistory(false,true));
byId("clear-filters").onclick = () => openHistory();
byId("history-account").addEventListener("change", () => void loadHistory(false,true));
byId("history-task").addEventListener("change", () => void loadHistory(false,true));
byId("history-failed").addEventListener("change", () => void loadHistory(false,true));
byId("close-login").addEventListener("click", closeLogin);
byId("qr-mode").addEventListener("click", () => setMode("qr"));
byId("cookie-mode").addEventListener("click", () => setMode("cookie"));
byId("sms-mode").addEventListener("click", () => setMode("sms"));
byId("mihoyo-password-mode").addEventListener("click", () => setMode("mihoyo-password"));
byId("send-mihoyo-code").addEventListener("click", () => submitMiHoYoLogin({ restart: true }));
byId("sms-panel").addEventListener("submit", (event) => { event.preventDefault(); submitMiHoYoLogin(); });
byId("mihoyo-password-panel").addEventListener("submit", (event) => { event.preventDefault(); submitMiHoYoLogin(); });
byId("cancel-mihoyo-verification").addEventListener("click", () => {
  const mode = login.mode;
  setMode(mode);
  byId(mode === "sms" ? "mihoyo-mobile" : "mihoyo-username").focus();
});
byId("make-qr").addEventListener("click", generateQr);
byId("cookie-panel").addEventListener("submit", saveBinding);
byId("password-panel").addEventListener("submit", saveBinding);
loginDialog.addEventListener("cancel", (event) => { event.preventDefault(); closeLogin(); });

let platformUser = null;
let platformRequiresLogin = false;

const requests = new AbortController();
const sessionChannel = typeof BroadcastChannel === "function" ? new BroadcastChannel("checkin-session") : null;

// 销毁旧页面，避免隐藏控件或较晚返回的请求把上一位用户的内容带入新会话。
function expireSession(reason = "expired") {
  if (requests.signal.aborted) return;
  requests.abort();
  if (login?.qr) clearTimeout(login.qr.timer);
  clearTimeout(login?.smsTimer);
  hidePasswords();
  paneStates.clear();
  aliases.clear();
  dismissToast();
  weekResults = {};
  pushConfig = undefined;
  for (const form of document.querySelectorAll("form[data-dirty]")) delete form.dataset.dirty;
  login = null;
  resetCode = captchaId = "";
  captchaGeneration++;
  pending.clear();
  protection = null;
  platformUser = null;
  credentials = [];
  profiles = [];
  todayRuns = [];
  scheduledToday = {};
  catalog = [];
  historyRequest++;
  issueRequest++;
  recentIssues = [];
  visibleRuns = [];
  roleMessages.clear();
  runMessages.clear();
  taskMessages.clear();
  for (const input of document.querySelectorAll("input, textarea")) input.value = "";
  for (const select of document.querySelectorAll("select")) select.replaceChildren();
  for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
  document.body.replaceChildren(node("p", "正在重新加载签到台…", "frame"));
  if (reason === "reset") {
    // 原片段只在新文档初始化时读取，到达重置表单前即从地址栏清除。
    location.reload();
    return;
  }
  location.replace(location.pathname + ({expired:"?expired=1", updated:"?updated=1", closed:"?closed=1"}[reason] || ""));
}

let checkingSession = false;
async function verifySession() {
  if (!platformUser || checkingSession || requests.signal.aborted) return;
  checkingSession = true;
  try {
    const user = await api("/api/auth/me");
    if (user.id !== platformUser?.id || user.role !== platformUser?.role) expireSession("changed");
  } catch {
    // 过期响应由 api 处理，临时断网不触发退出。
  } finally {
    checkingSession = false;
  }
}

sessionChannel?.addEventListener("message", event => {
  if (platformUser && event.data === "changed") expireSession("changed");
});
window.addEventListener("pageshow", event => {
  if (event.persisted && platformRequiresLogin) expireSession("changed");
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) void verifySession().then(() => refreshVisible(true));
});
window.setInterval(verifySession, 60000);
window.setInterval(refreshWorkbench, 30000);
document.addEventListener("visibilitychange",()=>{ if (!document.hidden) void refreshWorkbench(); });
window.setInterval(() => void refreshVisible(), 10000);
byId("refresh-today").onclick = () => refreshVisible(true);
let registration = false;
let resetCode = "";
let captchaId = "";
let captchaGeneration = 0;
let loginPause, loginTimer;

function syncLoginPause() {
  window.clearTimeout(loginTimer);
  const submit = byId("auth-submit");
  if (submit.hasAttribute("aria-busy")) return;
  const sameName = loginPause?.name === byId("platform-name").value.trim().toLowerCase();
  const seconds = sameName ? Math.ceil((loginPause.until-Date.now())/1000) : 0;
  const waiting = !registration && !resetCode && seconds>0;
  submit.disabled = waiting;
  if (waiting) {
    submit.textContent = seconds+" 秒后重试";
    loginTimer = window.setTimeout(syncLoginPause,1000);
  } else if (!registration && !resetCode) {
    submit.textContent = "登录";
  }
  const status = byId("auth-status");
  if (!waiting && status.dataset.cooldown) {
    notice(status,"");
    delete status.dataset.cooldown;
  }
}

byId("platform-name").addEventListener("input",syncLoginPause);
async function refreshCaptcha() {
  const generation = ++captchaGeneration;
  captchaId = "";
  byId("captcha-image").hidden = true;
  byId("captcha-answer").value = "";
  authMessage(byId("captcha-answer"));
  try {
    const data = await api("/api/auth/captcha");
    if (generation !== captchaGeneration || !registration) return;
    captchaId = data.id;
    byId("captcha-image").src = "data:image/png;base64," + data.image;
    byId("captcha-image").hidden = false;
  } catch (error) {
    if (generation === captchaGeneration && registration) notice(byId("auth-status"), error.message, true);
  }
}
byId("captcha-refresh").onclick = refreshCaptcha;

function setAuthMode(register) {
  byId("platform-password").value = "";
  byId("captcha-answer").value = "";
  resetCode = "";
  byId("platform-name").required = true;
  byId("platform-name").hidden = false;
  byId("auth-username").hidden = false;
  byId("platform-password-label").textContent = "密码";
  byId("forgot-password").hidden = register;
  byId("platform-auth").dataset.mode = register ? "register" : "login";
  byId("auth-hint").textContent = register ? "注册后可绑定多个游戏账号。" : "使用签到台账号登录，进入后再绑定游戏账号。";
  registration = register;
  byId("auth-title").textContent = register ? "注册签到台" : "登录签到台";
  byId("auth-submit").textContent = register ? "注册并登录" : "登录";
  byId("auth-switch").textContent = register ? "已有账号，去登录" : "立即注册";
  byId("signup-check").hidden = !register;
  byId("captcha-answer").required = register;
  configurePlatformFields(register ? "register" : "login");
  syncLoginPause();
  if (register) void refreshCaptcha();
  notice(byId("auth-status"), "");
}

function acceptAuthLink() {
  const parameters = new URLSearchParams(location.hash.slice(1));
  const reset = parameters.get("reset");
  if (!reset || !platformRequiresLogin) return false;
  if (platformUser) {
    expireSession("reset");
    return true;
  }
  window.history.replaceState(null, "", location.pathname);
  setAuthMode(false);
  byId("platform-auth").hidden = false;
  byId("workspace").hidden = true;
  byId("workspace-nav").hidden = true;
  byId("workspace-tools").hidden = true;
  byId("bottom-nav").hidden = true;
  byId("admin").hidden = true;
  if (byId("admin-dialog").open) byId("admin-dialog").close();
  if (reset) {
    resetCode = reset;
    byId("auth-title").textContent = "重置密码";
    byId("auth-submit").textContent = "保存新密码";
    byId("auth-switch").textContent = "返回登录";
    byId("platform-name").required = false;
    byId("platform-name").hidden = true;
    byId("auth-username").hidden = true;
    byId("platform-auth").dataset.mode = "reset";
    byId("forgot-password").hidden = true;
    byId("auth-hint").textContent = "为签到台设置新密码，保存后请重新登录。";
    byId("platform-password-label").textContent = "新密码";
    configurePlatformFields("reset");
    syncLoginPause();
  }
  return true;
}

async function showWorkspace() {
  if (platformRequiresLogin && !platformUser) return;
  const request = ++workspaceRequest;
  const admin = platformUser?.role === "admin";
  const legacySecurity = location.hash === "#admin-security";
  const panel = legacySecurity ? "admin-platform"
    : adminViews.find(view => "#" + view.dataset.adminView === location.hash)?.dataset.adminView;
  const viewingAdmin = admin && (location.hash === "#admin" || Boolean(panel));
  byId("platform-auth").hidden = true;
  byId("workspace").hidden = viewingAdmin;
  byId("workspace-nav").hidden = false;
  byId("today-link").hidden = !platformUser;
  byId("sign-out").hidden = !platformUser;
  byId("profile-settings").hidden = !platformUser;
  byId("history-switch").hidden = !platformUser;
  if (location.hash === "#history" && !byId("push-log").hidden) useHistory(true);
  byId("notification-settings").hidden = !platformUser;
  byId("admin-link").hidden = !admin;
  byId("admin").hidden = !viewingAdmin;
  if (viewingAdmin) selectAdminView(panel || "admin-overview", false);
  const currentPage = viewingAdmin ? "#admin" : ["#accounts", "#history", "#mine"].includes(location.hash)
    ? location.hash : platformUser ? "#today" : "#accounts";
  for (const id of ["today", "accounts", "history", "mine"]) byId(id).hidden = currentPage !== `#${id}`;
  dismissToast();
  renderNavigation(currentPage,admin);
  for (const pane of document.querySelectorAll(".panes.single")) {
    if (!paneOpen(pane)) pane.classList.remove("single");
  }
  if (currentPage === "#today") {
    todayReady = false;
    const skeleton = node("div","","desk-skeleton");
    skeleton.setAttribute("aria-label","正在加载今日签到");
    byId("today-tasks").replaceChildren(skeleton);
    notice(byId("today-status"), "");
  }
  window.scrollTo(0, 0);

  try {
    await loadCatalog();
    if (request !== workspaceRequest) return;
    if (platformUser && (currentPage === "#today" || currentPage === "#mine")) {
      void api("/api/personal/notification").then(config=>{
        if (request === workspaceRequest && platformUser) updateNotification(config);
      }).catch(()=>{});
    }
    if (viewingAdmin) {
      await refreshAdmin(false);
    } else {
      await loadAccounts();
      if (request !== workspaceRequest) return;
      if (currentPage === "#history") await Promise.all([loadHistory(), loadScheduleIssues()]);
      else if (currentPage !== "#mine") await loadToday(request);
    }
  } catch (error) {
    if (request !== workspaceRequest) return;
    byId("today-tasks").querySelector(".desk-skeleton")?.remove();
    const statusId = currentPage === "#mine" ? "platform-status" : viewingAdmin ? "admin-status" : currentPage === "#today" ? "today-status"
      : currentPage === "#history" ? "history-status" : "account-status";
    notice(byId(statusId), error.message, true);
  }
}

async function initializePlatform() {
  try {
    const mode = await api("/api/platform");
    platformRequiresLogin = mode.login_required;
    setScheduler(mode);
    if (window.history.state?.pane) {
      // 整页重新加载后，不用新的第一项代替原来选中的对象。
      window.history.replaceState(null, "");
    }
    if (mode.login_required) {
      if (acceptAuthLink()) return;
      try {
        platformUser = await api("/api/auth/me");
      } catch (error) {
        if (error.status !== 401) throw error;
        byId("platform-auth").hidden = false;
        setAuthMode(false);
        if (location.search === "?closed=1") {
          window.history.replaceState(null, "", location.pathname);
          notice(byId("auth-status"), "签到台账号已注销，所有设备均已退出。");
        } else if (location.search === "?updated=1") {
          window.history.replaceState(null, "", location.pathname);
          notice(byId("auth-status"), "账号信息已更新，请使用最新的用户名和密码重新登录。");
        } else if (location.search === "?expired=1") {
          window.history.replaceState(null, "", location.pathname + location.hash);
          notice(byId("auth-status"), "签到台登录已过期，请重新登录。", true);
        }
      }
      if (!platformUser || resetCode) return;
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
  hidePasswords(byId("admin-dialog"));
  for (const field of byId("admin-dialog-body").querySelectorAll("input")) field.value = "";
  byId("admin-dialog").classList.remove("user-drawer");
  byId("admin-dialog-title").textContent = title;
  byId("admin-dialog-body").replaceChildren(...content);
  byId("admin-dialog-body").scrollTop = 0;
  if (!byId("admin-dialog").open) byId("admin-dialog").showModal();
}

function adminRow(title, detail, action, status) {
  const entry = node("div", "", "history-row");
  const information = node("div", "", "history-row-body");
  const label = node("div", "", "history-label");
  label.append(node("strong", title));
  if (status) label.append(stateLabel(status));
  const detailClass = ["failed", "interrupted"].includes(status) ? "muted history-error" : "muted";
  information.append(label, node("p", detail, detailClass));
  entry.append(information);
  if (action) entry.append(action);
  return entry;
}

function confirmUserDeletion(user, panel, focusBinding) {
  const dialog = byId("admin-dialog");
  const form = node("form", "", "delete-user-form");
  const input = node("input");
  input.autocomplete = "off";
  input.autocapitalize = "off";
  input.spellcheck = false;
  input.placeholder = "按原样输入用户名";
  input.setAttribute("aria-describedby", "delete-user-feedback");
  const feedback = node("p", "", "notice");
  feedback.id = "delete-user-feedback";
  feedback.setAttribute("role", "status");
  const cancel = button("取消", () => {
    if (panel) dialog.close();
    else void inspectPlatformUser(user.id, focusBinding);
  });
  const remove = button("永久删除", submit, true);
  remove.className = "delete-confirm";
  const actions = node("div", "", "actions");
  actions.append(cancel, remove);
  function validate() {
    const matches = input.value === user.username;
    const wrong = input.value && !user.username.startsWith(input.value);
    remove.disabled = !matches;
    input.setAttribute("aria-invalid", String(Boolean(wrong)));
    notice(feedback, wrong ? "用户名不一致，请核对大小写和符号。" : "", true);
  }
  input.addEventListener("input", validate);
  // 回车只结束输入，必须明确按下删除按钮。
  form.addEventListener("submit", event => event.preventDefault());
  async function submit() {
    if (form.dataset.saving || input.value !== user.username) return;
    form.dataset.saving = "true";
    input.disabled = cancel.disabled = remove.disabled = true;
    remove.textContent = "删除中…";
    try {
      await api("/api/admin/users/" + encodeURIComponent(user.id), "DELETE", {
        username: input.value, binding_count: user.binding_count,
      });
    } catch (error) {
      if (!form.isConnected) return;
      delete form.dataset.saving;
      input.disabled = cancel.disabled = false;
      remove.textContent = "永久删除";
      input.value = "";
      notice(feedback, error.message, true);
      input.focus();
      return;
    }
    if (!platformUser) return;
    delete form.dataset.saving;
    if (form.isConnected) dialog.close();
    const list = byId("admin-users");
    ++userRequest;
    ++drawerRequest;
    if (window.history.state?.pane === list.id) backToList(list);
    paneStates.delete(list.id);
    list.replaceChildren();
    list.classList.remove("single");
    byId("user-count").textContent = "";
    // 折叠的通知记录也可能留有旧用户名。
    byId("admin-operations").replaceChildren();
    byId("admin-overview").replaceChildren();
    await refreshAdmin(false);
    if (!platformUser) return;
    const status = byId("admin-status");
    if (status.classList.contains("error")) {
      notice(status, "用户已删除。列表刷新失败，请点击刷新。", true);
    } else {
      notice(status, "已删除用户「" + user.username + "」。");
    }
    status.scrollIntoView({block:"nearest"});
  }
  const bindings = user.binding_count ? "、" + user.binding_count + " 个绑定" : "";
  const label = settingField("输入用户名「" + user.username + "」确认", input);
  form.append(node("p", "将删除平台账号" + bindings + "、个人设置和运行记录，无法恢复。"),
    node("p", "第三方账号不受影响。", "muted"), label, feedback, actions);
  adminDialog("删除用户", form);
  cancel.focus({preventScroll:true});
}

let drawerRequest = 0;
async function inspectPlatformUser(id, focusBinding = "", panel = null) {
  const seq = panel ? null : ++drawerRequest;
  if (panel) {
    panel.append(node("p","正在读取资料…","muted"));
  }
  try {
    const data = await api(`/api/admin/users/${encodeURIComponent(id)}`);
    if ((panel ? !panel.isConnected : seq !== drawerRequest) || data.user.id !== id) return;
    const taskName = taskId => catalog.flatMap(module => module.tasks).find(task => task.task_id === taskId)?.name || taskId;
    const roleById = new Map(data.accounts.map(role => [role.account_id,role]));
    const runRow = run => {
      const role = roleById.get(run.account_id);
      const location = [role?.metadata?.game_name, role?.metadata?.region_name || role?.metadata?.region]
        .filter(Boolean).join(" · ");
      return adminRow(location || taskName(run.task_id),
        [stamp(run.started_at), ["failed","interrupted"].includes(run.status) ? resultText(run.summary) : ""].filter(Boolean).join(" · "),
        button("详情", () => showRun(run.run_id, id)), run.status);
    };
    const grouped = new Map();
    for (const binding of data.bindings) {
      if (!grouped.has(binding.module_id)) grouped.set(binding.module_id, []);
      grouped.get(binding.module_id).push(binding);
    }
    const bindings = [];
    for (const [moduleId, group] of grouped) {
      const title = catalog.find(m => m.module_id === moduleId)?.display_name || moduleId;
      bindings.push(node("h3", title + " · " + group.length + " 个账号", "binding-group"));
      for (const binding of group) {
        const roles = data.accounts.filter(account => account.credential_id === binding.credential_id);
        const runs = data.runs_by_binding[binding.credential_id] || [];
        const latest = runs[0];
        const currentBatch = latest?.batch_id ? runs.filter(run => run.batch_id === latest.batch_id) : runs;
        const failure = currentBatch.find(run => ["failed", "interrupted"].includes(run.status));
        const details = node("details", "", "binding-details");
        details.dataset.fold = binding.credential_id;
        const heading = node("summary", "", "binding-summary");
        const copy = node("span", "", "line-copy");
        const unit = catalog.find(m=>m.module_id===moduleId)?.account_unit;
        const size = unit && unit !== "账号" ? " · " + roles.length + " 个角色" : "";
        const failedRole = roleById.get(failure?.account_id);
        const reason = needsUpdate(failure?.summary) ? "请本人更新登录" : resultText(failure?.summary);
        const info = failure && binding.enabled ? [roleTitle(failedRole),reason].filter(Boolean).join(" · ")
          : (binding.enabled ? "已启用" : "已暂停") + size;
        copy.append(node("strong",bindingLabel(binding)),node("span",info,failure?"history-error":"muted"));
        const phase = !binding.enabled ? "paused" : failure?.status || latest?.status;
        const label = failure && needsUpdate(failure.summary) && binding.enabled ? "登录失效" : "";
        heading.append(copy, phase ? markStatus(phase,label) : node("span","暂无运行","muted"));
        details.append(heading);
        for (const role of roles) {
          details.append(node("p", [role.metadata.game_name, !privateView && role.name, role.metadata.region_name, !privateView && role.external_uid]
            .filter(Boolean).join(" · "), "muted"));
        }
        // 从异常入口进入时优先呈现相关失败，不改变常规查询的时间顺序。
        const ordered = binding.credential_id === focusBinding && failure
          ? [failure,...runs.filter(row => row !== failure)] : runs;
        details.append(...ordered.map(runRow));
        details.open = binding.credential_id === focusBinding;
        bindings.push(details);
      }
    }
    const diagnostics = node("details", "", "binding-details");
    diagnostics.append(node("summary", "定时与通知异常"));
    if (!data.schedule_issues.length) diagnostics.append(node("p", "最近 7 天无定时或通知异常。", "muted"));
    diagnostics.append(...data.schedule_issues.map(row=>scheduleIssueRow(row)));
    const notifications = fold("最近通知", (data.notifications || []).length
      ? data.notifications.map(r => adminRow(taskLabel(r.task_id), stamp(r.updated * 1000) + " · " + deliveryLabels[r.state]))
      : [node("p", "最近 7 天暂无定时通知。", "muted")]);
    const unboundRuns = data.runs.filter(run => !data.bindings.some(binding => binding.credential_id === run.credential_id));
    const olderDetails = node("details", "", "binding-details");
    if (unboundRuns.length) olderDetails.append(node("summary", "其他运行记录"), ...unboundRuns.map(runRow));
    const reset = button("生成密码重置链接", async () => {
      if (!window.confirm("确认为用户「" + data.user.username + "」生成密码重置链接？")) return;
      reset.disabled = true;
      try {
        const result = await api(`/api/admin/users/${encodeURIComponent(id)}/reset`, "POST");
        if (!reset.isConnected || !reset.getClientRects().length) return;
        const link = new URL(location.pathname, location.origin);
        link.hash = "reset=" + encodeURIComponent(result.code);
        adminDialog("重置密码 · " + data.user.username, node("p", "链接有效期为 24 小时，由用户本人设置新密码。", "muted"),
          copyField("reset-link", "重置链接", link.href));
      } catch (error) {
        if (reset.isConnected && reset.getClientRects().length) adminDialog("重置密码 · " + data.user.username, node("p", error.message, "status failed"));
      } finally {
        reset.disabled = false;
      }
    });
    const access = button(data.user.enabled ? "暂停平台访问" : "恢复平台访问", () => {
      const enabled = !data.user.enabled;
      const title = enabled ? "恢复平台访问" : "暂停平台访问";
      const confirm = button(title, async () => {
        confirm.disabled = true;
        try {
          await api("/api/admin/users/" + encodeURIComponent(id) + "/access", "PUT", { enabled });
          byId("admin-dialog").close();
          await refreshAdmin();
        } catch (error) {
          notice(feedback, error.message, true);
        } finally {
          confirm.disabled = false;
        }
      });
      const feedback = node("p", "", "notice");
      feedback.setAttribute("role", "status");
      adminDialog(title + " · " + data.user.username, node("p", enabled
        ? "该用户可以重新登录，定时任务也会按原有设置继续运行。"
        : "该用户会退出登录，后续定时任务将暂停。", "muted"),
      confirm, feedback, button("返回", () => panel ? byId("admin-dialog").close() : inspectPlatformUser(id)));
    });
    const actions = node("div", "", "actions");
    const remove = button("删除用户", () => confirmUserDeletion(data.user, panel, focusBinding));
    remove.className = "delete-entry";
    actions.append(reset, access, remove);
    const adminActions = node("details", "", "binding-details");
    adminActions.append(node("summary", "访问、密码与删除"), actions);
    const identity = facts(["访问状态",data.user.enabled ? "可访问" : "已暂停"],
      ["注册时间",data.user.registered_at ? localTime(data.user.registered_at) : "无历史时间"],
      ["最近登录",data.user.last_login ? localTime(data.user.last_login) : "暂无记录"]);
    identity.classList.add("user-dates");
    const content = [identity,
      ...(bindings.length ? bindings : [node("p", "暂无绑定账号", "muted")]), diagnostics, notifications,
      ...(unboundRuns.length ? [olderDetails] : []), ...(data.user.role === "user" ? [privateView ? node("p","关闭隐私模式后可管理访问、密码与删除。","muted") : adminActions] : [])];
    if (panel) {
      panel.replaceChildren(node("h2",userLabel(data.user)),...content);
      for (const fold of panel.querySelectorAll("details[data-fold]")) {
        if (paneState("admin-users").opened?.has(fold.dataset.fold)) fold.open = true;
      }
      return;
    }
    adminDialog(userLabel(data.user), ...content);
    byId("admin-dialog").classList.add("user-drawer");
    if (focusBinding) byId("admin-dialog-body").querySelector(".binding-details[open]")?.scrollIntoView({block:"nearest"});
  } catch (error) {
    if (panel) {
      if (!panel.isConnected) return;
      panel.replaceChildren(node("p",error.message,"notice error"),button("重试", () => inspectPlatformUser(id,focusBinding,panel)));
    } else if (seq === drawerRequest && platformUser) notice(byId("admin-status"), error.message, true);
  }
}

let userRequest = 0;
function clearUserNotice() {
  const status = byId("admin-status");
  if (!status.classList.contains("error")) notice(status, "");
}
byId("admin-users").addEventListener("click", clearUserNotice);
async function refreshUsers() {
  clearUserNotice();
  const seq = ++userRequest;
  const count = byId("user-count");
  const list = byId("admin-users");
  count.textContent = "正在查找…";
  try {
    const query = byId("user-query").value.trim();
    const entries = await api("/api/admin/users?q=" + (privateView ? "" : encodeURIComponent(query)));
    if (seq !== userRequest) return;
    const allUsers = privateView && query ? entries.filter(u=>userLabel(u).replaceAll(" ","").includes(query.replaceAll(" ",""))) : entries;
    const affected = new Set((protection?.issues || []).map(issue => issue.user_id));
    const users = allUsers.filter(user => userScope === "issues" ? affected.has(user.id)
      : userScope === "paused" ? !user.enabled : true);
    if (seq !== userRequest) return;
    count.textContent = users.length ? "共 " + users.length + " 位用户" : "";
    const state = paneState(list.id);
    state.opened = new Set([...list.querySelectorAll("details[open][data-fold]")].map(item => item.dataset.fold));
    const rows = users.map(user => {
      const badge = !user.enabled ? markStatus("paused") : affected.has(user.id) ? markStatus("failed","有异常")
        : user.role === "admin" ? markStatus("success","管理员") : null;
      const last = user.last_login ? stamp(user.last_login * 1000) : "暂无登录";
      return {key:user.id, title:userLabel(user), meta:user.binding_count + " 个绑定 · " + last, badge,
        show(panel) { void inspectPlatformUser(user.id, "",panel); }};
    });
    const noResults = !query && userScope !== "all"
      ? empty(userScope === "paused" ? "暂无已暂停用户" : "暂无异常用户")
      : empty("未找到用户", "请调整关键词或筛选条件。");
    renderPanes(list, "用户列表", rows, noResults);
  } catch (error) {
    if (seq === userRequest) { list.replaceChildren(); count.textContent = error.message; }
  }
}

let adminRequest = 0;
async function refreshAdmin(reloadCatalog = true) {
  const id = ++adminRequest;
  const editing = () => byId("admin").querySelector("form[data-dirty],form[data-saving]");
  if (editing()) {
    notice(editing().querySelector(".notice"), "已保留修改，请先保存或撤销再刷新。");
    return;
  }
  const refresh = byId("refresh-admin");
  refresh.disabled = true;
  refresh.setAttribute("aria-busy", "true");
  try {
    const [limits, mode, info] = await Promise.all([
      api("/api/admin/protection"), api("/api/platform"), api("/api/admin/maintenance").catch(()=>null),
      reloadCatalog ? loadCatalog() : null
    ]);
    if (id !== adminRequest || !platformUser || editing()) return;
    setScheduler(mode);
    limits.maintenanceInfo = info;
    protection = limits;
    renderProtection(limits);
    renderSchedules();
    if (!byId("admin-users-panel").hidden) await refreshUsers();
    notice(byId("admin-status"), "");
  } catch (error) {
    if (id===adminRequest && platformUser?.role==="admin") {
      schedulerState="unknown";
      schedulerEnabled=false;
      drawHeartbeat();
      notice(byId("admin-status"), error.message, true);
    }
  } finally {
    if (id === adminRequest) {
      refresh.disabled = false;
      refresh.removeAttribute("aria-busy");
    }
  }
}

function settingForm(fields, save, onSave) {
  const form = node("form", "", "form-fields");
  const feedback = node("p", "", "notice fixed-hint");
  feedback.setAttribute("role", "status");
  const submit = node("button", save, "primary");
  submit.type = "submit";
  form.append(...fields, feedback, submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (form.saving || submit.disabled) return;
    form.saving = true;
    form.dataset.saving = "true";
    const controls = [...form.querySelectorAll("input, select, button")].filter(el => !el.disabled);
    for (const el of controls) el.disabled = true;
    submit.textContent = "保存中…";
    notice(feedback, "");
    try {
      await onSave(feedback);
    } catch (error) {
      notice(feedback, error.message, true);
    } finally {
      form.saving = false;
      delete form.dataset.saving;
      for (const el of controls) el.disabled = false;
      submit.textContent = save;
      form.check?.();
      if (form.isConnected) form.querySelector('[aria-invalid="true"]')?.focus();
    }
  });
  return form;
}

function settingField(label, control) {
  const field = node("label");
  field.append(document.createTextNode(label), control);
  return field;
}

function selectAdminView(panelId, load = true) {
  updateAdminTitle(panelId);
  byId("refresh-admin").hidden = false;
  notice(byId("admin-status"), "");
  if (load && panelId === "admin-users-panel") void refreshUsers();
  for (const view of adminViews) {
    const selected = view.dataset.adminView === panelId;
    view.setAttribute("aria-pressed", String(selected));
    byId(view.dataset.adminView).hidden = !selected;
    if (selected) {
      const bar = view.parentElement;
      const bounds = bar.getBoundingClientRect();
      const item = view.getBoundingClientRect();
      if (item.left < bounds.left || item.right > bounds.right) {
        bar.scrollLeft += item.left - bounds.left - (bar.clientWidth - item.width) / 2;
      }
    }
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
  const controls = node("div", "", "copy-controls");
  controls.append(input, copy);
  field.append(caption, controls);
  return field;
}

byId("platform-login").addEventListener("submit", async event => {
  event.preventDefault();
  if (byId("auth-submit").disabled) return;
  if (registration && !captchaId) return notice(byId("auth-status"),"请先获取图形验证码",true);
  notice(byId("auth-status"),"");
  if (!checkPlatformForm()) return;
  const password = byId("platform-password");
  const data = { username: byId("platform-name").value.trim(), password: password.value };
  if (registration) {
    data.challenge = captchaId;
    data.answer = byId("captcha-answer").value;
  }
  byId("auth-switch").disabled = true;
  byId("auth-submit").disabled = true;
  byId("auth-submit").setAttribute("aria-busy","true");
  try {
    if (resetCode) {
      await api("/api/auth/reset", "POST", { code: resetCode, password: password.value });
      loginPause = null;
      setAuthMode(false);
      notice(byId("auth-status"), "密码已更新，请登录。");
      return;
    }
    await api(registration ? "/api/auth/register" : "/api/auth/login", "POST", data);
    sessionChannel?.postMessage("changed");
    byId("platform-login").reset();
    setAuthMode(false);
    // 身份发生变化后由全新文档读取服务端会话，旧数据和未完成回调不跨账号复用。
    location.reload();
  } catch (error) {
    const status = byId("auth-status");
    if (!registration && !resetCode && error.status===429 && error.retryAfter>0) {
      loginPause = { name:data.username.toLowerCase(), until:Date.now() + error.retryAfter*1000 };
      status.dataset.cooldown = "true";
      notice(status,"登录尝试过于频繁，请稍后再试。",true);
    } else {
      notice(status,error.message,true);
    }
  } finally {
    if (registration && !platformUser) void refreshCaptcha();
    password.value = "";
    byId("auth-submit").disabled = false;
    byId("auth-submit").removeAttribute("aria-busy");
    byId("auth-switch").disabled = false;
    syncLoginPause();
  }
});
byId("auth-switch").addEventListener("click", () => {
  setAuthMode(!resetCode && !registration);
  byId("platform-name").focus();
});
byId("forgot-password").onclick = () => {
  const help = node("a","查看账号帮助");
  help.href = "/assets/guide.html#help";
  help.target = "_blank";
  help.rel = "noopener";
  adminDialog("找回签到台密码",
    node("p","请联系本站管理员，核对用户名后获取一次性密码重置链接。"),
    node("p","链接在 24 小时内有效，使用一次后失效。请勿转发链接或分享密码和验证码。","muted"),
    help);
};
function changeAccountTask() {
  runMessages.clear();
  byId("account-search").value = "";
  byId("run-result").hidden = true;
  notice(byId("account-status"),"");
}
byId("module-select").addEventListener("change", () => { changeAccountTask(); chooseTasks(); });
byId("task-select").addEventListener("change", () => { changeAccountTask(); renderAccounts(); });
byId("notification-settings").addEventListener("click", () => {
  if (!revealRequired()) void showNotificationSettings();
});
byId("profile-settings").addEventListener("click", () => {
  if (!revealRequired()) showProfile();
});

byId("sign-out").addEventListener("click", async () => {
  try {
    await api("/api/auth/logout", "POST");
    sessionChannel?.postMessage("changed");
    expireSession("logout");
  } catch (error) {
    notice(byId("platform-status"), error.message, true);
  }
});
byId("user-search").addEventListener("submit", event => {
  event.preventDefault();
  void refreshUsers();
});
byId("user-query").addEventListener("search", refreshUsers);
byId("refresh-admin").onclick = () => refreshAdmin(true);
for (const control of adminViews) {
  control.addEventListener("click", () => showAdminPanel(control.dataset.adminView));
}
document.addEventListener("click", event => {
  const link = event.target.closest("#workspace-nav a, #workspace-tools a, #bottom-nav a");
  if (link && !event.ctrlKey && !event.metaKey && !event.shiftKey && !confirmLeavingSettings()) {
    event.preventDefault();
    return;
  }

});
const modes = { all: "正常开放", existing: "暂停新增用户", selected: "指定用户", admin: "仅管理员", paused: "暂停服务" };
let protection;

async function moduleMembers(module) {
  if (revealRequired()) return;
  const path = "/api/admin/limits/" + encodeURIComponent(module.id) + "/members";
  try {
    const members = await api(path);
    const list = node("div");
    const search = node("input");
    search.type = "search";
    search.placeholder = "搜索用户名";
    search.setAttribute("aria-label", "搜索模块用户");
    const count = node("p", "", "muted");
    count.setAttribute("role", "status");
    const rows = [];
    for (const user of members) {
      const select = node("select");
      select.setAttribute("aria-label", user.username + " 的权限");
      select.append(new Option("跟随模块", "default"), new Option("指定开放", "allow"), new Option("禁止使用", "deny"));
      let saved = user.allowed === null ? "default" : user.allowed ? "allow" : "deny";
      select.value = saved;
      const feedback = node("p", "", "notice");
      select.onchange = async () => {
        select.disabled = true;
        try {
          await api(path + "/" + user.id, "PUT", { access: select.value });
          saved = select.value;
          notice(feedback, "已保存");
        } catch (error) {
          select.value = saved;
          notice(feedback, error.message, true);
        } finally { select.disabled = false; }
      };
      const row = adminRow(user.username, user.bindings + " 个绑定", select);
      row.firstElementChild.append(feedback);
      list.append(row);
      rows.push([user.username.toLowerCase(), row]);
    }
    search.oninput = () => {
      const term = search.value.trim().toLowerCase();
      let matches = 0;
      for (const [name, row] of rows) {
        row.hidden = !name.includes(term);
        if (!row.hidden) matches++;
      }
      count.textContent = matches ? "共 " + matches + " 位用户" : "没有匹配的用户";
    };
    search.oninput();
    adminDialog(module.name + " · 用户权限",
      node("p", "修改后立即生效。「指定开放」仅用于指定用户模式。禁止使用会暂停任务并保留名额。", "muted"),
      button("返回模块设置", () => moduleSettings(module)), search, count, list);
  } catch (error) { adminDialog(module.name, node("p", error.message, "notice error"), button("返回设置", () => moduleSettings(module))); }
}

function moduleSettings(module) {
  const picker = node("select");
  for (const [key, name] of Object.entries(modes)) picker.append(new Option(name, key));
  picker.value = module.audience;
  const fields = numberFields({ people: ["使用人数上限",1,500], total: ["账号总量上限",1,2000],
    each: ["每人绑定上限",1,100] }, module.quota, module.usage);
  const form = settingForm([settingField("开放范围", picker),fields.group,
    node("p","每人占一个名额。降低上限不会删除现有绑定。","muted")], "保存设置", async () => {
    const previous={audience:module.audience,quota:module.quota};
    const next={audience:picker.value,quota:fields.read()};
    const apply=(target,expected)=>api("/api/admin/limits/"+encodeURIComponent(module.id),"PUT",{
      ...target,expected_audience:expected.audience,expected_quota:expected.quota
    });
    await apply(next,previous);
    delete form.dataset.dirty;
    byId("admin-dialog").close();
    await refreshAdmin();
    feedbackToast(module.name+" 配置已保存",async()=>{
      await apply(previous,next);
      await refreshAdmin();
    });
  });
  watchChanges(form, () => picker.value !== module.audience ||
    Object.entries(fields.read()).some(([k,v]) => v !== module.quota[k]), () => {
    picker.value = module.audience;
    fields.reset();
  });
  adminDialog(module.name + " · 开放与配额", form, button("管理用户权限", () => {
    if (confirmLeavingSettings(form.parentElement)) void moduleMembers(module);
  }));
}

function showAdminPanel(id) {
  if (!confirmLeavingSettings()) return;
  const hash = id === "admin-overview" ? "#admin" : "#" + id;
  if (location.hash !== hash) window.history.pushState(null, "", hash);
  selectAdminView(id);
  window.scrollTo(0, 0);
}

function metric(title, value, detail, panel, warning = false) {
  const item = button("", () => showAdminPanel(panel));
  item.className = "metric" + (warning ? " attention" : "");
  const heading = node("span", title);
  heading.append(icon("right"));
  item.append(heading, node("strong", String(value)), node("span", detail, "muted"));
  return item;
}



function capacity(info) {
  const wrap = node("div", "", "capacity");
  for (const [key, title] of [["people","用户"],["total","账号"]]) {
    const used = info.usage[key], limit = info.quota[key];
    const part = node("span", title + " " + used + " / " + limit + (used >= limit ? " · 已满" : ""));
    const meter = node("progress");
    meter.max = limit;
    meter.value = Math.min(used, limit);
    meter.setAttribute("aria-label", info.name + title + "名额");
    part.append(meter);
    wrap.append(part);
  }
  return wrap;
}

function renderProtection(data) {
  renderOverview(data);
  renderPlatformForms(data);
  renderOperations(data);
}

function renderOperations(data) {
  const root = byId("admin-operations");
  const mb = (data.db_bytes / 1048576).toFixed(2);
  const previous = [...root.querySelectorAll(".section-fold")];
  const logs = previous.slice(0,2);
  for (const log of logs) if (log.open) void log.querySelector(".log-viewer")?.refresh();
  root.replaceChildren(node("h2", "运行维护"),
    maintenanceBox(data),
    deskLine(schedulerText(),"最近成功巡检 · " + stamp(data.checked),null,pict("pulse",schedulerEnabled?"":"orange")),
    deskLine("任务队列",data.active + " 个执行中 · " + data.queued + " 个排队中 · " + data.pending_push + " 条通知排队或发送中",null,pict("clock","blue")),
    logs[0] || auditFold("通知记录", "/api/admin/notifications", "admin"),
    logs[1] || auditFold("管理员操作 · 最近 7 天", "/api/admin/actions", "audit"),
    fold("数据维护 · " + mb + " MB", [adminRow("最近 7 天 · " + data.run_count + " 条运行记录", "最近清理 " + stamp(data.pruned))]),
    fold("保护记录 · 最近 10 条", data.events.length ? data.events.map(e => adminRow(e.message, stamp(e.at * 1000))) : [node("p", "暂无保护记录", "muted")]));
  root.querySelectorAll(".section-fold").forEach((fold,i) => { if (previous[i]?.open) fold.open = true; });
}

byId("admin-dialog").addEventListener("close", () => {
  const dialog = byId("admin-dialog");
  if (dialog.open) return;
  hidePasswords(dialog);
  for (const field of dialog.querySelectorAll("input")) field.value = "";
  byId("admin-dialog-body").replaceChildren();
});
const workspaceHeader = byId("workspace-header");
const topButton = byId("back-to-top");
const updateTopButton = () => { topButton.hidden = window.scrollY < 96; };
new ResizeObserver(() => {
  document.documentElement.style.scrollPaddingTop = `${workspaceHeader.offsetHeight}px`;
  updateTopButton();
}).observe(workspaceHeader);
window.addEventListener("scroll", updateTopButton, { passive: true });
window.addEventListener("resize", updateTopButton);
topButton.addEventListener("click", () => {
  workspaceHeader.querySelector(".brand").focus({ preventScroll: true });
  window.scrollTo({
    top: 0,
    behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
  });
});
window.addEventListener("beforeunload", event => {
  if (document.querySelector("form[data-dirty]")) { event.preventDefault(); event.returnValue = ""; }
});
window.addEventListener("hashchange", event => {
  if (login?.saving || !confirmLeavingSettings()) {
    const previous = new URL(event.oldURL).hash;
    window.history.replaceState(null, "", location.pathname + location.search + previous);
    return;
  }
  // 系统返回键、更换书签等入口也要关闭旧页弹窗并清掉临时登录内容。
  if (loginDialog.open) closeLogin();
  for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
  if (acceptAuthLink()) return;
  void showWorkspace();
});
initializeInterface();
initializeForms();
bindWorkspaceControls();
void initializePlatform();
