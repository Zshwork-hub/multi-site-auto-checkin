"use strict";

let selectedTask = "";
let makeupTask = "";
const refreshedLogins = new Set();
let previousCompletion = "";
const needsUpdate = text => /登录已失效|登录过期|登录已过期|更新.*登录/.test(text||"");
const roleRegion = role => role?.metadata?.region_name || role?.metadata?.region;
const roleTitle = role => [role?.metadata?.game_name,roleRegion(role)].filter(Boolean).join(" · ");
const roleKey = role => role.metadata?.game_name || "其他角色";

function describeTask(module, task, bindings) {
  const result = taskResult(task,bindings);
  const {states,rows,issues,completed} = result;
  const schedule = scheduledToday[task.task_id];
  const paused = module.audience==="paused" ? "模块已暂停" : !task.enabled ? "个人任务已暂停"
    : !bindings.some(b=>b.enabled) ? "账号均已暂停" : !task.scheduled ? "定时已关闭" : "";
  const timerIssue = ["missed","failed","interrupted","partial"].includes(schedule?.status)
    && result.status!=="success";
  const status = result.status==="pending"
    ? paused ? "paused" : timerIssue ? schedule.status : "pending" : result.status;
  const roles = module.account_unit!=="账号" && states.length && states.every(s=>s.roles.length);
  const total = roles ? states.reduce((n,s)=>n+s.roles.length,0) : states.length;
  const done = roles ? states.reduce((n,s)=>n+s.done,0) : completed;
  const noun = roles ? "角色" : "账号";
  const enabled = module.audience!=="paused" && task.enabled;
  const eligible = states.reduce((n,s)=>n+s.eligible,0);
  const canMakeup = enabled && task.supports_makeup && eligible>0 && status!=="running" &&
    states.some(s=>s.eligible && (s.done || s.failed.length || schedule));
  const loginIssue = issues.find(r=>needsUpdate(r.summary) && !refreshedLogins.has(r.credential_id) &&
    bindings.some(b=>b.credential_id===r.credential_id && b.enabled));
  const retryingPush = schedule?.notification_status==="failed" && ["retry","sending"].includes(schedule.delivery_state);
  const notifyFailed = schedule?.notification_status==="failed" && !retryingPush;
  const next = paused || (!schedulerEnabled?schedulerText():
    (schedule || beijingClock.format(new Date())>=task.time?"明天 ":"今天 ")+task.time);
  const trouble = issues.length || timerIssue || notifyFailed || status==="partial" || canMakeup;
  return {...result, module,task,bindings,schedule,status,total,done,noun,enabled,canMakeup,eligible,
    paused,loginIssue,timerIssue,notifyFailed,retryingPush,next,trouble};
}


function currentEntries() {
  return catalog.flatMap(module=>{
    const bindings=credentials.filter(b=>b.module_id===module.module_id);
    return bindings.length ? module.tasks.map(t=>describeTask(module,t,bindings)) : [];
  });
}

function progressDial(entry) {
  const {total,done,status,trouble} = entry;
  const wrap = node("div","","progress-dial");
  wrap.setAttribute("role","img");
  wrap.setAttribute("aria-label",total?done+" / "+total+" 个"+entry.noun+"完成":statusLabels[status]);
  const svg = svgPart("svg",{viewBox:"0 0 110 110","aria-hidden":true});
  // 数量较多时改为连续圆弧，避免短线重叠或产生负的 dash 长度。
  const arc=(stroke,length,angle)=>{
    if (length>0) svg.append(svgPart("circle",{cx:55,cy:55,r:48,pathLength:100,
      fill:"none",stroke:"var(--"+stroke+")","stroke-width":8,"stroke-linecap":"round",
      "stroke-dasharray":length+" 100",transform:"rotate("+angle+" 55 55)"}));
  };
  const rest = trouble && status!=="success" ? "gold" : "dial-track";
  if (!total || total>17 || total===1) {
    arc(rest,100,-90);
    if (total) arc("fresh",100*done/total,-90);
  } else {
    const step=100/total;
    for(let i=0;i<total;i++) arc(i<done?"fresh":rest,step-3.9,i*step*3.6-83);
  }
  wrap.append(svg);
  const center=node("span","","dial-center");
  if(status==="success") {
    center.classList.add("finished");
    center.append(icon("check"));
  } else if (total) {
    const n=node("span");
    n.append(node("b",String(done)),"/"+total);
    center.append(n,node("small","个"+entry.noun));
  } else center.append(icon("clock"));
  wrap.append(center);
  return wrap;
}


