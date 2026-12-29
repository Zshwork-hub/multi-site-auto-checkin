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
      const previous = Object.fromEntries(Object.keys(changes).map(k=>[k,policy[k]]));
      await savePolicySection(data, key, changes);
      const version = data.versions[key];
      feedbackToast(title+"已保存",async()=>{
        await api("/api/admin/protection","PATCH",{section:key,version,changes:previous});
        await refreshAdmin();
      });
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
function bindingResult(binding, roles, rows, includePaused=false) {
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
  const status = !binding.enabled && !includePaused ? "paused" : busy ? "running"
    : failed.length ? (done ? "partial" : "failed")
    : roles.length && done === roles.length ? "success"
    : done ? "partial" : missing.length ? "pending"
    : relevant.length && relevant.every(row => row.status === "skipped") ? "skipped" : "pending";
  const excluded = new Set(rows.filter(row => row.status !== "failed").map(row => row.account_id));
  const candidates = binding.enabled ? roles.filter(role => !excluded.has(role.account_id)) : [];
  return { status, failed, done, missing, roles, busy, binding, targets:candidates, eligible:candidates.length, byRole: recent };
}

function taskResult(task, bindings) {
  const rows = todayRuns.filter(row => row.task_id === task.task_id);
  // 暂停只影响后续执行，已写入的今日成绩仍可查看。
  const states = bindings.filter(b => b.enabled || rows.some(r=>r.credential_id===b.credential_id))
    .map(b => bindingResult(b,profiles.filter(role => role.credential_id === b.credential_id),
      rows.filter(row => row.credential_id === b.credential_id),true));
  const issues = states.flatMap(s => s.failed);
  const completed = states.filter(s => s.status === "success").length;
  const done = states.some(s => s.done);
  const status = scheduledToday[task.task_id]?.status === "running" || states.some(s => s.busy) ? "running"
    : !states.length ? "paused" : completed === states.length ? "success" : done ? "partial"
    : issues.length ? "failed" : states.every(s => s.status === "skipped") ? "skipped" : "pending";
  return { states, issues, completed, status, rows };
}

function beijingDay(date = new Date()) {
  return new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(date);
}

let lastUpdate = 0, loadedDay = "", refreshing = false;
async function refreshVisible(force = false) {
  if (!platformUser || document.hidden || refreshing || running || pending.size ||
      document.querySelector("dialog[open]") || byId("workspace").hidden ||
      (byId("today").hidden && byId("accounts").hidden)) return;
  if (!force && document.querySelector(".panes :active, .toolbar select:focus, #account-search:focus, #today-tasks :active")) return;
  const request = workspaceRequest;
  const busy = Object.values(scheduledToday).some(s => s.status === "running") || todayRuns.some(r => r.status === "running");
  const midnight = loadedDay !== beijingDay();
  const recovery = ["starting","stale","error","unknown"].includes(schedulerState);
  if (!force && !midnight && Date.now() - lastUpdate < (busy || recovery ? 9500 : 115000)) return;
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
    setScheduler(mode);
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

const deliveryLabels = {pending:"系统排队中", sending:"提交中", retry:"自动重试", accepted:"已提交",
  failed:"提交失败", cancelled:"已取消"};
const taskLabel = id => catalog.flatMap(m => m.tasks).find(t => t.task_id === id)?.name || id;
const stamp = value => value ? dateFormat.format(new Date(value)) : "暂无记录";

function deliveryHint(record, admin) {
  const overdue = Date.now()/1000 - (record.retry_at || record.updated) > 120;
  const followUp = admin ? "请检查调度服务和通知队列" : "请联系管理员检查通知队列";
  if (record.state==="pending") return overdue ? "排队超过 2 分钟，"+followUp : "系统将自动发送，无需操作。";
  if (record.state==="retry") {
    if (overdue) return "重试延迟，"+followUp;
    return record.retry_at>Date.now()/1000 ? "预计 "+beijingClock.format(new Date(record.retry_at*1000))+" 自动重试"
      : "等待系统重试，无需重复签到。";
  }
  if (record.state==="sending") return overdue ? "提交超时，"+followUp : "正在等待推送服务响应。";
  if (record.state==="failed") return admin ? "重试已结束，请用户检查通知设置。" : "重试已结束，请检查「我的 → 通知设置」。";
  return "";
}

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
          list.append(adminRow(r.action, [!privateView && r.target, privateView ? "管理员" : r.username, stamp(r.created * 1000)].filter(Boolean).join(" · ")));
        } else {
          const tag = deliveryLabels[r.state] || r.state;
          const name = (kind === "admin" ? userLabel(r) + " · " : "") + taskLabel(r.task_id);
          const date = beijingDay(new Date(r.updated*1000))===r.day ? "" : "计划日 "+r.day;
          const meta = [date,stamp(r.updated*1000),statusLabels[r.result],r.attempts>1?"第 "+r.attempts+" 次尝试":""];
          const tone = r.state==="failed" ? "failed" : ["pending","retry","sending"].includes(r.state) ? "running" : "";
          const row = adminRow(name,meta.filter(Boolean).join(" · "),node("span",tag,"status "+tone));
          const hint = deliveryHint(r,kind==="admin" || platformUser?.role==="admin");
          if (hint) row.querySelector(".history-row-body").append(node("p",hint,"delivery-hint"));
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
  const available = catalog.filter(module=>module.audience!=="paused");
  const first = available.length===1 ? button("绑定"+available[0].display_name,()=>openLogin(null,available[0]))
    : button("选择签到模块",()=>{location.hash="#accounts";});
  first.disabled = !available.length;
  const second = button("检查定时设置", () => {
    if (selectedTask) showTaskSettings();
    else location.hash = "#accounts";
  });
  const third = button("配置通知", ()=>{ if (!revealRequired()) void showNotificationSettings(); });
  const steps = node("ol", "", "welcome-steps");
  for (const [title, done] of [["绑定账号", bound], ["确认定时计划", planned], ["微信通知（可选）", welcomeInfo.push]]) {
    steps.append(node("li", title, done ? "complete" : ""));
  }
  const controls = node("div", "", "welcome-actions");
  const guide = node("a","使用手册");
  guide.href = "/assets/guide.html#bind";
  guide.target = "_blank";
  guide.rel = "noopener";
  controls.append(!bound ? first : !planned ? second : third, guide, hide);
  const intro = node("div","","welcome-note");
  const summary = !bound ? available.length ? "绑定后会自动查询已有角色，可随时添加其他账号。" :
    "暂时没有可绑定的模块，请联系管理员。" : !planned ? "确认任务和账号已启用，再核对下一次执行时间。" :
    "定时计划已开启，可按需接收微信提醒。";
  intro.append(pict(bound?"clock":"people"),deskLine(!bound?"绑定第一个账号":"完成设置",summary));
  root.replaceChildren(intro, steps, controls);
  if (!bound) renderToday();
}

