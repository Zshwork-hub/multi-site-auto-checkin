"use strict";

// 只允许预定义的矢量路径；账号及站点文本一律走 textContent。
const symbols = {
  today:"M4 5h16v16H4z M8 3v4m8-4v4M4 10h16m-11 5 2 2 4-4",
  people:"M4 20v-2a5 5 0 0 1 5-5h2a5 5 0 0 1 5 5v2M14 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0m3-3a3.5 3.5 0 0 1 0 6.5M21 20v-2a5 5 0 0 0-3-4.6",
  person:"M20 21a8 8 0 0 0-16 0M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0",
  history:"M3 11a9 9 0 1 1 2.5 7.3M3 5.5V11h5.5M12 7v5l3 2",
  dashboard:"M3 3h7v8H3zM14 3h7v5h-7zM3 15h7v6H3zM14 12h7v9h-7z",
  eye:"M2 12S5.5 5 12 5s10 7 10 7-3.5 7-10 7S2 12 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  private:"M3 3l18 18M5.3 6C3 8 2 12 2 12s3.5 7 10 7c2 0 3.4-.4 4.3-1M9 5.4A10 10 0 0 1 12 5c6.5 0 10 7 10 7s-.5 1.7-2.8 4M10 10a3 3 0 0 0 4 4",
  moon:"M20.5 14.6a9 9 0 0 1-11-11A9 9 0 1 0 20.5 14.6Z",
  sun:"M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M19 5l-1.5 1.5m-11 11L5 19",
  auto:"M3 4h18v13H3zM8 21h8m-4-4v4",
  right:"m9 6 6 6-6 6",up:"m6 15 6-6 6 6",down:"m6 9 6 6 6-6",
  check:"m5 12 4.5 4.5L19 7",minus:"M6 12h12",plus:"M5 12h14M12 5v14",
  warning:"M12 5v8m0 5v.1",alert:"M12 7.5v5M12 16h.01M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0",
  clock:"M12 6v6l4 2M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0",
  search:"M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0M16 16l5 5",
  sort:"M8 4v16m-4-4 4 4 4-4M16 20V4m-4 4 4-4 4 4",drag:"M8 6h.1M8 12h.1M8 18h.1M16 6h.1M16 12h.1M16 18h.1",
  refresh:"M20 10A8 8 0 0 0 6 6L3 9M3 4v5h5M4 14a8 8 0 0 0 14 4l3-3m0 5v-5h-5",
  game:"M7 6h10q3 0 3.5 3l1.2 7q0 4-3 2l-3-3H8.3l-3 3q-3 2-3-2l1.2-7Q4 6 7 6ZM6 11h4M8 9v4m7-1h.1m2-2h.1",
  star:"m12 2 2.6 7.2L22 12l-7.4 2.7L12 22l-2.8-7.3L2 12l7.2-2.8Z",

  bell:"M18 9c0-8-12-8-12 0v4l-2 4h16l-2-4ZM10 20q2 3 4 0",
  filters:"M3 7h4m4 0h10M3 17h10m4 0h4M7 4v6h4V4zM13 14v6h4v-6z",
  phone:"M6 2h12v20H6zM11 18h2",lock:"M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3m-4 4v3",
  archive:"M4 8v12h16V8M3 4h18v4H3zM9 12h6",
  layers:"M3 7l9-5 9 5-9 5zM3 12l9 5 9-5M3 17l9 5 9-5",
  book:"M5 3h14v18H5ZM9 8h6m-6 4h6m-6 4h3",pulse:"M2 12h4l4-8 4 16 4-8h4",
  logout:"M11 3H4v18h7m-1-9h11m-5-5 5 5-5 5",folder:"M3 5h7l2 2h9v12H3Z",
};

function svgPart(tag, attributes) {
  const part = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) part.setAttribute(key, value);
  return part;
}

function icon(name) {
  const svg = svgPart("svg", {class:"desk-icon", "aria-hidden":true, viewBox:"0 0 24 24", fill:"none",
    stroke:"currentColor", "stroke-width":name === "drag" ? 3 : 1.85,
    "stroke-linejoin":"round", "stroke-linecap":"round"});
  svg.append(svgPart("path", {d:symbols[name] || symbols.star}));
  return svg;
}

function pict(name, tone="") {
  const el = node("span", "", "desk-pict " + tone);
  el.append(icon(name));
  return el;
}