function headline(entry) {
  const {status,total,done,noun,task,canMakeup,loginIssue} = entry;
  if (makeupTask===task.task_id) return "正在补签";
  if (status==="success") return "本任务今日已完成";
  if (status==="running") return "任务执行中";
  if ((canMakeup || loginIssue) && total>done) return "还差 "+(total-done)+" 个"+noun;
  if (loginIssue) return "账号登录失效";
  if (status==="pending") return !schedulerEnabled?schedulerText():
    beijingClock.format(new Date())>=task.time?"今日尚未执行":"等待定时签到";
  if (status==="paused") return entry.paused || "任务已暂停";
  if (status==="skipped") return "今天已跳过";
  return statusLabels[status] || "请查看记录";
}

function runAction(entry, state) {
  const {module,task,loginIssue,canMakeup} = entry;
  const binding = state?.binding;
  const busy = running || pending.size>0 || entry.status==="running";
  const expired = state ? !refreshedLogins.has(binding.credential_id) && state.failed.some(r=>needsUpdate(r.summary)) : loginIssue;
  if (!entry.enabled || binding?.enabled===false) return null;
  let control;
  if (expired) {
    const owner = binding || entry.bindings.find(c=>c.credential_id===loginIssue.credential_id);
    if (owner) control = button("更新登录",()=>openLogin(owner,module));
  } else if (canMakeup && (!state || state.eligible)) {
    const label = makeupTask===task.task_id ? "补签中…" : "补签 "+(state?.eligible || entry.eligible)+" 个角色";
    control = button(label,()=>confirmMakeup(entry,state));
  }
  if (control) {
    control.className = "primary";
    control.disabled = busy;
  }
  return control;
}

function taskAlert(entry) {
  const {loginIssue,issues,status,task,module,rows,notifyFailed} = entry;
  const problem = loginIssue || issues[0];
  const processing = makeupTask===task.task_id;
  let title = problem ? runCaption(problem) : "";
  let detail = problem && refreshedLogins.has(problem.credential_id) && needsUpdate(problem.summary)
    ? "登录已更新，请再次执行任务" : loginIssue ? "登录已失效" : resultText(problem?.summary);
  let action = runAction(entry);
  if (processing) {
    detail = "正在重试，请稍候";
  } else if (!problem && (entry.canMakeup || entry.timerIssue || status==="partial")) {
    const missed = entry.timerIssue && entry.schedule.status==="missed";
    title = missed ? "原定 "+beijingClock.format(new Date(entry.schedule.planned_at))+" · 未启动" :
      entry.timerIssue ? "今日定时 · "+statusLabels[entry.schedule.status] : "仍有未完成的角色";
    detail = entry.canMakeup ? "只处理可补签的角色" : missed ? "已过自动补跑时间" : "请核对本次执行情况";
    if (!action && entry.timerIssue) {
      action = actionButton("查看异常记录",()=>openHistory({day:beijingDay(),task:task.task_id}),"quiet");
    }
  } else if (!problem && notifyFailed) {
    title = "微信通知未发出";
    detail = status==="success" ? "签到已完成，不用重复签到。" : "请检查推送设置";
    action = actionButton("检查通知",()=>byId("notification-settings").click(),"primary");
  } else if (!problem && status==="skipped") {
    title = resultText(rows[0]?.summary,"本次已跳过");
  }
  if (!title && !action) return null;
  if (!action) action = actionButton("查看账号",()=>openAccounts(module,task,problem?.credential_id),"quiet");
  const banner = deskLine(title||"正在处理",detail,null,pict(processing?"refresh":loginIssue?"lock":"alert",processing?"blue":"orange"),action);
  banner.classList.add("task-banner");
  banner.setAttribute("role","status");
  return banner;
}

