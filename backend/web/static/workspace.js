"use strict";

// 只使用 DOM 节点构造折叠区，保持管理端和用户端的键盘操作一致。
function fold(title, children, open = false) {
  const details = node("details", "", "section-fold");
  details.open = open;
  details.append(node("summary", title), ...children);
  return details;
}

const groupFields = {
  registration: ["注册与容量", { users: ["用户总上限",1,500], daily: ["每日新增上限",1,500] }, "registration", "开放注册"],
  security: ["注册与短信保护", {
    per_ip: ["每个 IP 每日注册",1,100], failures: ["10 分钟失败上限",2,30],
    ban_minutes: ["限制注册时长（分钟）",1,240], sms: ["每个手机号每日短信",1,20]
  }],
  cooldown: ["操作间隔", {
    manual: ["单账号间隔（秒）",10,3600], batch: ["批量间隔（秒）",30,3600], sync: ["刷新角色间隔（秒）",30,3600]
  }],
  resources: ["负载与维护", { workers: ["并发任务上限",1,3], queue: ["定时队列上限",1,100] },
    "maintenance", "维护模式（暂停普通用户访问和定时任务）"]
};

function confirmLeavingSettings(root = document) {
  if (root.querySelector("form[data-saving]")) return false;
  const dirty = root.querySelectorAll("form[data-dirty]");
  if (!dirty.length) return true;
  if (!window.confirm("有修改尚未保存。确认放弃修改？")) return false;
  for (const form of dirty) form.restore();
  return true;
}

function renderPlatformForms(data) {
  const root = byId("admin-platform");
  const { policy } = data;
  const selected = location.hash === "#admin-security" ? "security" : "";
  const choices = [];
  for (const [key, [title, entries, flag, label]] of Object.entries(groupFields)) {
    const fields = numberFields(entries, policy, { users:data.users, daily:data.today });
    const controls = [fields.group];
    const toggle = node("input");
    if (flag) {
      toggle.type = "checkbox";
      toggle.checked = policy[flag];
      controls.unshift(settingField(label, toggle));
    }
    if (key === "security") controls.push(node("p", "注册异常只暂停新注册，持续 30 分钟。", "muted"));
    if (key === "resources") controls.push(node("p", "资源不足时暂停注册、新增绑定和手动执行 30 分钟。", "muted"));
    const read = () => ({ ...fields.read(), ...(flag ? { [flag]: toggle.checked } : {}) });
    const form = settingForm(controls, "保存" + title, async feedback => {
      const changes = read();
      if (changes.maintenance && !policy.maintenance && !window.confirm("维护期间普通用户不能登录，定时任务暂停。确认开启？")) return;
      await savePolicySection(data, key, changes);
      form.restore();
      renderOverview(data);
      notice(feedback, "已保存");
    });
    watchChanges(form, () => Object.entries(read()).some(([k,v]) => policy[k] !== v), () => {
      if (flag) toggle.checked = policy[flag];
      fields.reset();
    });
    choices.push({
      key, title, meta: {registration:"注册开关与用户上限",security:"注册频率与验证码",cooldown:"签到与角色刷新",resources:"队列与维护模式"}[key],
      show(panel) { panel.append(form); }
    });
  }
  renderPanes(root, "平台设置", choices, null, selected);
}

async function savePolicySection(data, key, changes) {
  const delta = Object.fromEntries(Object.entries(changes).filter(([k,v]) => data.policy[k] !== v));
  if (!Object.keys(delta).length) return;
  const saved = await api("/api/admin/protection", "PATCH", {
    section: key, changes: delta, version: data.versions[key]
  });
  data.versions[key] = saved.version;
  Object.assign(data.policy, delta);
}

