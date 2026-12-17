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

async function loadCatalog() {
  const moduleId = byId("module-select").value;
  const taskId = byId("task-select").value;
  if (platformUser) {
    catalog = await api("/api/catalog");
  } else {
    const [modules, tasks] = await Promise.all([api("/api/modules"), api("/api/tasks")]);
    catalog = modules.map(module => ({ ...module, tasks: tasks.filter(task => task.module_id === module.module_id)
      .map(task => ({ ...task, enabled: true })) }));
  }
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

function renderToday() {
  if (!platformUser || !todayReady) return;
  const now = new Date();
  byId("today-date").textContent = new Intl.DateTimeFormat("zh-CN", {timeZone:"Asia/Shanghai",month:"long",day:"numeric",weekday:"short"}).format(now);
  const board = byId("today-tasks");
  const expanded = new Set([...board.querySelectorAll("details[open]")].map(d => d.dataset.task));
  board.replaceChildren();
  for (const module of catalog) {
    const bindings = credentials.filter(binding => binding.module_id === module.module_id);
    const enabledBindings = new Set(bindings.filter(binding => binding.enabled).map(binding => binding.credential_id));
    for (const task of module.tasks) {
      if (!bindings.length) continue;
      const {states, issues, completed, status, rows: latest} = taskResult(task, bindings);
      const schedule = scheduledToday[task.task_id];
      const paused = !enabledBindings.size || !task.scheduled || !task.enabled || module.audience === "paused";
      const plan = schedule ? `${beijingClock.format(new Date(schedule.planned_at))} 定时 · ${statusLabels[schedule.status] || "待执行"}`
        : paused ? "定时已暂停" : !schedulerEnabled ? "定时服务未启动"
          : beijingClock.format(now) >= task.time ? `${task.time} 定时 · 尚未执行` : `${task.time} 定时 · 待执行`;
      const roleCount = states.reduce((n, s) => n + s.roles.length, 0);
      const roleDone = states.reduce((n, s) => n + s.done, 0);
      const roleProgress = task.supports_makeup && roleCount > 0 && states.every(s => s.roles.length);
      const progressText = roleProgress ? `已完成 ${roleDone}/${roleCount} 个角色` :
        enabledBindings.size ? `已完成 ${completed}/${enabledBindings.size} 个账号` : "账号已暂停";
      const detail = [progressText, plan,
        schedule?.notification_status === "failed" ? "微信通知发送失败" : ""].filter(Boolean).join(" · ");
      const actions = node("div", "", "actions");
      if (completed < enabledBindings.size && !issues.length) {
        const link = node("a", "查看待处理账号");
        link.href = "#accounts";
        link.addEventListener("click", () => {
          byId("module-select").value = module.module_id;
          chooseTasks(task.task_id);
        });
        actions.append(link);
      }
      if (latest.length) actions.append(button("查看记录", () => {
        byId("history-task").value = task.task_id;
        byId("history-failed").checked = issues.length > 0;
        byId("history-account").value = "";
        if (location.hash === "#history") void loadHistory();
        else location.hash = "#history";
      }));
      const row = adminRow(task.name, detail, actions, status);
      if (enabledBindings.size) {
        const progress = node("progress");
        progress.max = roleProgress ? roleCount : enabledBindings.size;
        progress.value = roleProgress ? roleDone : completed;
        progress.setAttribute("aria-label", task.name + (roleProgress ? "完成角色数" : "完成账号数"));
        row.firstElementChild.append(progress);
      }
      const feedback = node("p", taskMessages.get(task.task_id) || "", "notice error");
      feedback.setAttribute("role", "status");
      row.firstElementChild.append(feedback);
      if (task.supports_makeup && task.enabled && module.audience !== "paused" && status !== "running" &&
          states.some(s => s.eligible > 0 && (s.done || s.failed.length || schedule))) {
        actions.prepend(button("补签待处理角色", () => runMakeup(task, feedback), running || pending.size > 0));
      }
      const gaps = states.filter(s => s.missing.length && s.done && !s.failed.length);
      if (gaps.length) row.firstElementChild.append(node("p", gaps.map(s =>
        s.binding.name + " · " + s.missing.length + " 个角色待签到").join("；"), "muted"));
      if (issues.length) {
        const list = node("ul", "", "today-issues");
        for (const issue of issues.slice(0, 3)) {
          const issueText = [issue.credential_name, issue.summary].filter(Boolean).join(" · ");
          list.append(node("li", issueText));
        }
        if (issues.length > 3) list.append(node("li", `另有 ${issues.length - 3} 条异常，可查看记录。`));
        row.firstElementChild.append(list);
      }
      if (module.audience !== "paused") {
        const controls = node("details", "", "task-actions");
        controls.dataset.task = task.task_id;
        controls.open = expanded.has(task.task_id);
        const note = !schedulerEnabled ? "定时服务未启动，请联系管理员启动服务。"
          : !task.scheduled ? "管理员已暂停该计划。" : !enabledBindings.size ? "请先在账号设置中启用账号。" : "";
        const toggle = button(task.enabled ? "暂停我的任务" : "启用我的任务", async () => {
          toggle.disabled = true;
          taskMessages.delete(task.task_id);
          notice(feedback, "");
          try {
            await api(`/api/personal/tasks/${encodeURIComponent(task.task_id)}`, "PUT", { enabled: !task.enabled });
            await loadCatalog();
          } catch (error) {
            taskMessages.set(task.task_id, error.message);
            notice(feedback, error.message, true);
          } finally {
            toggle.disabled = false;
          }
        });
        controls.append(node("summary", "定时设置"), node("p", task.enabled ? "个人任务已启用" : "个人任务已暂停", "muted"));
        if (note) controls.append(node("p", note, "muted"));
        controls.append(toggle);
        actions.append(controls);
      }
      board.append(row);
    }
  }
  if (!board.children.length) {
    const intro = credentials.length
      ? empty("暂无可用任务", "请在账号页检查可用模块。")
      : empty("尚未绑定账号", "绑定后可以在这里查看定时计划和签到结果。");
    intro.append(button(credentials.length ? "查看账号" : "去绑定账号", () => { location.hash = "#accounts"; }));
    board.append(intro);
  }
}

function editBinding(credential) {
  const name = node("input");
  name.value = credential.name;
  name.required = true;
  name.maxLength = 80;
  const enabled = node("input");
  enabled.type = "checkbox";
  enabled.checked = credential.enabled;
  const fields = [settingField("账号备注", name), settingField("启用账号", enabled)];
  adminDialog("账号设置", settingForm(fields, "保存", async () => {
    await api(`/api/credentials/${encodeURIComponent(credential.credential_id)}`, "PATCH",
      { name: name.value, enabled: enabled.checked });
    byId("admin-dialog").close();
    await loadAccounts();
  }), button("解绑账号", () => unbindAccount(credential)));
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

function renderAccounts(revealRolesFor) {
  const module = activeModule();
  const task = activeTask();
  const visible = credentials.filter(binding => binding.module_id === module?.module_id);
  const unit = module?.account_unit || "账号";
  byId("accounts-title").textContent = module ? `${module.display_name}账号` : "绑定账号";
  byId("account-count").textContent = `${visible.length} 个账号`;
  byId("add-account").textContent = module ? `绑定${module.display_name}账号` : "绑定账号";
  byId("account-toolbar").hidden = !(visible.length || catalog.length > 1 || module?.tasks.length > 1);
  byId("run-all").disabled = !visible.some(binding => binding.enabled) || !task?.enabled || module?.audience === "paused" || running || pending.size > 0;
  byId("add-account").disabled = !module || module.audience === "paused" || running || pending.size > 0;
  const openRoleLists = new Set([...accounts.querySelectorAll("details[data-roles-for][open]")]
    .map(details => details.dataset.rolesFor));
  accounts.replaceChildren();
  if (!visible.length) {
    const placeholder = empty(module ? "还没有绑定账号" : "暂无开放的签到模块");
    placeholder.classList.add("panel");
    accounts.append(placeholder);
    return;
  }
  for (const credential of visible) {
    const id = credential.credential_id;
    const roles = profiles.filter((role) => role.credential_id === id);
    const card = node("article", "", "account-card");
    const heading = node("div", "", "card-heading");
    const identity = node("div");
    identity.append(node("h3", credential.name));
    const reason = roleMessages.get(id);
    const result = bindingResult(credential, roles,
      todayRuns.filter(row => row.credential_id === id && row.task_id === task?.task_id));
    const failure = result.failed[0];
    const recovering = reason?.error || Boolean(failure);
    const querying = pending.has(id);
    const accountState = !credential.enabled ? "已暂停" : querying ? "正在查询角色"
      : reason?.error ? "待处理" : !platformUser ? "" : !todayReady ? "正在更新"
      : result.status === "partial" ? "已完成 " + result.done + "/" + roles.length + (failure ? " · 有异常" : " 个角色")
      : failure ? "今日有异常" : result.status === "success" ? "今日已完成" : statusLabels[result.status];
    const stateClass = credential.enabled && querying ? "running" : credential.enabled && recovering ? "failed" : "";
    if (accountState) heading.append(node("span", accountState, `status ${stateClass}`));
    heading.prepend(identity);
    card.append(heading);
    const actions = node("div", "", "account-actions");
    const more = node("details", "", "account-more");
    const moreActions = node("div", "", "actions");
    const busy = running || pending.size > 0 || module.audience === "paused";
    const needsLogin = /登录已失效|更新登录/.test([reason?.message, failure?.summary, runMessages.get(id)?.message].join(" "));
    moreActions.append(
      button("账号设置", () => editBinding(credential), running || pending.size > 0),
    );
    const updateLogin = button("更新登录", () => openLogin(credential), busy || !credential.enabled);
    if (!needsLogin) moreActions.prepend(updateLogin);
    more.append(node("summary", "更多操作"), moreActions);
    const run = button("运行此账号", () => runCheckin(id), busy || !credential.enabled || !task?.enabled);
    actions.append(needsLogin ? updateLogin : run);
    if (needsLogin) moreActions.prepend(run);
    if (credential.module_id === "mihoyo") {
      actions.append(button(querying ? "查询中…" : "更新游戏角色", () => syncAccount(id), busy || !credential.enabled));
    }
    actions.append(more);
    const runFeedback = runMessages.get(id);
    const message = reason?.message || (!runFeedback && failure?.summary);
    if (message) {
      const messageIsError = reason ? reason.error : Boolean(failure);
      card.append(node("p", message, `account-feedback ${messageIsError ? "error" : ""}`));
    }
    if (roles.length > 0 && unit !== "账号") {
      const details = node("details");
      details.dataset.rolesFor = id;
      details.open = openRoleLists.has(id) || id === revealRolesFor;
      details.append(node("summary", `查看 ${roles.length} 个${unit}`));
      const list = node("ul", "", "role-list");
      for (const role of roles) {
        const row = node("li", "", "role");
        const { game_name: game, region, region_name: regionName } = role.metadata || {};
        row.append(node("strong", game || "游戏角色"), node("div", role.name));
        const location = node("div", "", "muted");
        if (regionName || region) location.append(document.createTextNode(`${regionName || region} · `));
        location.append(node("span", `UID ${role.external_uid}`, "uid"));
        row.append(location);
        if (todayReady && task && credential.enabled) {
          const state = result.byRole.get(role.account_id);
          row.append(node("span", state ? statusLabels[state.status] : "待签到", "status " + (state?.status || "pending")));
        }
        list.append(row);
      }
      details.append(list);
      card.append(details);
    }
    card.append(actions);
    if (runFeedback) {
      const feedback = node("div", "", "card-run-feedback");
      feedback.setAttribute("role", "status");
      renderRunFeedback(feedback, runFeedback);
      card.append(feedback);
    }
    accounts.append(card);
  }
}

async function loadAccounts() {
  accounts.setAttribute("aria-busy", "true");
  try {
    const [saved, roles] = await Promise.all([api("/api/credentials"), api("/api/accounts")]);
    if (platformRequiresLogin && !platformUser) return;
    credentials = saved;
    profiles = roles;
    const filter = byId("history-account");
    const selected = filter.value;
    filter.replaceChildren(new Option("全部账号", ""), ...saved.map(binding =>
      new Option(binding.name, binding.credential_id)));
    if (selected && !saved.some(binding => binding.credential_id === selected)) {
      filter.append(new Option("已解绑账号", selected));
    }
    filter.value = selected;
    renderAccounts();
    renderToday();
  } finally {
    accounts.setAttribute("aria-busy", "false");
  }
}

async function syncAccount(id, justSaved = false) {
  if (pending.has(id)) return;
  pending.add(id);
  roleMessages.delete(id);
  renderAccounts();
  const area = byId("account-status");
  notice(area, justSaved ? "登录已保存，正在确认绑定…" : "正在查询游戏角色…");
  let revealRolesFor;
  try {
    const { role_count: count, warning } = await api(`/api/credentials/${encodeURIComponent(id)}/sync`, "POST");
    if (warning) roleMessages.set(id, { message: warning, error: true });
    else if (!count) roleMessages.set(id, { message: "没有找到可执行的账号或角色。" });
    else if (!justSaved) roleMessages.set(id, { message: `已更新，共 ${count} 个游戏角色。` });
    if (!justSaved) revealRolesFor = id;
    notice(area, warning || (justSaved ? "绑定查询已完成。" : "游戏角色查询已完成。"), Boolean(warning));
  } catch (error) {
    roleMessages.set(id, { message: error.message, error: true });
    notice(area, justSaved ? `登录已保存。${error.message}` : error.message, true);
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
      renderAccounts(revealRolesFor);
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

function renderRunFeedback(panel, result) {
  const successes = result.items?.filter(item => item.status === "success").length || 0;
  panel.replaceChildren(node("div", "", "result-heading"));
  const heading = panel.firstElementChild;
  if (result.status) heading.append(stateLabel(result.status));
  heading.append(node("strong", result.status === "failed" && successes ? `部分完成 · ${successes} 项成功` : result.message));
  if (result.status === "failed" && successes) panel.append(node("p", result.message, "history-error"));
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
    summary.append(stateLabel(run.status));
    if (run.summary && !run.items.some(item => item.message === run.summary)) summary.append(node("p", run.summary));
    const meta = [run.credential_name, dateFormat.format(new Date(run.started_at))].filter(Boolean).join(" · ");
    detail.replaceChildren(node("p", meta, "muted"), summary);
    if (run.items.length) detail.append(itemList(run.items));
  } catch (error) {
    if (dialog.request === request) detail.replaceChildren(node("p", error.message, "status failed"));
  }
}

async function loadToday(request = workspaceRequest) {
  if (!platformUser) return;
  const [runs, scheduled] = await Promise.all([api("/api/runs?today=true"), api("/api/personal/scheduled-today")]);
  if (request !== workspaceRequest || !platformUser) return;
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

function scheduleIssueRow(issue) {
  const task = catalog.flatMap(module => module.tasks).find(task => task.task_id === issue.task_id);
  const detail = [dateFormat.format(new Date(issue.planned_at)), statusLabels[issue.status],
    issue.notification_status === "failed" ? "微信通知发送失败" : ""].filter(Boolean).join(" · ");
  return adminRow(task?.name || issue.task_id, detail);
}

async function loadScheduleIssues() {
  const details = byId("personal-schedule-issues");
  details.hidden = true;
  if (!platformUser) return;
  const issues = await api("/api/personal/schedule-issues");
  if (!platformUser) return;
  byId("personal-schedule-issue-list").replaceChildren(...issues.map(scheduleIssueRow));
  details.hidden = !issues.length;
  details.firstElementChild.textContent = `定时与通知异常（${issues.length}）`;
}

async function loadHistory(append = false) {
  const request = ++historyRequest;
  const pageSize = 20;
  if (!append) historyOffset = 0;
  const more = byId("history-more");
  const filter = byId("history-account");
  const historyTask = byId("history-task").value;
  const query = new URLSearchParams({ limit: pageSize + 1, offset: historyOffset });
  if (filter.value) query.set("credential_id", filter.value);
  if (historyTask) query.set("task_id", historyTask);
  if (byId("history-failed").checked) query.set("failed_only", "true");
  byId("refresh-history").disabled = true;
  more.disabled = true;
  history.setAttribute("aria-busy", "true");
  try {
    const runs = await api(`/api/runs?${query}`);
    if (request !== historyRequest) return;
    if (!append) history.replaceChildren();
    more.hidden = runs.length <= pageSize;
    if (!runs.length) history.append(empty("暂无运行记录"));
    for (const run of runs.slice(0, pageSize)) {
      const row = node("div", "", "history-row");
      const body = node("div", "", "history-row-body");
      const time = node("time", dateFormat.format(new Date(run.started_at)), "muted");
      time.dateTime = run.started_at;
      const task = catalog.flatMap(module => module.tasks).find(task => task.task_id === run.task_id);
      const line = node("div", "", "history-label");
      line.append(node("strong", task?.name || run.task_id), stateLabel(run.status));
      const meta = node("div", "", "history-meta muted");
      if (run.credential_name) meta.append(node("span", run.credential_name));
      meta.append(time);
      body.append(line, meta);
      if (["failed", "interrupted"].includes(run.status) && run.summary) body.append(node("p", run.summary, "history-error"));
      row.append(body, button("查看详情", () => showRun(run.run_id)));
      history.append(row);
    }
    historyOffset += Math.min(runs.length, pageSize);
  } catch (error) {
    if (request !== historyRequest) return;
    if (append) notice(byId("history-status"), error.message, true);
    else {
      more.hidden = true;
      history.replaceChildren(empty("运行记录读取失败", error.message));
    }
  } finally {
    if (request === historyRequest) {
      history.setAttribute("aria-busy", "false");
      byId("refresh-history").disabled = false;
      more.disabled = false;
    }
  }
}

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
  bindingModes.forEach((key) => {
    byId(`${key}-panel`).hidden = mode !== key;
    byId(`${key}-mode`)?.setAttribute("aria-pressed", String(mode === key));
  });
  notice(loginStatus, "");
}

function openLogin(credential = null) {
  const module = activeModule();
  if (!module) return;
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
    }
    return;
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
  byId("send-mihoyo-code").textContent = "重新发送验证码";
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
byId("history-account").addEventListener("change", () => void loadHistory());
byId("history-task").addEventListener("change", () => void loadHistory());
byId("history-failed").addEventListener("change", () => void loadHistory());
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
  roleMessages.clear();
  runMessages.clear();
  taskMessages.clear();
  for (const input of document.querySelectorAll("input, textarea")) input.value = "";
  for (const select of document.querySelectorAll("select")) select.replaceChildren();
  document.body.replaceChildren(node("p", "正在重新加载签到台…", "frame"));
  location.replace(location.pathname + (reason === "expired" ? "?expired=1" : reason === "updated" ? "?updated=1" : ""));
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
window.setInterval(() => void refreshVisible(), 10000);
byId("refresh-today").onclick = () => refreshVisible(true);
let registration = false;
let resetCode = "";
let captchaId = "";
let captchaGeneration = 0;
async function refreshCaptcha() {
  const generation = ++captchaGeneration;
  captchaId = "";
  byId("captcha-image").hidden = true;
  byId("captcha-answer").value = "";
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
  resetCode = "";
  byId("platform-name").required = true;
  byId("platform-name").hidden = false;
  byId("platform-name-label").hidden = false;
  registration = register;
  byId("auth-title").textContent = register ? "注册签到台" : "登录签到台";
  byId("auth-submit").textContent = register ? "注册并登录" : "登录";
  byId("auth-switch").textContent = register ? "已有账号，去登录" : "立即注册";
  byId("signup-check").hidden = !register;
  byId("captcha-answer").required = register;
  byId("platform-name").maxLength = register ? 16 : 40;
  byId("platform-name").minLength = register ? 3 : 0;
  byId("platform-password").maxLength = register ? 64 : 128;
  byId("password-hint").textContent = "用户名 3～16 个字符，密码 12～64 个字符";
  if (register) void refreshCaptcha();
  byId("password-hint").hidden = !register;
  byId("platform-password").autocomplete = register ? "new-password" : "current-password";
  byId("platform-password").minLength = register ? 12 : 0;
  notice(byId("auth-status"), "");
}

function acceptAuthLink() {
  const parameters = new URLSearchParams(location.hash.slice(1));
  const reset = parameters.get("reset");
  if (!reset) return false;
  window.history.replaceState(null, "", location.pathname);
  setAuthMode(false);
  byId("platform-auth").hidden = false;
  byId("workspace").hidden = true;
  byId("workspace-nav").hidden = true;
  byId("admin").hidden = true;
  if (byId("admin-dialog").open) byId("admin-dialog").close();
  if (reset) {
    resetCode = reset;
    byId("auth-title").textContent = "重置密码";
    byId("auth-submit").textContent = "保存新密码";
    byId("auth-switch").textContent = "返回登录";
    byId("platform-name").required = false;
    byId("platform-name").hidden = true;
    byId("platform-name-label").hidden = true;
    byId("password-hint").hidden = false;
    byId("platform-password").minLength = 12;
    byId("platform-password").maxLength = 64;
    byId("password-hint").textContent = "密码 12～64 个字符";
    byId("platform-password").autocomplete = "new-password";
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
  if (location.hash === "#history") useHistory(false);
  byId("notification-settings").hidden = !platformUser;
  byId("admin-link").hidden = !admin;
  byId("admin").hidden = !viewingAdmin;
  if (viewingAdmin) selectAdminView(panel || "admin-overview", false);
  const currentPage = viewingAdmin ? "#admin" : ["#accounts", "#history"].includes(location.hash)
    ? location.hash : platformUser ? "#today" : "#accounts";
  for (const id of ["today", "accounts", "history"]) byId(id).hidden = currentPage !== `#${id}`;
  byId("workspace-menu").open = false;
  if (currentPage === "#today") {
    todayReady = false;
    byId("today-tasks").replaceChildren();
    notice(byId("today-status"), "正在加载今日签到…");
  }
  window.scrollTo(0, 0);
  for (const link of byId("workspace-nav").querySelectorAll("a")) {
    if (link.hash === currentPage) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  }
  try {
    await loadCatalog();
    if (request !== workspaceRequest) return;
    if (viewingAdmin) {
      await refreshAdmin();
    } else {
      await loadAccounts();
      if (request !== workspaceRequest) return;
      if (currentPage === "#history") await Promise.all([loadHistory(), loadScheduleIssues()]);
      else await loadToday(request);
    }
  } catch (error) {
    if (request !== workspaceRequest) return;
    const statusId = viewingAdmin ? "admin-status" : currentPage === "#today" ? "today-status"
      : currentPage === "#history" ? "history-status" : "account-status";
    notice(byId(statusId), error.message, true);
  }
}

async function initializePlatform() {
  try {
    const mode = await api("/api/platform");
    platformRequiresLogin = mode.login_required;
    schedulerEnabled = mode.scheduler_enabled;
    if (mode.login_required) {
      try {
        platformUser = await api("/api/auth/me");
      } catch (error) {
        if (error.status !== 401) throw error;
        byId("platform-auth").hidden = false;
        setAuthMode(false);
        if (location.search === "?updated=1") {
          window.history.replaceState(null, "", location.pathname);
          notice(byId("auth-status"), "账号信息已更新，请使用最新的用户名和密码重新登录。");
        } else if (location.search === "?expired=1") {
          window.history.replaceState(null, "", location.pathname + location.hash);
          notice(byId("auth-status"), "签到台登录已过期，请重新登录。", true);
        }
      }
      if (acceptAuthLink() || !platformUser) return;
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

async function inspectPlatformUser(id, focusBinding = "") {
  try {
    const data = await api(`/api/admin/users/${encodeURIComponent(id)}`);
    const taskName = taskId => catalog.flatMap(module => module.tasks).find(task => task.task_id === taskId)?.name || taskId;
    const runRow = run => adminRow(taskName(run.task_id),
      [dateFormat.format(new Date(run.started_at)), ["failed", "interrupted"].includes(run.status) ? run.summary : ""].filter(Boolean).join(" · "),
      button("详情", () => showRun(run.run_id, id)), run.status);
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
        const status = failure || latest;
        const details = node("details", "", "binding-details");
        const label = [binding.name, binding.enabled ? "已启用" : "已暂停", `${roles.length} 个角色`,
          status ? statusLabels[status.status] : "暂无运行"].join(" · ");
        details.append(node("summary", label));
        if (failure) details.append(node("p", failure.summary, "history-error"));
        for (const role of roles) {
          details.append(node("p", [role.metadata.game_name, role.name, role.metadata.region_name, role.external_uid]
            .filter(Boolean).join(" · "), "muted"));
        }
        details.append(...runs.map(runRow));
        details.open = binding.credential_id === focusBinding;
        bindings.push(details);
      }
    }
    const diagnostics = node("details", "", "binding-details");
    diagnostics.append(node("summary", "定时与通知异常"));
    if (!data.schedule_issues.length) diagnostics.append(node("p", "最近 7 天无定时或通知异常。", "muted"));
    diagnostics.append(...data.schedule_issues.map(scheduleIssueRow));
    const notifications = fold("最近通知", (data.notifications || []).length
      ? data.notifications.map(r => adminRow(taskLabel(r.task_id), stamp(r.updated * 1000) + " · " + deliveryLabels[r.state]))
      : [node("p", "最近 7 天暂无定时通知。", "muted")]);
    const unboundRuns = data.runs.filter(run => !data.bindings.some(binding => binding.credential_id === run.credential_id));
    const olderDetails = node("details", "", "binding-details");
    if (unboundRuns.length) olderDetails.append(node("summary", "其他运行记录"), ...unboundRuns.map(runRow));
    const reset = button("生成密码重置链接", async () => {
      reset.disabled = true;
      try {
        const result = await api(`/api/admin/users/${encodeURIComponent(id)}/reset`, "POST");
        const link = new URL(location.pathname, location.origin);
        link.hash = "reset=" + encodeURIComponent(result.code);
        adminDialog("重置密码", node("p", "链接有效期为 24 小时，由用户本人设置新密码。", "muted"),
          copyField("reset-link", "重置链接", link.href));
      } catch (error) {
        adminDialog("重置密码", node("p", error.message, "status failed"));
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
          await Promise.all([refreshAdmin(), inspectPlatformUser(id)]);
        } catch (error) {
          notice(feedback, error.message, true);
        } finally {
          confirm.disabled = false;
        }
      });
      const feedback = node("p", "", "notice");
      feedback.setAttribute("role", "status");
      adminDialog(title, node("p", enabled
        ? "该用户可以重新登录，定时任务也会按原有设置继续运行。"
        : "该用户会退出登录，后续定时任务将暂停。", "muted"),
      confirm, feedback, button("返回", () => inspectPlatformUser(id)));
    });
    const actions = node("div", "", "actions");
    actions.append(reset, access);
    const adminActions = node("details", "", "binding-details");
    adminActions.append(node("summary", "访问与密码"), actions);
    adminDialog(data.user.username, node("p", data.user.enabled ? "可访问" : "已暂停", "muted"),
      node("p", ["注册", data.user.registered_at ? dateFormat.format(new Date(data.user.registered_at * 1000)) : "无历史时间",
        " · 最近登录", data.user.last_login ? dateFormat.format(new Date(data.user.last_login * 1000)) : "暂无记录"].join(" "), "muted"),
      ...(bindings.length ? bindings : [node("p", "暂无绑定账号", "muted")]), diagnostics, notifications,
      ...(unboundRuns.length ? [olderDetails] : []), ...(data.user.role === "user" ? [adminActions] : []));
    byId("admin-dialog").classList.add("user-drawer");
    if (focusBinding) byId("admin-dialog-body").querySelector(".binding-details[open]")?.scrollIntoView({block:"nearest"});
  } catch (error) {
    notice(byId("admin-status"), error.message, true);
  }
}

let userRequest = 0;
async function refreshUsers() {
  const seq = ++userRequest;
  const count = byId("user-count");
  const list = byId("admin-users");
  count.textContent = "正在查找…";
  try {
    const query = encodeURIComponent(byId("user-query").value.trim());
    const allUsers = await api("/api/admin/users?q=" + query);
    const affected = new Set((protection?.issues || []).map(issue => issue.user_id));
    const users = allUsers.filter(user => userScope === "issues" ? affected.has(user.id)
      : userScope === "paused" ? !user.enabled : true);
    if (seq !== userRequest) return;
    count.textContent = users.length ? "共 " + users.length + " 位用户" : "没有匹配的用户，请换个关键词。";
    list.replaceChildren(...users.map(user => {
      const last = user.last_login ? dateFormat.format(new Date(user.last_login * 1000)) : "暂无记录";
      const row = adminRow(user.username, user.binding_count + " 个绑定 · 最近登录 " + last,
        button("查看资料", () => inspectPlatformUser(user.id)));
      if (affected.has(user.id)) row.querySelector(".history-label").append(node("span", "有异常", "status failed"));
      if (user.role === "admin" || !user.enabled) row.querySelector(".history-label").append(
        node("span", user.enabled ? "管理员" : "已暂停", "status"));
      return row;
    }));
  } catch (error) {
    if (seq === userRequest) { list.replaceChildren(); count.textContent = error.message; }
  }
}

async function refreshAdmin() {
  const refresh = byId("refresh-admin");
  refresh.disabled = true;
  refresh.textContent = "刷新中…";
  try {
    const [limits, mode] = await Promise.all([api("/api/admin/protection"), api("/api/platform")]);
    schedulerEnabled = mode.scheduler_enabled;
    protection = limits;
    renderProtection(limits);
    renderSchedules();
    if (!byId("admin-users-panel").hidden) await refreshUsers();
    notice(byId("admin-status"), "");
  } catch (error) {
    notice(byId("admin-status"), error.message, true);
  } finally {
    refresh.disabled = false;
    refresh.textContent = "刷新";
  }
}

function settingForm(fields, save, onSave) {
  const form = node("form", "", "form-fields");
  const feedback = node("p", "", "notice");
  feedback.setAttribute("role", "status");
  const submit = node("button", save, "primary");
  submit.type = "submit";
  form.append(...fields, feedback, submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    submit.disabled = true;
    submit.textContent = "保存中…";
    notice(feedback, "");
    try {
      await onSave(feedback);
    } catch (error) {
      notice(feedback, error.message, true);
    } finally {
      submit.disabled = false;
      submit.textContent = save;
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
  byId("refresh-admin").hidden = !["admin-overview", "admin-operations"].includes(panelId);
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

function renderSchedules() {
  if (!protection) return;
  const list = byId("schedule-list");
  list.replaceChildren();
  byId("scheduler-status").textContent = schedulerEnabled
    ? "定时服务已开启 · 北京时间"
    : "定时服务尚未开启。仍可保存计划时间 · 北京时间";
  for (const module of catalog) {
    const group = node("div", "", "schedule-group");
    const info = protection.modules.find(m => m.id === module.module_id);
    if (!info) continue;
    const heading = adminRow(module.display_name, modes[info.audience], button("设置权限", () => moduleSettings(info)));
    heading.classList.add("schedule-module");
    group.append(heading, fold("使用名额", [capacity(info)]));
    for (const task of module.tasks) {
      const plan = protection.plans?.[task.task_id];
      const detail = task.scheduled && module.audience !== "paused"
        ? "每日 " + task.time + (plan?.next && schedulerEnabled ? " · 下次 " + stamp(plan.next) : "")
        : task.time + " · 已暂停";
      group.append(adminRow(task.name, detail, button("设置时间", () => {
        const clock = node("input");
        clock.type = "text";
        clock.required = true;
        clock.id = "schedule-time";
        clock.maxLength = 5;
        clock.autocomplete = "off";
        clock.setAttribute("aria-describedby", "schedule-time-hint");
        clock.value = task.time;
        const hint = node("p", "输入 24 小时时间，例如 07:15。已执行过的任务会在下一个计划日使用新时间。", "muted");
        hint.id = "schedule-time-hint";
        const enabled = node("input");
        enabled.type = "checkbox";
        enabled.checked = task.scheduled;
        const fields = [settingField("每日运行时间（北京时间）", clock), hint, settingField("启用定时执行", enabled)];
        adminDialog(task.name, settingForm(fields, "保存调度", async () => {
          const match = /^([01]?[0-9]|2[0-3])[:：]([0-5][0-9])$/.exec(clock.value.trim());
          if (!match) {
            clock.focus();
            throw new Error("请输入有效的北京时间，例如 07:15。");
          }
          const time = `${match[1].padStart(2, "0")}:${match[2]}`;
          await api(`/api/admin/schedules/${encodeURIComponent(task.task_id)}`, "PUT",
            { time, enabled: enabled.checked, expected_time: task.time, expected_enabled: task.scheduled });
          await loadCatalog();
          renderSchedules();
          byId("admin-dialog").close();
          notice(byId("schedule-feedback"), `已保存 · ${task.name} · ${time}${enabled.checked ? "" : " · 定时已暂停"}`);
        }));
      })));
    }
    group.append(fold("运行情况", module.tasks.map(task => {
      const info = protection.plans?.[task.task_id];
      const summary = Object.entries(info?.today || {}).map(([key,count]) => statusLabels[key] + " " + count).join(" · ");
      return adminRow(task.name, (info?.last ? "最近计划 " + stamp(info.last.planned_at) : "暂无执行记录") +
        (summary ? " · 今日 " + summary : ""));
    })));
    list.append(group);
  }
}

async function showNotificationSettings() {
  const status = byId("platform-status");
  try {
    const config = await api("/api/personal/notification");
    const token = node("input");
    token.type = "password";
    token.maxLength = 256;
    token.autocomplete = "new-password";
    token.placeholder = config.configured ? "已绑定，留空保留现有码" : "粘贴你的个人推送码";
    const mode = node("select");
    mode.replaceChildren(new Option("仅失败时推送", "failure"), new Option("每次都推送", "always"), new Option("关闭推送", "off"));
    mode.value = config.mode;
    const help = node("a", "打开 PushPlus 个人中心");
    help.href = "https://www.pushplus.plus/uc-account.html";
    help.target = "_blank";
    help.rel = "noopener noreferrer";
    const feedback = node("p", "", "notice");
    feedback.setAttribute("role", "status");
    const fields = [settingField("PushPlus 推送码", token), help, settingField("发送条件", mode)];
    const form = settingForm(fields, "保存设置", async message => {
      const saved = await api("/api/personal/notification", "PUT", { mode: mode.value, token: token.value || null });
      token.value = "";
      welcomeInfo = undefined;
      token.placeholder = saved.configured ? "已绑定，留空保留现有码" : "粘贴你的个人推送码";
      test.disabled = !saved.configured;
      remove.disabled = !saved.configured;
      notice(message, "已保存");
    });
    const test = button("发送测试", async () => {
      test.disabled = true;
      try {
        const result = await api("/api/personal/notification/test", "POST");
        notice(feedback, result.message);
      } catch (error) {
        notice(feedback, error.message, true);
      } finally {
        test.disabled = false;
      }
    }, !config.configured);
    const remove = button("解除绑定", async () => {
      try {
        await api("/api/personal/notification", "DELETE");
        token.value = "";
        welcomeInfo = undefined;
        token.placeholder = "粘贴你的个人推送码";
        test.disabled = true;
        remove.disabled = true;
        notice(feedback, "已解除绑定");
      } catch (error) {
        notice(feedback, error.message, true);
      }
    }, !config.configured);
    const actions = node("div", "", "actions");
    actions.append(test, remove);
    adminDialog("微信通知", form, actions, feedback);
  } catch (error) {
    notice(status, error.message, true);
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
  const password = byId("platform-password");
  const data = { username: byId("platform-name").value, password: password.value };
  if (registration) {
    if (!captchaId) return notice(byId("auth-status"), "请先获取图形验证码", true);
    data.challenge = captchaId;
    data.answer = byId("captcha-answer").value;
  }
  byId("auth-submit").disabled = true;
  try {
    if (resetCode) {
      await api("/api/auth/reset", "POST", { code: resetCode, password: password.value });
      setAuthMode(false);
      notice(byId("auth-status"), "密码已更新，请登录。");
      return;
    }
    platformUser = await api(registration ? "/api/auth/register" : "/api/auth/login", "POST", data);
    sessionChannel?.postMessage("changed");
    byId("platform-login").reset();
    setAuthMode(false);
    showWorkspace();
  } catch (error) {
    notice(byId("auth-status"), error.message, true);
  } finally {
    if (registration && !platformUser) void refreshCaptcha();
    password.value = "";
    byId("auth-submit").disabled = false;
  }
});
byId("auth-switch").addEventListener("click", () => setAuthMode(!resetCode && !registration));
byId("module-select").addEventListener("change", () => chooseTasks());
byId("task-select").addEventListener("change", () => renderAccounts());
byId("notification-settings").addEventListener("click", () => {
  byId("workspace-menu").open = false;
  void showNotificationSettings();
});
byId("profile-settings").addEventListener("click", () => {
  byId("workspace-menu").open = false;
  if (!platformUser) return;
  const username = Object.assign(node("input"), {
    value: platformUser.username, required: true, autocomplete: "username",
    maxLength: Math.max(16, platformUser.username.length), minLength: 3
  });
  const passwordField = (current = false) => Object.assign(node("input"), {
    type: "password", autocomplete: current ? "current-password" : "new-password",
    required: current, maxLength: current ? 128 : 64
  });
  const current = passwordField(true);
  const next = passwordField();
  const confirm = passwordField();
  next.placeholder = "不修改密码请留空";
  const form = settingForm([
    settingField("签到台用户名", username),
    settingField("当前密码", current),
    settingField("新密码（12～64 个字符）", next),
    settingField("确认新密码", confirm),
    node("p", "保存后所有设备需重新登录。已绑定的账号和定时任务不变。", "muted")
  ], "保存并重新登录", async () => {
    if (next.value !== confirm.value) throw new Error("两次输入的新密码不一致");
    if (next.value && Array.from(next.value).length < 12) throw new Error("新密码至少需要 12 个字符");
    const changes = { current_password: current.value };
    if (username.value.trim() !== platformUser.username) changes.username = username.value.trim();
    if (next.value) changes.new_password = next.value;
    if (!changes.new_password && changes.username === undefined) throw new Error("请修改用户名或填写新密码");
    await api("/api/auth/profile", "PUT", changes);
    sessionChannel?.postMessage("changed");
    expireSession("updated");
  });
  adminDialog("账号与安全", form);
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
byId("refresh-admin").onclick = refreshAdmin;
for (const control of adminViews) {
  control.addEventListener("click", () => showAdminPanel(control.dataset.adminView));
}
document.addEventListener("click", event => {
  if (!byId("workspace-menu").contains(event.target)) byId("workspace-menu").open = false;
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && byId("workspace-menu").open) {
    byId("workspace-menu").open = false;
    byId("workspace-menu").querySelector("summary").focus();
  }
});
const modes = { all: "正常开放", existing: "暂停新增用户", selected: "指定用户", admin: "仅管理员", paused: "暂停服务" };
let protection;

function numberFields(entries, values) {
  const group = node("div", "", "policy-grid");
  const controls = {};
  for (const [key, [label, min, max]] of Object.entries(entries)) {
    const input = node("input");
    Object.assign(input, { type: "number", min, max, required: true, value: values[key] });
    controls[key] = input;
    group.append(settingField(label, input));
  }
  return { group, read: () => Object.fromEntries(Object.entries(controls).map(([k, input]) => [k, input.valueAsNumber])) };
}

async function moduleMembers(module) {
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
    each: ["每人绑定上限",1,100] }, module.quota);
  adminDialog(module.name, settingForm([settingField("开放范围", picker), fields.group,
    node("p", "人数按绑定用户去重，含管理员。降低上限不会删除现有账号。", "muted")], "保存设置", async () => {
    await api("/api/admin/limits/" + encodeURIComponent(module.id), "PUT", { audience: picker.value, quota: fields.read(), expected_audience: module.audience, expected_quota: module.quota });
    await loadCatalog();
    await refreshAdmin();
    byId("admin-dialog").close();
  }), button("管理用户权限", () => {
    if ((picker.value !== module.audience || Object.entries(fields.read()).some(([k,v]) => module.quota[k] !== v))
        && !window.confirm("模块设置尚未保存。放弃修改并查看用户权限？")) return;
    void moduleMembers(module);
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
  item.append(node("span", title), node("strong", String(value)), node("span", detail, "muted"));
  return item;
}

function renderOverview(data) {
  const { policy, results, issues } = data;
  const warning = data.protected || data.registration_protected || policy.maintenance;
  const mode = data.protected ? "资源保护中" : policy.maintenance ? "维护中" :
    data.registration_protected ? "注册保护中" :
    !policy.registration ? "注册已关闭" : data.users >= policy.users ? "注册已满" :
    data.today >= policy.daily ? "今日名额已满" : "开放注册";
  const head = node("div", "", "overview-title");
  head.append(node("h2", "今日概览"), node("span", mode, "status " + (warning ? "partial" : "success")));
  const metrics = node("div", "", "metrics");
  const attention = issues.length + Number(Boolean(data.protected)) + Number(Boolean(data.registration_protected))
    + Number(Boolean(policy.maintenance)) + Number(!schedulerEnabled);
  const pendingMetric = button("", () => {
    const target = byId("admin-overview").querySelector(".issue-group, .notice.error");
    if (!target) return;
    if (target.tagName === "DETAILS") target.open = true;
    target.scrollIntoView({block:"center"});
  });
  pendingMetric.className = "metric" + (attention ? " attention" : "");
  pendingMetric.disabled = !attention;
  pendingMetric.append(node("span","待处理"), node("strong",String(attention)),
    node("span",attention ? "查看异常" : "暂无异常","muted"));
  metrics.append(metric("定时成功", results.success || 0, "查看模块", "admin-schedules"), pendingMetric,
    metric("平台用户", data.users + " / " + policy.users, "今日新增 " + data.today + " 人", "admin-users-panel"),
    metric("执行中", data.active, data.queued + " 个排队中", "admin-operations"));
  const root = byId("admin-overview");
  const openModules = new Set([...root.querySelectorAll("details[open]")].map(item => item.dataset.module));
  root.replaceChildren(head, metrics);
  if (attention) root.append(node("h3", "需要处理"));
  else root.append(node("p", "✓ 系统运行正常 · 定时服务已启动", "overview-ok"));
  if (data.protected) root.append(node("p","资源保护期间暂停注册、新增绑定和手动执行。","notice error"));
  if (data.registration_protected) root.append(node("p","注册请求过多，暂时停止新用户注册。","notice error"));
  if (policy.maintenance) root.append(node("p","维护中，普通用户访问与定时任务已暂停。","notice error"));
  if (!schedulerEnabled) root.append(node("p","定时服务尚未启动，保存的计划暂不会执行。","notice error"));
  problemGroups(issues, root);
  root.append(node("h3", "模块使用情况"));
  for (const m of data.modules) {
    const row = node("details", "", "module-usage");
    row.dataset.module = m.id;
    row.open = openModules.has(m.id);
    const summary = node("summary");
    const full = m.usage.people >= m.quota.people || m.usage.total >= m.quota.total;
    const times = catalog.find(mod => mod.module_id === m.id)?.tasks.filter(t => t.scheduled).map(t => t.time) || [];
    const text = [modes[m.audience], full ? "已满" : "", m.audience !== "paused" ? times.join(" / ") : ""].filter(Boolean);
    summary.append(node("strong", m.name), node("span", text.join(" · "), full ? "status partial" : "muted"));
    row.append(summary, capacity(m), button("管理模块", () => moduleSettings(m)));
    root.append(row);
  }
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
  const policy = data.policy;
  renderOverview(data);
  renderPlatformForms(data);
  renderOperations(data);
}

function renderOperations(data) {
  const root = byId("admin-operations");
  const mb = (data.db_bytes / 1048576).toFixed(2);
  root.replaceChildren(node("h2", "运行维护"),
    adminRow("定时服务 · " + (schedulerEnabled ? "运行中" : "未启动"), "最近检查 " + stamp(data.checked)),
    adminRow("当前任务", data.active + " 个执行中 · " + data.queued + " 个排队中 · " + data.pending_push + " 条通知待处理"),
    auditFold("通知记录", "/api/admin/notifications", "admin"),
    auditFold("管理员操作 · 最近 7 天", "/api/admin/actions", "audit"),
    fold("数据维护 · " + mb + " MB", [adminRow("最近 7 天 · " + data.run_count + " 条运行记录", "最近清理 " + stamp(data.pruned))]),
    fold("保护记录 · 最近 10 条", data.events.length ? data.events.map(e => adminRow(e.message, stamp(e.at * 1000))) : [node("p", "暂无保护记录", "muted")]));
}

byId("admin-dialog").addEventListener("close", () => byId("admin-dialog-body").replaceChildren());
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
window.addEventListener("hashchange", () => {
  if (!confirmLeavingSettings()) {
    window.history.replaceState(null, "", "#admin-platform");
    return;
  }
  if (acceptAuthLink()) return;
  void showWorkspace();
});
bindWorkspaceControls();
void initializePlatform();