function actionButton(title, run, style="", symbol="") {
  const el = button(title, run);
  el.className = style;
  if (symbol) el.prepend(icon(symbol));
  return el;
}

function deskLine(title, meta, action, leading, trailing) {
  const line = action ? button("", action) : node("div");
  line.className = "desk-line";
  const copy = node("span", "", "line-copy");
  copy.append(node("strong",title));
  if (meta) copy.append(node("span",meta,"muted"));
  if (leading) line.append(leading);
  line.append(copy);
  if (trailing) line.append(trailing);
  if (action) line.append(icon("right"));
  return line;
}

function deskBox(title, action, cls="") {
  const box = node("section","","panel desk-box " + cls);
  if (title) {
    const heading = node("div","","box-heading");
    heading.append(node("h2",title));
    if (action) heading.append(action);
    box.append(heading);
  }
  return box;
}


// 仅在本次页面生命周期内分配代号，排序、搜索后同一对象不会换名字。
const aliases = new Map();
function alias(prefix, key, actual) {
  if (!privateView) return actual || prefix;
  if (!aliases.has(prefix)) aliases.set(prefix, new Map());
  const registry = aliases.get(prefix);
  if (!registry.has(key)) registry.set(key, prefix + " " + (registry.size + 1));
  return registry.get(key);
}
function bindingLabel(binding) {
  return alias("账号",binding.credential_id, binding.name || binding.credential_name || binding.binding);
}
function userLabel(user) {
  return alias("用户",user.id || user.user_id || user.username,user.username);
}
function resultText(message, fallback="执行详情已隐藏") {
  if (!message || !privateView) return message;
  if (/登录已失效|更新登录|登录过期/.test(message)) return "登录已失效，请更新登录";
  if (message.includes("超时")) return "请求超时，请稍后再试";
  return fallback;
}
function revealRequired() {
  if (!privateView) return false;
  adminDialog("请先关闭隐私模式",node("p","这项操作需要核对账号身份或显示登录信息。请先关闭隐私模式。"));
  return true;
}

let toastTimer;
function dismissToast() {
  clearTimeout(toastTimer);
  const root = byId("feedback-toast");
  if (!root) return;
  root.hidden = true;
  root.replaceChildren();
}
function feedbackToast(message, undo) {
  if (requests.signal.aborted) return;
  dismissToast();
  const root = byId("feedback-toast");
  root.hidden = false;
  root.append(node("span",message));
  if (undo) root.append(button("撤销",async event => {
    if (document.querySelector("form[data-dirty],form[data-saving]")) {
      feedbackToast("有设置尚未保存，本次未撤销");
      return;
    }
    event.currentTarget.disabled = true;
    clearTimeout(toastTimer);
    try { await undo(); feedbackToast("已撤销"); }
    catch (error) { feedbackToast(error.message); }
  }));
  toastTimer = setTimeout(dismissToast, undo ? 8500 : 3700);
}

let pushConfig;
function notificationLabel() {
  if (!pushConfig) return "查看推送设置";
  if (!pushConfig.configured) return "未绑定";
  return {off:"已关闭",failure:"仅在失败时提醒",always:"每次执行后提醒"}[pushConfig.mode];
}
function updateNotification(config) {
  pushConfig = config;
  const line = byId("notification-settings");
  if (!line) return;
  line.querySelector(".muted")?.remove();
  line.append(node("span",notificationLabel(),"muted"));
  if (todayReady && !byId("today").hidden) renderToday();
}

function themeControls() {
  const bar = node("div","","view-switch segments");
  bar.setAttribute("role","group");
  bar.setAttribute("aria-label","外观偏好");
  for (const [value,label,symbol] of [["auto","跟随系统","auto"],["light","浅色","sun"],["dark","深色","moon"]]) {
    const option = actionButton(label,()=>{
      themeChoice = value;
      rememberPreference("theme",value);
      applyTheme();
      syncAppearance();
      if (bar.closest("dialog")) byId("admin-dialog").close();
      else byId("theme-select").querySelector('[aria-pressed="true"]')?.focus({preventScroll:true});
      feedbackToast("外观已切换为" + label);
    },"",symbol);
    option.setAttribute("aria-pressed",String(value === themeChoice));
    bar.append(option);
  }
  return bar;
}