function taskHero(entry) {
  const {module,task,states,noun,done,total,status} = entry;
  const hero = deskBox(null,null,"task-hero");
  const top = node("div","","hero-top");
  const copy = node("div","","line-copy");
  const title = node("span",module.tasks.length>1 ? task.name : module.display_name,"hero-label");
  title.prepend(icon(task.supports_makeup?"game":"today"));
  const games = new Set(states.flatMap(s=>s.roles.map(r=>r.metadata?.game_name).filter(Boolean)));
  const scope = states.length+" 个账号";
  const meta = noun==="角色" && status!=="success"
    ? scope+(games.size?" · "+games.size+" 款游戏":"")
    : noun==="角色" ? scope+" · "+done+" 个角色已签到"
    : !total ? "请在账号页检查启用状态" : status==="success" ? done+" 个账号已完成" : "共 "+scope;
  copy.append(title,node("h2",headline(entry)),node("p",meta,"muted"));
  top.append(progressDial(entry),copy);
  hero.append(top);
  const banner = taskAlert(entry);
  if (banner) hero.append(banner);
  if (entry.notifyFailed && entry.issues.length) {
    hero.append(actionButton("微信通知未发出 · 查看设置",()=>byId("notification-settings").click(),"quiet danger-link"));
  }
  if (taskMessages.has(task.task_id)) hero.append(node("p",resultText(taskMessages.get(task.task_id)),"notice error"));
  const stamp = task.task_id+":"+status;
  if (status==="success" && previousCompletion.startsWith(task.task_id+":") && previousCompletion!==stamp) {
    hero.classList.add("just-completed");
  }
  previousCompletion = stamp;
  return hero;
}


function weekCalendar(entries) {
  const box = deskBox("签到周历",node("span",entries.length>1?"全部任务 · 近 7 天":"近 7 天","muted"),"week-panel");
  const row = node("div","","week-days");
  const active = entries.filter(e=>e.status!=="paused" && (!e.paused || e.rows.length));
  const flags = active.map(e=>e.status);
  const today = flags.includes("running") ? "running" :
    flags.some(f=>["partial","failed","interrupted","missed"].includes(f)) ? "failed" :
    flags.includes("pending") ? "pending" : flags.includes("skipped") ? "skipped" :
    flags.length ? "success" : weekResults?.[beijingDay()];
  let success = 0;
  for (const day of weekDates()) {
    const current = day.key===beijingDay();
    const state = current ? today : weekResults?.[day.key];
    const label = state==="success"?"已完成":state==="failed"?"有未完成记录":statusLabels[state]||(weekResults?"暂无记录":"周历加载失败");
    if (state==="success") success++;
    const cell = button("",()=>openHistory({day:day.key}));
    cell.className = "week-day"+(current?" is-today":"");
    cell.title = day.name+" · "+label;
    cell.setAttribute("aria-label",cell.title+"，查看记录");
    const mark = node("span","","day-mark "+(state||"empty-day"));
    mark.append(icon(state==="success"?"check":state==="failed"?"warning":
      ["running","pending"].includes(state)?"clock":"minus"));
    cell.append(node("span",current?"今天":day.weekday,"muted"),node("strong",day.number),mark);
    row.append(cell);
  }
  const footer = node("div","","week-foot");
  footer.append(node("span",!weekResults?"周历暂不可用":active.some(e=>e.status==="success") && today==="failed" ? "仍有任务未完成" : success?success+" 天全部完成":"按日期查看记录","muted"),
    actionButton("查看记录",()=>openHistory(),"quiet","history"));
  box.append(row,footer);
  return box;
}