// 每个角色单独取当日最新结果，补签的小批次不能覆盖其他角色的成功记录。
function bindingResult(binding, roles, rows) {
  const recent = new Map();
  for (const row of rows) {
    if (!recent.has(row.account_id)) recent.set(row.account_id, row);
  }
  const targets = roles.map(role => recent.get(role.account_id));
  const discovery = rows.find(row => !row.account_id && row.batch_id === rows[0]?.batch_id);
  const relevant = [...targets.filter(Boolean), discovery].filter(Boolean);
  const failed = relevant.filter(row => ["failed","interrupted"].includes(row.status));
  const done = targets.filter(row => row?.status === "success").length;
  const missing = roles.filter((_, i) => !targets[i]);
  const busy = relevant.some(row => row.status === "running");
  const status = !binding.enabled ? "paused" : busy ? "running"
    : failed.length ? (done ? "partial" : "failed")
    : roles.length && done === roles.length ? "success"
    : done ? "partial" : missing.length ? "pending"
    : relevant.length && relevant.every(row => row.status === "skipped") ? "skipped" : "pending";
  const excluded = new Set(rows.filter(row => row.status !== "failed").map(row => row.account_id));
  const eligible = roles.filter(role => !excluded.has(role.account_id)).length;
  return { status, failed, done, missing, roles, busy, binding, eligible, byRole: recent };
}

function taskResult(task, bindings) {
  const rows = todayRuns.filter(row => row.task_id === task.task_id);
  const states = bindings.filter(b => b.enabled).map(b => bindingResult(b,
    profiles.filter(role => role.credential_id === b.credential_id),
    rows.filter(row => row.credential_id === b.credential_id)));
  const issues = states.flatMap(s => s.failed);
  const completed = states.filter(s => s.status === "success").length;
  const done = states.some(s => s.done);
  const status = scheduledToday[task.task_id]?.status === "running" || states.some(s => s.busy) ? "running"
    : !states.length ? "paused" : completed === states.length ? "success" : done ? "partial"
    : issues.length ? "failed" : states.every(s => s.status === "skipped") ? "skipped" : "pending";
  return { states, issues, completed, status, rows };
}

function beijingDay() {
  return new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(new Date());
}

let lastUpdate = 0, loadedDay = "", refreshing = false;
async function refreshVisible(force = false) {
  if (!platformUser || document.hidden || refreshing || running || pending.size ||
      document.querySelector("dialog[open]") || byId("workspace").hidden ||
      (byId("today").hidden && byId("accounts").hidden)) return;
  if (!force && document.querySelector(".panes :active, .toolbar select:focus")) return;
  const request = workspaceRequest;
  const busy = Object.values(scheduledToday).some(s => s.status === "running") || todayRuns.some(r => r.status === "running");
  const midnight = loadedDay !== beijingDay();
  if (!force && !midnight && Date.now() - lastUpdate < (busy ? 9500 : 115000)) return;
  refreshing = true;
  byId("refresh-today").disabled = true;
  try {
    if (midnight) {
      todayReady = false;
      todayRuns = [];
      scheduledToday = {};
      runMessages.clear();
      taskMessages.clear();
      byId("today-tasks").replaceChildren();
      notice(byId("today-status"), "正在更新今日签到…");
    }
    const mode = await api("/api/platform");
    if (request !== workspaceRequest) return;
    schedulerEnabled = mode.scheduler_enabled;
    if (force || midnight || busy || Date.now() - lastUpdate >= 115000) {
      await loadCatalog();
      if (request !== workspaceRequest) return;
      await loadAccounts();
    }
    await loadToday(request);
  } catch (error) {
    if (request === workspaceRequest) notice(byId("today-status"), "更新失败：" + error.message, true);
  } finally {
    refreshing = false;
    if (platformUser) byId("refresh-today").disabled = false;
  }
}

const deliveryLabels = {pending:"待提交", sending:"提交中", retry:"等待重试", accepted:"已提交",
  failed:"提交失败", cancelled:"已取消"};
const taskLabel = id => catalog.flatMap(m => m.tasks).find(t => t.task_id === id)?.name || id;
const stamp = value => value ? dateFormat.format(new Date(value)) : "暂无记录";