function syncAppearance() {
  const dark = document.documentElement.dataset.theme === "dark";
  for (const id of ["theme-button","guest-theme"]) byId(id).replaceChildren(icon(dark ? "moon" : "sun"));
  byId("theme-select")?.replaceChildren(themeControls());
  const control = byId("privacy-button");
  if (!control) return;
  control.title = privateView ? "关闭隐私模式" : "开启隐私模式";
  control.setAttribute("aria-pressed",String(privateView));
  control.replaceChildren(icon(privateView ? "private" : "eye"));
  byId("privacy-setting").setAttribute("aria-checked",String(privateView));
  byId("user-query").placeholder = privateView ? "搜索用户代号" : "搜索用户或账号";
  document.querySelector('label[for="user-query"]').textContent = privateView
    ? "隐私模式下仅按代号查找" : "按用户名、备注、角色名或 UID 查找";
}


function togglePrivacy() {
  if (!confirmLeavingSettings() || document.querySelector("dialog[open]")) return;
  privateView = !privateView;
  rememberPreference("privacy",privateView?"on":"off");
  for (const id of ["user-query","account-search"]) byId(id).value = "";
  for (const id of ["account-status","today-status","admin-status"]) notice(byId(id),"");
  byId("run-result").replaceChildren();
  byId("run-result").hidden = true;
  byId("run-detail").replaceChildren();
  byId("push-log").replaceChildren();
  byId("admin-operations").replaceChildren();
  byId("admin-users").replaceChildren();
  byId("admin-overview").replaceChildren();
  byId("run-list").replaceChildren();
  byId("account-list").replaceChildren();
  byId("today-tasks").replaceChildren();
  historyRequest++; userRequest++; drawerRequest++; adminRequest++;
  paneStates.clear();
  syncAppearance();
  renderIdentity();
  populateAccountFilter();
  renderAccounts();
  renderToday();
  if (protection && platformUser?.role === "admin") renderProtection(protection);
  if (!byId("admin").hidden && !byId("admin-users-panel").hidden) void refreshUsers();
  if (!byId("history").hidden) {
    if (!byId("push-log").hidden) useHistory(true);
    else void loadHistory(false,true);
  }
  feedbackToast(privateView ? "已隐藏用户、账号备注、角色昵称和 UID" : "已恢复显示");
}

function renderIdentity() {
  const name = platformUser ? userLabel(platformUser) : "本机使用";
  const avatar = node("span","","desk-avatar");
  avatar.setAttribute("aria-hidden","true");
  if (privateView || !platformUser) avatar.append(icon("person"));
  else avatar.textContent = Array.from(name)[0];
  byId("mine-link").replaceChildren(avatar,node("span", privateView ? "我的" : name,"identity-name"),icon("down"));
  const role = !platformUser ? "本机模式" : platformUser.role === "admin" ? "管理员" : "普通用户";
  byId("my-identity").replaceChildren(deskLine(name,role+" · "+credentials.length+" 个绑定账号",null,avatar.cloneNode(true)));
}

function renderNavigation(page, admin) {
  byId("workspace-tools").hidden = false;
  byId("bottom-nav").hidden = false;
  byId("bottom-nav").querySelector('[href="#today"]').hidden = !platformUser;
  byId("bottom-nav").classList.toggle("local-only",!platformUser);
  const link = byId("mobile-admin");
  link.hidden = !admin;
  link.href = page === "#admin" ? "#today" : "#admin";
  link.textContent = page === "#admin" ? "返回" : "管理台";
  byId("privacy-setting").hidden = false;
  renderIdentity();
  for (const nav of document.querySelectorAll("#workspace-nav a, #bottom-nav a, #mine-link")) {
    if (nav.hash === page) nav.setAttribute("aria-current","page");
    else nav.removeAttribute("aria-current");
  }
}