function roleRows(entry, game=null, only=null) {
  return entry.states.flatMap(state => {
    if (only && state.binding.credential_id!==only) return [];
    return state.roles.filter(role=>!game || roleKey(role)===game).map(role=>{
      const run = state.byRole.get(role.account_id);
      const status = run?.status || (entry.paused || !state.binding.enabled ? "paused" : "pending");
      return {state,role,run,status};
    });
  });
}
function showGame(entry,game) {
  const body = node("div","","role-summary");
  for (const {state,role,run,status} of roleRows(entry,game)) {
    const label = [bindingLabel(state.binding),roleRegion(role)].filter(Boolean).join(" · ");
    const user = privateView ? "" : [role.name, role.external_uid && "UID "+role.external_uid].filter(Boolean).join(" · ");
    body.append(deskLine(label,["failed","interrupted"].includes(status)?resultText(run.summary):user,
      run?()=>showRun(run.run_id):null,null,markStatus(status)));
  }
  const open = button("查看账号",()=>{
    byId("admin-dialog").close();
    openAccounts(entry.module,entry.task);
  });
  adminDialog(game,body,open);
}
function gameProgress(entry) {
  const {task,module} = entry;
  const groups = new Map();
  for (const item of roleRows(entry)) {
    const key = roleKey(item.role);
    if (!groups.has(key)) groups.set(key,[]);
    groups.get(key).push(item);
  }
  const manage = actionButton("管理账号",()=>openAccounts(module,task),"quiet","people");
  const games = task.supports_makeup && groups.size;
  const box=deskBox(games?"游戏进度":"账号进度",manage,"game-progress");
  if (!games) {
    for (const binding of entry.bindings) {
      const state = entry.states.find(r=>r.binding===binding);
      const status = state?.status || "paused";
      const last = entry.rows.find(r=>r.credential_id===binding.credential_id);
      box.append(deskLine(bindingLabel(binding),resultText(last?.summary,"")||(!binding.enabled?"已暂停":""),
        ()=>openAccounts(module,task,binding.credential_id),bindingAvatar(binding),markStatus(status)));
    }
    return box;
  }
  let index=0;
  for (const [game,items] of groups) {
    const done = items.filter(item=>item.status==="success").length;
    const error = items.find(item=>["failed","interrupted"].includes(item.status));
    const status = items.some(item=>item.status==="running") ? "running" : done===items.length ? "success"
      : error ? "failed" : items.some(item=>item.status==="pending") ? "pending" : items[0].status;
    const label = error && makeupTask===task.task_id ? "补签中" :
      error && !refreshedLogins.has(error.run.credential_id) && needsUpdate(error.run?.summary) ? "登录失效" :
      error && entry.canMakeup && error.state.eligible && error.status==="failed" ? "待补签" :
      status==="success"?"已完成":statusLabels[status];
    const mark=markStatus(status,label);
    if (error) mark.prepend(icon("alert"));
    const tone = ["orange","violet","blue",""][index%4];
    const glyph = ["star","clock","pulse","game"][index++%4];
    box.append(deskLine(game,done+" / "+items.length+" 个角色",()=>showGame(entry,game),pict(glyph,tone),mark));
  }
  return box;
}


function showTaskSettings() {
  const entry = currentEntries().find(e=>e.task.task_id===selectedTask);
  if (!entry) return;
  const {task,module,schedule} = entry;
  const actions=node("div","","actions");
  const info = facts(["今日定时",schedule ? beijingClock.format(new Date(schedule.planned_at))+" · "+statusLabels[schedule.status] : entry.paused||"暂无执行记录"],
    ["每日时间",task.time+" · 北京时间"],["下次计划",entry.next],["个人开关",task.enabled?"已启用":"已暂停"]);
  if (module.audience!=="paused") {
    const enabled = task.enabled;
    const toggle = button(enabled?"暂停我的任务":"启用我的任务",async()=>{
      if (enabled && !window.confirm("暂停后，该任务将停止自动和手动执行。已完成记录会保留。确认暂停？")) return;
      const change = async next=>{
        await api("/api/personal/tasks/"+encodeURIComponent(task.task_id),"PUT",{enabled:next,expected_enabled:!next});
        task.enabled=next;
        await loadCatalog();
      };
      toggle.disabled=true;
      try {
        await change(!enabled);
        byId("admin-dialog").close();
        feedbackToast(enabled?"已暂停个人任务":"已启用个人任务",()=>change(enabled));
      } catch (error) { notice(feedback,error.message,true); }
      finally { toggle.disabled=false; }
    },running||pending.size>0);
    actions.append(toggle);
  }
  const feedback=node("p","","notice");
  actions.append(button("查看记录",()=>{
    byId("admin-dialog").close();
    openHistory({task:task.task_id});
  }));
  adminDialog(task.name,info,feedback,actions);
}


function scheduleBox(entry) {
  const box=deskBox("自动签到",node("span","北京时间","muted"),"auto-panel");
  box.append(deskLine(entry.task.name,"下次执行 · "+entry.next,showTaskSettings,pict("clock","blue")));
  box.append(deskLine("微信通知",entry.retryingPush?"系统正在重试发送":entry.notifyFailed?"发送失败，检查设置":notificationLabel(),()=>byId("notification-settings").click(),pict("bell")));
  return box;
}