function logViewer(path, kind, failed = false) {
  const root = node("div", "", "log-viewer");
  const list = node("div");
  const status = node("p", "", "notice");
  status.setAttribute("role", "status");
  const filter = node("input");
  filter.type = "checkbox";
  filter.checked = failed;
  let offset = 0, generation = 0;
  const more = button("加载更多", () => load(true));
  more.hidden = true;
  async function load(append = false, preserve = false) {
    const current = ++generation;
    const size = preserve ? Math.max(20,offset) : 20;
    const start = append ? offset : 0;
    if (!append && !preserve) { list.replaceChildren(); offset = 0; more.hidden = true; }
    more.disabled = true;
    list.setAttribute("aria-busy","true");
    notice(status, "");
    try {
      const rows = [];
      let hasMore = false;
      do {
        const page = await api(path + (path.includes("?") ? "&" : "?") + "offset=" + (start + rows.length) + "&failed=" + filter.checked);
        if (current !== generation || !platformUser) return;
        rows.push(...page.slice(0,20));
        hasMore = page.length > 20;
      } while (rows.length < size && hasMore);
      if (!append) list.replaceChildren();
      if (!rows.length && !start) list.append(empty(filter.checked ? "最近 7 天没有失败通知" : "最近 7 天暂无记录"));
      for (const r of rows) {
        if (kind === "audit") {
          list.append(adminRow(r.action, [r.target, r.username, stamp(r.created * 1000)].filter(Boolean).join(" · ")));
        } else {
          const tag = deliveryLabels[r.state] || r.state;
          const name = (kind === "admin" ? r.username + " · " : "") + taskLabel(r.task_id);
          const row = adminRow(name, [r.day, statusLabels[r.result], r.attempts ? "尝试 " + r.attempts + " 次" : "", stamp(r.updated * 1000)]
            .filter(Boolean).join(" · "), node("span", tag, "status " + (["failed","retry"].includes(r.state) ? "failed" : "")));
          list.append(row);
        }
      }
      offset = start + rows.length;
      more.hidden = !hasMore;
    } catch (error) {
      if (current === generation) { notice(status, error.message, true); more.hidden = true; }
    } finally {
      if (current === generation) {
        more.disabled = false;
        list.setAttribute("aria-busy","false");
      }
    }
  }
  if (kind !== "audit") {
    const note = node("p","最近 7 天 · 已提交表示推送服务已接收，送达请以微信为准。","muted");
    const label = node("label");
    label.append(filter, "仅看失败");
    root.append(note, label);
    filter.onchange = () => load();
  }
  root.refresh = () => load(false,true);
  root.append(status, list, more);
  void load();
  return root;
}

function useHistory(push) {
  byId("push-log").hidden = !push;
  byId("checkin-log").hidden = push;
  for (const [i,btn] of [...byId("history-switch").children].entries()) btn.setAttribute("aria-pressed", String(i === Number(push)));
  if (push) {
    const root = byId("push-log");
    if (root.firstElementChild) void root.firstElementChild.refresh();
    else root.append(logViewer("/api/personal/notifications", "personal"));
  }
}
let userScope = "all";
function bindWorkspaceControls() {
  for (const [i,btn] of [...byId("history-switch").children].entries()) btn.onclick = () => useHistory(i === 1);
  for (const btn of byId("user-scope").children) btn.onclick = () => {
    userScope = btn.dataset.scope;
    for (const item of byId("user-scope").children) item.setAttribute("aria-pressed", String(item === btn));
    void refreshUsers();
  };
}

function auditFold(title, path, kind) {
  const area = node("div");
  const details = fold(title, [area]);
  details.dataset.fold = kind;
  details.addEventListener("toggle", () => {
    if (details.open && !area.childElementCount) area.append(logViewer(path, kind));
  });
  return details;
}