function confirmMakeup(entry, state) {
  const credentialId = state?.binding.credential_id;
  const targets = (state ? [state] : entry.states).flatMap(item =>
    item.targets.map(role => ({role, binding:item.binding})));
  if (!targets.length || running || pending.size) return;
  const selection = {day:loadedDay, roles:targets.map(item=>item.role.account_id)};
  const list = node("ul","","target-roles");
  for (const {binding,role} of targets) {
    const label = [bindingLabel(binding),roleTitle(role),!privateView && role.name].filter(Boolean);
    list.append(node("li",label.join(" · ")));
  }
  const cancel = button("取消",()=>byId("admin-dialog").close());
  const submit = actionButton("确认补签",()=>{
    byId("admin-dialog").close();
    void runMakeup(entry.task,credentialId,selection);
  },"primary");
  const actions = node("div","","actions");
  actions.append(cancel,submit);
  adminDialog("补签 "+targets.length+" 个角色",node("p",entry.task.name),list,
    node("p","只处理上面列出的角色。已成功、执行中、跳过或结果未确认的角色不会重复执行。","muted"),actions);
}

async function runMakeup(task, credentialId, selection) {
  if (running || pending.size) return;
  running = true;
  makeupTask = task.task_id;
  if (credentialId) refreshedLogins.delete(credentialId);
  else refreshedLogins.clear();
  taskMessages.delete(task.task_id);
  const activate = () => { if (platformUser) { renderToday(); renderAccounts(); } };
  const showError = message => {
    taskMessages.set(task.task_id,message);
    if (credentialId) runMessages.set(credentialId,{status:"failed",message});
  };
  for (const c of credentials.filter(c => credentialId ? c.credential_id === credentialId : c.module_id === task.module_id)) {
    runMessages.delete(c.credential_id);
    roleMessages.delete(c.credential_id);
  }
  activate();
  try {
    const query = new URLSearchParams({makeup:"true"});
    if (credentialId) query.set("credential_id",credentialId);
    const report = await api("/api/tasks/"+encodeURIComponent(task.task_id)+"/run?"+query,"POST",selection);
    if (report.status==="failed") showError(report.message);
    else feedbackToast(resultText(report.message,"补签请求已完成"));
    await loadAccounts();
    await loadToday();
  } catch (error) { if (platformUser) showError(error.message); }
  finally {
    running = false;
    makeupTask = "";
    activate();
  }
}