function timelineBox(entry) {
  const box = deskBox("执行时间线",node("span","北京时间","muted"),"clock-panel");
  const events = node("ol","","run-timeline");
  const add=(time,title,meta,symbol,show,problem=false)=>{
    const item=node("li","","time-event"+(problem?" has-error":""));
    const point=node("span","","time-icon");
    point.append(icon(symbol));
    item.append(node("time",time),point,deskLine(title,meta,show));
    events.append(item);
  };
  add("今天",headline(entry),entry.task.name,"today",showTaskSettings);
  const banner = taskAlert(entry);
  if (banner) {
    banner.classList.add("timeline-alert");
    events.lastChild.append(banner);
  }
  if (entry.schedule) {
    const plan=entry.schedule;
    add(beijingClock.format(new Date(plan.planned_at)),"今日定时",
      statusLabels[plan.status],"clock",showTaskSettings,entry.timerIssue);
  }
  const grouped=new Map();
  for (const row of entry.rows) {
    const key=row.batch_id||row.run_id;
    if (!grouped.has(key)) grouped.set(key,[]);
    grouped.get(key).push(row);
  }
  for (const rows of [...grouped.values()].slice(0,5).reverse()) {
    const done=rows.filter(r=>r.status==="success").length;
    const failed=rows.filter(r=>["failed","interrupted"].includes(r.status));
    const first=rows.at(-1);
    const batch={...first,done,total:rows.length,errors:failed.length,day:beijingDay()};
    const title=rows.some(r=>r.status==="running")?"执行中":failed.length?"执行有异常":"执行记录";
    add(beijingClock.format(new Date(first.started_at)),title,done+" / "+rows.length+" 项完成",
      "history",()=>showBatch(batch),Boolean(failed.length));
  }
  if (grouped.size>5) add("更早","查看今天所有记录","","history",()=>openHistory({day:beijingDay(),task:entry.task.task_id}));
  add("下次",entry.task.name,entry.next,"clock",showTaskSettings);
  box.append(events);
  return box;
}

function taskSwitcher(entries, entry) {
  const buttons = node("div","","task-picker");
  buttons.setAttribute("role","group");
  buttons.setAttribute("aria-label","切换签到任务");
  // 在手机上分开“当前选择”和“其他任务提醒”，点提醒可直接切换。
  const mobile = node("div","","mobile-tasks");
  const compact = rowAction("", () => {
    const choices = node("div","","task-choices");
    for (const item of entries) choices.append(choice(item,true));
    adminDialog("切换签到任务", choices);
  },false,"task-switch");
  compact.className = "task-switch";
  compact.setAttribute("aria-haspopup","dialog");
  const others = entries.filter(item=>item!==entry && item.trouble);
  const urgent = others.find(item=>item.loginIssue) || others.find(item=>item.schedule?.status==="missed") || others[0];
  mobile.append(compact);
  if (urgent) {
    const selected = node("span","","task-name");
    selected.append(node("small","当前任务"),node("strong",entry.task.name));
    compact.append(selected,icon("down"));
    const issue = urgent.loginIssue ? "登录失效" : urgent.timerIssue && urgent.schedule.status==="missed" ? "错过定时" :
      urgent.issues.some(r=>r.summary?.includes("超时")) ? "请求超时" :
      urgent.canMakeup ? "待补签" : urgent.notifyFailed ? "通知失败" : statusLabels[urgent.status] || "未完成";
    const jump = rowAction("",()=>{
      selectedTask=urgent.task.task_id;
      renderToday();
      if (document.activeElement===document.body) byId("today-tasks").querySelector(".task-switch")?.focus({preventScroll:true});
    },false,"task-reminder");
    jump.className="task-reminder";
    const other = node("span","","task-name");
    const label = node("small",issue+(others.length>1?" +"+(others.length-1):""));
    label.prepend(icon("alert"));
    other.append(label,node("strong",urgent.task.name));
    jump.setAttribute("aria-label","切换到"+urgent.task.name+"，"+issue+(others.length>1?"，另有 "+(others.length-1)+" 项异常":""));
    jump.append(other,icon("right"));
    mobile.append(jump);
  } else {
    compact.append(node("span",entry.task.name),node("span",entries.length+" 项任务","muted"),icon("down"));
  }
  function choice(item, inDialog) {
    const ctrl=rowAction(item.task.name,()=>{
      if (inDialog) byId("admin-dialog").close();
      selectedTask=item.task.task_id;
      renderToday();
    },false,item.task.task_id);
    ctrl.setAttribute("aria-pressed",String(item===entry));
    const label=item.notifyFailed && item.status==="success" ? "通知失败" :
      item.status==="success" ? "已完成" : statusLabels[item.status];
    ctrl.append(markStatus(item.notifyFailed?"failed":item.status,label));
    return ctrl;
  }
  for (const item of entries) buttons.append(choice(item,false));
  return [buttons,mobile];
}