function problemGroups(issues, root) {
  const kinds = {login:"登录失效", run:"账号执行异常", schedule:"定时任务异常", notification:"通知提交失败"};
  for (const [kind, label] of Object.entries(kinds)) {
    const matches = issues.filter(r => r.kind === kind);
    if (!matches.length) continue;
    const rows = matches.map(issue => {
      const action = kind === "notification" ? button("查看通知", () =>
        adminDialog("通知提交失败", logViewer("/api/admin/notifications?owner=" + encodeURIComponent(issue.user_id), "admin", true)))
        : button("查看用户", () => inspectPlatformUser(issue.user_id, issue.credential_id));
      return adminRow(["用户 " + issue.username, issue.binding && "账号 " + issue.binding].filter(Boolean).join(" · "),
        [taskLabel(issue.task_id), kind === "notification" ? "提交失败" : statusLabels[issue.status]].filter(Boolean).join(" · "), action);
    });
    const group = fold(label + " · " + matches.length, rows, matches.length < 3);
    group.dataset.issue = kind;
    group.classList.add("issue-group");
    root.append(group);
  }
}

let welcomeInfo;
async function showWelcome() {
  const root = byId("welcome");
  if (!platformUser || !root || !todayReady) return;
  if (welcomeInfo === undefined) {
    try { welcomeInfo = await api("/api/personal/welcome"); }
    catch { return; }
  }
  if (!platformUser) return;
  const bound = credentials.length > 0;
  const planned = schedulerEnabled && catalog.some(m => m.audience !== "paused" &&
    credentials.some(c => c.enabled && c.module_id === m.module_id) && m.tasks.some(t => t.scheduled && t.enabled));
  root.hidden = welcomeInfo.dismissed || (bound && planned && welcomeInfo.push);
  if (!root.hidden && bound && !root.dataset.started) {
    root.hidden = true;
  }
  if (!bound) root.dataset.started = "yes";
  if (root.hidden) return;
  root.classList.toggle("first-binding", !bound);
  const hide = button("不再提示", async () => {
    hide.disabled = true;
    try {
      await api("/api/personal/welcome/dismiss","POST");
      welcomeInfo.dismissed = true;
      root.hidden = true;
      renderToday();
    } catch (error) { notice(byId("today-status"),error.message,true); hide.disabled = false; }
  });
  const first = button("绑定账号", () => { location.hash = "#accounts"; });
  const second = button("检查定时设置", () => {
    const state = paneState("today-tasks");
    if (state.select && state.key) state.select(state.key, true);
    else location.hash = "#accounts";
  });
  const third = button("配置通知", showNotificationSettings);
  const steps = node("ol", "", "welcome-steps");
  for (const [title, done] of [["绑定账号", bound], ["确认定时计划", planned], ["微信通知（可选）", welcomeInfo.push]]) {
    steps.append(node("li", title, done ? "complete" : ""));
  }
  const controls = node("div", "", "welcome-actions");
  controls.append(!bound ? first : !planned ? second : third, hide);
  root.replaceChildren(node("h2", "开始使用"), steps, controls);
}

async function runMakeup(task, feedback) {
  if (running || pending.size) return;
  if (!window.confirm("只补签今天未完成的角色。已成功、执行中、跳过和结果未确认的角色会被排除。继续？")) return;
  running = true;
  taskMessages.delete(task.task_id);
  notice(feedback, "正在核对并补签…");
  try {
    const report = await api("/api/tasks/" + encodeURIComponent(task.task_id) + "/run?makeup=true", "POST");
    if (report.status === "failed") taskMessages.set(task.task_id, report.message);
    await loadAccounts();
    await loadToday();
    if (report.status !== "failed") notice(byId("today-status"), report.message);
  } catch (error) {
    taskMessages.set(task.task_id, error.message);
    notice(feedback,error.message,true);
  } finally {
    running = false;
    if (platformUser) { renderToday(); renderAccounts(); }
  }
}