function initializeInterface() {
  for (const el of document.querySelectorAll("[data-icon]")) el.prepend(icon(el.dataset.icon));
  adminViews.forEach((el,index)=>el.prepend(icon(["dashboard","people","folder","filters","pulse"][index])));
  byId("privacy-button").onclick = byId("privacy-setting").onclick = togglePrivacy;
  byId("guest-theme").onclick = byId("theme-button").onclick = ()=>adminDialog("外观设置",themeControls(),node("p","偏好仅在本机保存。","muted"));
  byId("recent-changes").onclick = ()=>adminDialog("最近更新",
    node("h3","七日周历"),node("p","按账号和角色核对完成情况。漏跑后全部补齐，周历会更新为已完成。"),
    node("h3","账号与安全"),node("p","普通用户可自行注销签到台账号，清除绑定和个人记录。"),
    ...(platformUser.role==="admin" ? [node("h3","运行维护"),node("p","查看巡检状态、检查版本，校验和恢复加密备份。")] : []));
  byId("install-help").onclick = ()=>adminDialog("添加到主屏幕",
    node("p","在手机浏览器打开签到台，使用分享或浏览器菜单中的「添加到主屏幕」或「安装应用」。"),
    node("p","签到任务在服务器执行。主屏幕入口需要联网查看，不保存离线账号数据。","muted"));
  byId("account-search").oninput = ()=>renderAccounts();
  byId("account-order").onclick = orderBindings;
  byId("today-view").querySelectorAll("button").forEach(control=>control.onclick=()=>{
    todayView = control.dataset.view;
    rememberPreference("view",todayView);
    renderToday();
  });
  systemDark.addEventListener("change",syncAppearance);
  syncAppearance();
}


function orderBindings() {
  const module = activeModule();
  if (!module) return;
  const original = credentials.filter(c=>c.module_id === module.module_id);
  const expected = original.map(c=>c.credential_id);
  let draft = [...original];
  const list = node("div","","sort-list");
  const titles = node("p","拖动手柄或使用箭头排序。调整仅影响显示顺序。","muted");
  const form = settingForm([titles,list],"保存顺序",async()=>{
    const order = draft.map(c=>c.credential_id);
    const apply = (before,after)=>api("/api/credentials/order","PUT",
      {module_id:module.module_id,expected:before,order:after});
    await apply(expected,order);
    delete form.dataset.dirty;
    byId("admin-dialog").close();
    await loadAccounts();
    feedbackToast("已更新显示顺序",async()=>{
      await apply(order,expected);
      await loadAccounts();
    });
  });
  function move(from,to) {
    if (from === to || form.saving) return;
    draft.splice(to,0,draft.splice(from,1)[0]);
    draw();
    form.check();
    list.children[to].querySelector("button:enabled")?.focus({preventScroll:true});
  }

  function draw() {
    list.replaceChildren();
    draft.forEach((binding,index)=>{
      const row = node("div","","sort-row");
      const grip = node("span","","sort-grip");
      grip.append(icon("drag"));
      row.append(grip,node("strong",bindingLabel(binding)));
      for (const direction of [-1,1]) {
        const to = index + direction;
        const ctrl = actionButton("",()=>move(index,to),"icon-button",direction<0?"up":"down");
        ctrl.setAttribute("aria-label",(direction<0?"上移":"下移") + bindingLabel(binding));
        ctrl.disabled = !draft[to];
        row.append(ctrl);
      }
      list.append(row);
      grip.addEventListener("pointerdown",event=>{
        if (event.button!==0 || form.saving) return;
        grip.setPointerCapture(event.pointerId);
        row.classList.add("dragging");
      });
      grip.addEventListener("pointermove",event=>{
        if (!grip.hasPointerCapture(event.pointerId)) return;
        const target = document.elementFromPoint(event.clientX,event.clientY)?.closest(".sort-row");
        for (const item of list.children) item.classList.toggle("drop-here",item===target&&target!==row);
      });
      grip.addEventListener("lostpointercapture",()=>{
        row.classList.remove("dragging");
        list.querySelector(".drop-here")?.classList.remove("drop-here");
      });
      grip.addEventListener("pointerup",event=>{
        const target = document.elementFromPoint(event.clientX,event.clientY)?.closest(".sort-row");
        if (target?.parentNode === list) move(index,[...list.children].indexOf(target));
      });
    });
  }
  draw();
  watchChanges(form,()=>draft.some((item,i)=>item!==original[i]),()=>{ draft=[...original];draw(); });
  adminDialog(module.display_name+" · 账号排序",form);
}

function populateAccountFilter() {
  const control = byId("history-account");
  const selected = control.value;
  control.replaceChildren(new Option("全部账号",""),...credentials.map(c=>new Option(bindingLabel(c),c.credential_id)));
  if (selected && !credentials.some(c=>c.credential_id===selected)) {
    control.add(new Option("已解绑账号",selected));
  }
  control.value = selected;
}