function renderToday() {
  if (!platformUser || !todayReady || byId("today").hidden) return;
  const day=weekDates().at(-1);
  byId("today-date").textContent=day.name+" · "+day.weekday;
  const board=byId("today-tasks");
  const entries=currentEntries();
  const entry=entries.find(e=>e.task.task_id===selectedTask) || entries.find(e=>e.trouble) ||
    entries.find(e=>!e.paused) || entries[0];
  const view=byId("today-view");
  view.hidden=!entry;
  for (const button of view.children) button.setAttribute("aria-pressed",String(button.dataset.view===todayView));
  if (!entry) {
    board.replaceChildren();
    if (!credentials.length && !byId("welcome").hidden) return;
    const intro=credentials.length?empty("暂无可用任务","请在账号页检查开放的模块。")
      : empty("尚未绑定账号","绑定后可在这里查看定时计划和签到结果。");
    intro.append(actionButton(credentials.length?"查看账号":"去绑定账号",()=>{location.hash="#accounts";},"primary"));
    board.append(intro);
    return;
  }
  selectedTask=entry.task.task_id;
  const restore=refocusAfterRender(board);
  board.replaceChildren();
  if (entries.length>1) board.append(...taskSwitcher(entries,entry));
  if (todayView==="account") {
    const summary=deskBox(null,null,"by-account-summary");
    const copy=node("div");
    copy.append(node("h2",headline(entry)),node("p",entry.task.name+" · "+entry.done+" / "+entry.total+" 个"+entry.noun,"muted"));
    summary.append(copy,weekCalendar(entries).querySelector(".week-days"));
    const cards=node("div","","binding-grid");
    for (const credential of orderedBindings(entry.bindings)) cards.append(bindingCard(credential,entry.module,entry.task,true));
    board.append(summary);
    if (entry.notifyFailed) board.append(actionButton("微信通知未发出 · 检查设置",()=>byId("notification-settings").click(),"quiet danger-link"));
    if (taskMessages.has(selectedTask)) board.append(node("p",resultText(taskMessages.get(selectedTask)),"notice error"));
    board.append(cards,scheduleBox(entry));
  } else {
    const grid=node("div","","today-layout");
    const left=node("div","","today-primary");
    const right=node("aside","","today-secondary");
    if (todayView==="timeline") left.append(timelineBox(entry));
    else left.append(taskHero(entry),gameProgress(entry));
    right.append(weekCalendar(entries),scheduleBox(entry));
    grid.append(left,right);
    board.append(grid);
  }
  restore();
}


function orderedBindings(bindings) {
  return bindings.slice().sort((a,b)=>credentials.indexOf(a)-credentials.indexOf(b));
}
function bindingAvatar(binding) {
  const avatar=node("span","","desk-avatar");
  const i=credentials.findIndex(c=>c.credential_id===binding.credential_id);
  avatar.classList.add("tone-"+(i%3));
  avatar.setAttribute("aria-hidden","true");
  if (privateView) avatar.append(icon("person"));
  else avatar.textContent=Array.from(bindingLabel(binding))[0];
  return avatar;
}

