"use strict";

function updateAdminTitle(panelId) {
  const active = adminViews.find(view=>view.dataset.adminView===panelId);
  byId("admin-title").textContent=active?.textContent.trim() || "工作台";
  const health = byId("service-status");
  health.hidden=panelId!=="admin-overview";
  health.className=schedulerEnabled?"service-on":"history-error";
  health.replaceChildren(icon(schedulerEnabled?"check":"alert"),schedulerEnabled?"定时服务正常":"定时未启动");
}

function renderSchedules() {
  if (!protection) return;
  byId("scheduler-status").textContent=schedulerEnabled?"每日计划 · 北京时间":"定时服务未启动，仍可保存计划";
  const board = byId("schedule-list");
  const restore=refocusAfterRender(board);
  const tasks=deskBox("任务计划",node("span","北京时间","muted"));
  for (const module of catalog) {
    for (const task of module.tasks) {
      const detail = !task.scheduled?"暂停 · 原定 "+task.time:module.audience==="paused"?"模块已暂停":"每天 "+task.time;
      const edit = rowAction("定时设置",()=>{
        const editor = scheduleEditor(module, task);
        const plan = protection.plans?.[task.task_id];
        const today = Object.entries(plan?.today||{}).map(([state,n])=>(statusLabels[state]||state)+" "+n);
        const summary = facts(["今日定时", today.join(" · ") || "暂无记录"],["上次计划",stamp(plan?.last?.planned_at)]);
        adminDialog(task.name+" · 定时设置",editor,fold("运行情况",[summary]));
      },false,"schedule:"+task.task_id);
      edit.className="subtle-button";
      tasks.append(deskLine(task.name,detail,null,pict(task.supports_makeup?"game":"clock",task.scheduled?"":"blue"),edit));
    }
  }
  const quota=deskBox("开放范围与名额");
  for (const m of protection.modules) {
    const actions=node("div","","actions");
    const members = button("用户权限",()=>moduleMembers(m));
    members.className="quiet";
    actions.append(members,actionButton("调整名额",()=>moduleSettings(m),"subtle-button"));
    const row=deskLine(m.name,modes[m.audience],null,null,actions);
    row.classList.add("quota-row");
    row.append(capacity(m));
    quota.append(row);
  }
  board.replaceChildren(tasks,quota);
  restore();
}

function issueRow(issue) {
  const delivery = issue.kind==="notification" || issue.kind==="retry";
  const kind = {
    notification:"微信通知提交失败", retry:"通知将自动重试，无需重复签到", login:"登录已失效，需本人更新登录",
    schedule:statusLabels[issue.status] || "定时任务异常", run:issue.reason || "执行失败"
  }[issue.kind];
  const label = [userLabel(issue),issue.binding&&bindingLabel(issue)].filter(Boolean).join(" · ");
  const problem = [issue.game||taskLabel(issue.task_id),issue.region,kind].filter(Boolean).join(" · ");
  const action = delivery ? button("查看通知",()=>adminDialog("通知记录",
    logViewer("/api/admin/notifications?owner="+encodeURIComponent(issue.user_id),"admin",issue.delivery_state!=="sending"))) :
    button("查看用户",()=>inspectPlatformUser(issue.user_id,issue.credential_id));
  action.className="quiet";
  const badge = pict(delivery?"bell":issue.kind==="login"?"lock":"alert","blue");
  return delivery || issue.kind==="schedule" || issue.status==="interrupted"
    ? deskLine(problem,label,null,badge,action) : deskLine(label,problem,null,badge,action);
}

function issueSection(name,items,cls="") {
  const group=deskBox(name+" · "+items.length+" 项",null,"issue-list "+cls);
  group.append(...items.slice(0,3));
  if (items.length>3) group.append(fold("其余 "+(items.length-3)+" 项",items.slice(3)));
  return group;
}


function renderOverview(data) {
  const {policy,results,issues}=data;
  const root=byId("admin-overview");
  const restore=refocusAfterRender(root);
  const pendingAdmin=[],users=[],automatic=[];
  function alert(title,detail,target) {
    pendingAdmin.push(deskLine(title,detail,null,pict("alert","orange"),
      actionButton("查看设置",()=>showAdminPanel(target),"primary")));
  }
  if (!schedulerEnabled) alert("定时服务未启动","请检查服务器上的调度配置。","admin-operations");
  if (policy.maintenance) alert("维护模式中","普通用户的访问与定时任务已暂停。","admin-platform");
  if (data.protected) alert("资源保护中","暂缓注册、新增绑定和手动执行。","admin-operations");
  if (data.registration_protected) alert("注册保护中","异常注册过多，暂时停止新用户注册。","admin-platform");
  for (const issue of issues) {
    const group = issue.kind==="retry"?automatic:
      ["schedule","notification"].includes(issue.kind) || (issue.status==="interrupted" && issue.kind==="run") ? pendingAdmin : users;
    group.push(issueRow(issue));
  }
  const count=Object.values(results).reduce((n,x)=>n+x,0);
  const mode=!policy.registration?"注册已关闭":data.protected||data.registration_protected||policy.maintenance?"注册暂停":
    data.users>=policy.users?"注册已满":data.today>=policy.daily?"今日名额已满":"开放注册";
  const metrics=node("div","","metrics panel");
  metrics.append(metric("定时成功",(results.success||0)+" / "+count,"今日已启动或登记的计划","admin-schedules"),
    metric("平台人数",data.users+" / "+policy.users,mode+" · 今日新增 "+data.today+" 人","admin-users-panel"),
    automatic.length ? metric("重试中",automatic.length,"通知自动重试","admin-operations") :
      metric("执行中",data.active,data.queued+" 个排队中","admin-operations"));
  const calm=node("p","","overview-ok");
  calm.append(icon("check"),"暂无需要管理员处理的问题");
  root.replaceChildren(pendingAdmin.length?issueSection("需要你处理",pendingAdmin,"priority"):calm,metrics);
  if (users.length) root.append(issueSection("等待用户处理",users));
  if (automatic.length) root.append(issueSection("系统自动重试",automatic));
  const usage=deskBox("模块用量",actionButton("管理模块",()=>showAdminPanel("admin-schedules"),"quiet"));
  const list=node("div","","usage-results");
  for (const info of data.modules) {
    const control=button("",()=>moduleSettings(info));
    control.className="usage-entry";
    const title=node("span","","box-heading");
    title.append(node("strong",info.name),node("span",modes[info.audience],"muted"));
    control.append(title,capacity(info));
    list.append(control);
  }
  usage.append(list);
  root.append(usage);
  updateAdminTitle(adminViews.find(v=>v.getAttribute("aria-pressed")==="true")?.dataset.adminView);
  restore();
}