function bindingCard(credential,module,task,onToday=false,reveal=false) {
  const id=credential.credential_id;
  const roles=profiles.filter(r=>r.credential_id===id);
  const rows=todayRuns.filter(r=>r.credential_id===id && r.task_id===task?.task_id);
  const result=bindingResult(credential,roles,rows);
  const syncing=pending.has(id);
  const roleMsg=roleMessages.get(id);
  const runMsg=runMessages.get(id);
  const fault=result.failed[0];
  const failedRole=roles.find(r=>r.account_id===fault?.account_id);
  const failure = refreshedLogins.has(id)&&needsUpdate(fault?.summary) ? "登录已更新，请再次执行任务" : reasonForCard(fault,failedRole);
  const expired=needsUpdate(roleMsg?.message)||(!refreshedLogins.has(id)&&needsUpdate(fault?.summary))||needsUpdate(runMsg?.message);
  const busy=running||pending.size>0;
  const blocked=!credential.enabled||module.audience==="paused";
  const retrying=task && makeupTask===task.task_id && result.eligible>0;
  const executing=runMsg?.status==="running"||result.busy;
  const missed=task?.enabled&&!blocked&&result.status==="pending"&&scheduledToday[task.task_id]?.status==="missed";
  const phase=!credential.enabled?"paused":syncing||executing||retrying?"running":
    roleMsg?.error||runMsg?.status==="failed"?"failed":!platformUser?"":!todayReady?"running":missed?"missed":result.status;
  const label=phase==="paused"?"已暂停":syncing?"查询中":executing?"执行中":retrying?"补签中":
    expired?"登录失效":phase==="failed"||phase==="partial"?"待处理":phase==="success"?"已完成":statusLabels[phase];
  const card=node("article","","panel desk-box binding-card");
  card.dataset.binding=id;
  const head=node("div","","binding-top");
  const title=node("div","","line-copy");
  title.append(node("h3",bindingLabel(credential)),node("p",module.display_name+
    (module.account_unit==="账号"?"":" · "+roles.length+" 个角色"),"muted"));
  head.append(bindingAvatar(credential),title);
  if (label) head.append(markStatus(phase,label));
  card.append(head);
  if (module.account_unit!=="账号" && roles.length) {
    const list=node("div","","binding-games");
    const sorted=[...roles].sort((a,b)=>Number(result.failed.some(r=>r.account_id===b.account_id))-
      Number(result.failed.some(r=>r.account_id===a.account_id)));
    for(const role of sorted) {
      const row=node("div","","role-line");
      const record=result.byRole.get(role.account_id);
      const state=record?.status || (blocked || !task?.enabled || !task?.scheduled?"paused":"pending");
      row.append(node("strong",role.metadata?.game_name||"游戏角色"),node("span",roleRegion(role)||"","muted"));
      if(platformUser&&todayReady) row.append(roleIndicator(state));
      list.append(row);
    }
    card.append(list);
  }
  const details=node("details","","card-details");
  details.open=reveal;
  details.dataset.fold=id;
  details.append(node("summary","账号操作与详情"));
  const actions=node("div","","actions binding-controls");
  const controls=node("div","","binding-buttons");
  const entry=task && platformUser ? describeTask(module,task,[credential]) : null;
  const action=entry && runAction(entry,result);
  const update=rowAction("更新登录",()=>openLogin(credential,module),busy||blocked,"login:"+id);
  const settings=rowAction("账号设置",()=>editBinding(credential),busy,"settings:"+id);
  const run=rowAction("运行此账号",()=>runCheckin(id),blocked||busy||!task?.enabled,"run:"+id);
  const sync=module.module_id==="mihoyo" ? rowAction(syncing?"正在查询…":"更新游戏角色",
    ()=>syncAccount(id),blocked||busy,"sync:"+id) : null;

  const log=rowAction("查看记录",()=>openHistory({binding:id,task:task?.task_id}),false,"history:"+id);
  const primary = blocked?settings:expired?update:action || (onToday?log:missed?run:sync||run);
  if (primary===update || primary===action || (missed && primary===run)) primary.classList.add("primary");
  controls.append(primary,primary===settings?log:settings);
  for (const el of [run,update,sync,log]) {
    if (el && !el.parentNode && !(onToday && el===run)) actions.append(el);
  }
  if (onToday) actions.append(button("管理账号",()=>openAccounts(module,task,id)));
  details.append(actions);
  if (!privateView && module.account_unit!=="账号" && roles.length) {
    const list=node("ul","","role-list");
    for (const role of roles) {
      const item=node("li","","role");
      item.append(node("span",[roleTitle(role),role.name,role.external_uid && "UID "+role.external_uid].filter(Boolean).join(" · ")));
      list.append(item);
    }
    details.append(list);
  }
  if (blocked || !task?.enabled) {
    card.append(node("p",!credential.enabled?"在账号设置中可重新启用。":blocked?"模块已暂停。":"个人任务已暂停，请在今日的自动签到中启用。","muted"));
  }

  const msg = retrying ? "正在核对并补签…" : syncing ? "正在查询角色…" :
    roleMsg?.message || (!runMsg && failure);
  if (msg) {
    const info=node("p",retrying||syncing?msg:resultText(msg,roleMsg?.error||failure?"需要处理":"查询完成"),
      (!retrying && !syncing && (roleMsg?.error || failure))?"history-error":"muted");
    info.setAttribute("role","status");
    card.append(info);
  }
  if (runMsg) {
    const feedback=node("div","","card-run-feedback");
    feedback.setAttribute("role","status");
    renderRunFeedback(feedback,runMsg);
    card.append(feedback);
  }
  card.append(controls,details);
  return card;
}

function reasonForCard(fault,role) {
  if (!fault) return "";
  return [role && roleTitle(role), resultText(fault.summary)].filter(Boolean).join(" · ");
}
function roleIndicator(status) {
  const tag=node("span","","role-indicator "+status);
  tag.title=statusLabels[status]||"未执行";
  tag.setAttribute("role","img");
  tag.setAttribute("aria-label",tag.title);
  tag.append(icon(status==="success"?"check":["failed","interrupted"].includes(status)?"alert":
    ["paused","skipped"].includes(status)?"minus":"clock"));
  return tag;
}

function renderAccounts(revealRolesFor) {
  const module=activeModule();
  const task=activeTask();
  const visible=credentials.filter(c=>c.module_id===module?.module_id);
  const unit=module?.account_unit||"账号";
  const query=byId("account-search").value.trim().toLowerCase();
  const matched=visible.filter(c=>!query||[bindingLabel(c),...profiles.filter(r=>r.credential_id===c.credential_id)
    .flatMap(role=>[roleTitle(role),...privateView?[]:[role.name,role.external_uid]])].join(" ").toLowerCase().includes(query));
  byId("accounts-title").textContent=module?"我的账号":"绑定账号";
  byId("account-count").textContent=query?matched.length+" / "+visible.length+" 个账号":visible.length+" 个账号";
  byId("add-account").disabled=!module||module.audience==="paused"||running||pending.size>0;
  byId("add-account").replaceChildren(icon("plus"),module?"绑定"+module.display_name:"绑定账号");
  byId("run-all").disabled=!visible.some(c=>c.enabled)||!task?.enabled||module?.audience==="paused"||running||pending.size>0;
  // 单账号错过定时时，卡片已提供直接入口，避免同一屏出现两个相同操作。
  const singleMiss = visible.length===1 && scheduledToday[task?.task_id]?.status==="missed";
  byId("run-all").hidden=Boolean(query)||!visible.length||singleMiss;
  byId("account-search").parentNode.hidden=visible.length<2&&!query;
  byId("account-order").hidden=visible.length<2;
  byId("account-order").disabled=running||pending.size>0;
  byId("account-toolbar").hidden=!visible.length&&catalog.length<2&&!(module?.tasks.length>1);
  const restore=refocusAfterRender(accounts);
  accounts.classList.add("binding-grid");
  accounts.replaceChildren(...matched.map(c=>bindingCard(c,module,task,false,revealRolesFor===c.credential_id)));
  if (!matched.length) {
    const intro=empty(query?"没有匹配的账号":module?"还没有绑定账号":"暂无开放的签到模块",
      query?"试试其他备注、游戏名或区服。":module?"点击上方按钮，选择登录方式。":"");
    if (query) intro.append(button("清空搜索",()=>{byId("account-search").value="";renderAccounts();}));
    accounts.append(intro);
  }
  restore();
  if (accountToReveal && !byId("accounts").hidden) {
    const card=[...accounts.children].find(el=>el.dataset.binding===accountToReveal);
    if (card) {
      card.scrollIntoView({block:"nearest"});
      card.classList.add("just-selected");
      accountToReveal="";
    }
  }
}
