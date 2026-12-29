"use strict";

let schedulerState = "unknown";
const schedulerLabels = {
  starting:"定时启动中", healthy:"定时服务正常", stopped:"定时未启动",
  stale:"巡检超时", error:"巡检失败", unknown:"状态待确认"
};

function setScheduler(mode) {
  schedulerState = mode.scheduler_state || (mode.scheduler_enabled ? "healthy" : "stopped");
  schedulerEnabled = schedulerState === "healthy";
}

function schedulerText() {
  return schedulerLabels[schedulerState] || schedulerLabels.unknown;
}

function drawHeartbeat() {
  const tag = byId("service-status");
  tag.className = "heartbeat " + (schedulerEnabled ? "service-on" : schedulerState==="starting"?"muted":"history-error");
  tag.title = "最近成功巡检 · " + stamp(protection?.checked);
  tag.replaceChildren(icon(schedulerEnabled ? "pulse" : schedulerState==="starting" ? "clock" : "alert"),
    schedulerEnabled ? "调度在线" : schedulerText());
  if (schedulerEnabled && protection?.checked) {
    const time = beijingClock.format(new Date(protection.checked));
    tag.append(node("span",time+" 巡检","heartbeat-time"));
  }
}

async function refreshWorkbench() {
  if (document.hidden || !platformUser || platformUser.role !== "admin" || byId("admin").hidden ||
      (byId("admin-overview").hidden && byId("admin-operations").hidden) ||
      byId("refresh-admin").disabled || document.querySelector("dialog[open],form[data-dirty],form[data-saving],#admin :active")) return;
  await refreshAdmin(false);
}

function showPlanIssue(issue) {
  const task = catalog.flatMap(m=>m.tasks).find(t=>t.task_id===issue.task_id);
  const copy = facts(["任务",taskLabel(issue.task_id)],["用户",userLabel(issue)],
    ["原定时间",stamp(issue.planned_at)],["原定结果",statusLabels[issue.status]],["最近巡检",stamp(protection?.checked)]);
  const note = issue.status === "missed" ? "在允许的补跑时间内没有启动。请核对定时计划和服务状态。" :
    "本次定时没有完整执行。请在账号记录中核对结果，避免重复操作。";
  const actions = node("div","","actions");
  const close = () => byId("admin-dialog").close();
  actions.append(button("查看用户记录",()=>{close(); void inspectPlatformUser(issue.user_id);}));
  if (platformUser.id===issue.user_id && task) {
    actions.append(actionButton("查看今日任务",()=>{close(); openTodayTask(task.task_id);},"primary"));
  } else {
    actions.append(actionButton("检查定时设置",()=>{close(); showAdminPanel("admin-schedules");},"primary"));
  }
  adminDialog("定时执行详情",copy,node("p",note,"muted"),actions);
}

function versionLabel(info) {
  const labels = {unchecked:"尚未检查",unavailable:"检查失败，稍后重试",current:"已是最新版本",
    available:"可更新至 "+info.latest,ahead:"高于最新正式版"};
  return labels[info.status] || labels.unchecked;
}

const archiveKinds = {daily:"自动备份",manual:"手动备份",safety:"恢复前备份"};
const localTime = value => stamp(value * 1000);
const briefTime = seconds => new Intl.DateTimeFormat("zh-CN",{
  timeZone:"Asia/Shanghai", month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"
}).format(new Date(seconds * 1000));
const fileSize = value => value < 1048576 ? Math.ceil(value/1024)+" KB" : (value/1048576).toFixed(1)+" MB";

function maintenanceBox(data) {
  const panel = node("div","","maintenance-lines");
  const info = data.maintenanceInfo;
  if (!info?.version) {
    panel.append(deskLine("维护信息暂不可用","刷新后重试",()=>refreshAdmin(),pict("refresh","orange")));
    return panel;
  }
  const {version,backups,error,busy} = info;
  const latest = backups[0];
  const when = latest ? "最近备份 "+briefTime(latest.created) : "等待首次自动备份";
  const inspect = actionButton("查看版本",()=>versionDialog(info),"subtle-button");
  const open = actionButton("管理备份",()=>backupDialog(info),"subtle-button");
  const release = deskLine("签到台 "+version.current.replace("checkin-",""),
    "更新于 "+briefTime(version.installed_at),null,pict("layers","violet"),inspect);
  const status = node("span",versionLabel(version),"release-status");
  release.querySelector(".muted").append(status);
  panel.append(release);
  const vault = deskLine("自动备份",error || (busy ? "正在创建加密备份…" : when),null,
    pict("archive",error ? "orange" : "blue"),open);
  if (error) vault.classList.add("has-error");
  panel.append(vault);
  return panel;
}


function versionDialog(info) {
  const meta = info.version;
  const text = versionLabel(meta);
  const signal = deskLine(text,meta.checked_at?"检查于 "+localTime(meta.checked_at):"检查 GitHub 最新正式版",
    null,pict(meta.status==="current"?"check":"layers",meta.status==="unavailable"?"orange":""));
  signal.classList.add("version-signal");
  const message = node("p","","notice");
  const check = actionButton("检查更新",async()=>{
    check.disabled = true;
    check.textContent = "检查中…";
    try {
      info.version = await api("/api/admin/maintenance/version","POST");
      if (!check.isConnected || !platformUser) return;
      versionDialog(info);
      renderOperations(protection);
    } catch (error) {
      notice(message,error.message,true);
      check.disabled = false;
      check.textContent = "重新检查";
    }
  },"primary");
  adminDialog("系统版本",signal,facts(["当前版本",meta.current],["本站更新时间",localTime(meta.installed_at)],
    ["最新正式版",meta.latest||"未获取"]),node("p","检查结果缓存 1 分钟。正式版发布后，自动更新需要几分钟。","muted"),message,check);
}

function backupDialog(info, feedback="") {
  const tip = node("p","每天自动备份一次，在服务器上加密保存 7 天。","muted");
  const alert = node("p","","notice");
  alert.setAttribute("role","status");
  notice(alert,feedback || info.error,Boolean(!feedback && info.error));
  const list = node("div","","archive-list");
  const create = actionButton("立即备份",async()=>{
    create.disabled = true;
    create.textContent = "备份中…";
    notice(alert,"");
    try {
      const response = await api("/api/admin/maintenance/backups","POST");
      if (!platformUser) return;
      Object.assign(info,response);
      if (create.isConnected) backupDialog(info,"已创建并校验备份");
      if (protection) {
        protection.maintenanceInfo=info;
        renderOperations(protection);
        renderOverview(protection);
      }
    } catch(error) {
      notice(alert,error.message,true);
      create.disabled=false;
      create.textContent="立即备份";
    }
  },"primary","archive");
  create.disabled=info.busy;
  for (const item of info.backups) {
    const verify = actionButton("校验",async()=>{
      verify.disabled = true;
      verify.textContent = "校验中";
      try {
        const stats = await api("/api/admin/maintenance/backups/"+encodeURIComponent(item.id)+"/verify","POST");
        if (verify.isConnected && platformUser) inspectBackup(item,stats,info);
      } catch (error) {
        notice(alert,error.message,true);
        alert.scrollIntoView({block:"nearest"});
      } finally {
        verify.textContent = "校验";
        verify.disabled = false;
      }
    },"subtle-button");
    verify.setAttribute("aria-label","校验 "+localTime(item.created)+" 的备份");
    list.append(deskLine(localTime(item.created),archiveKinds[item.kind]+" · "+fileSize(item.size),null,null,verify));
  }
  if (!info.backups.length) list.append(node("p",info.busy?"备份中，请稍后刷新":"暂无可用备份","muted"));
  const actions=node("div","","vault-heading");
  actions.append(node("strong","可用备份 · "+info.backups.length),create);
  adminDialog("备份与恢复",tip,actions,alert,list,
    node("p","校验后可恢复配置与记录。完整迁移请在服务器上操作。","muted"));
}

function inspectBackup(item, stats, info) {
  const enabled = Boolean(protection?.policy.maintenance);
  const detail = facts(["备份时间",localTime(item.created)],["用户 / 绑定",stats.users+" / "+stats.bindings],
    ["运行记录",stats.runs+" 条"]);
  const note = node("p","在线恢复会还原定时、名额和操作限制，补回缺失的近期记录。账号、凭据、访问权限、注册开关和现有记录保持不变。","muted");
  const actions=node("div","","actions");
  actions.append(button("返回备份",()=>backupDialog(info)));
  if (enabled) actions.append(button("继续恢复",()=>restoreDialog(item,info)));
  else actions.append(button("前往维护设置",()=>{
    byId("admin-dialog").close();
    showAdminPanel("admin-platform");
    byId("admin-platform").querySelector('[data-entry="resources"]')?.click();
  }));
  actions.lastElementChild.classList.add("primary");
  const lock = enabled ? "已开启维护模式。执行前将自动创建一份备份。" : "恢复前需在「平台设置 → 负载与维护」开启维护模式。";
  adminDialog("备份校验通过",detail,note,node("p",lock,"notice"),actions);
}


// 密码只随本次确认发送，取消、失败、完成或切换窗口都收起明文。
function confirmSensitive({title,detail,phrase,caption,submit,onCancel,onConfirm}) {
  const form=node("form","","sensitive-confirm");
  const instructions=node("div","","sensitive-note");
  instructions.append(node("strong",title),node("p",detail));
  const agree=Object.assign(node("input"),{id:"confirm-target",required:true,autocomplete:"off",
    autocapitalize:"off",spellcheck:false,placeholder:"输入上方确认内容"});
  const password=Object.assign(node("input"),{id:"confirm-current",type:"password",autocomplete:"current-password",
    placeholder:"输入当前签到台密码",required:true});
  const targetLabel=node("label",caption+"「"+phrase+"」");
  const passwordLabel=node("label","当前签到台密码");
  targetLabel.htmlFor=agree.id;
  passwordLabel.htmlFor=password.id;
  const feedback=node("p","","notice");
  feedback.setAttribute("role","status");
  const cancel=button("取消",onCancel);
  const send=node("button",submit,"danger-confirm");
  send.type="submit";
  const actions=node("div","","actions");
  actions.append(cancel,send);
  form.append(instructions,targetLabel,agree,passwordLabel,password,feedback,actions);
  passwordControl(password,"当前签到台密码");
  const check=()=>{
    const passwordError = password.value && passwordProblem(password.value,false);
    send.disabled=Boolean(form.dataset.saving)||agree.value!==phrase||!password.value||Boolean(passwordError);
    if (passwordError) notice(feedback,passwordError,true);
    const mismatch = Boolean(agree.value) && (!phrase.startsWith(agree.value) || (password.value && agree.value!==phrase));
    agree.setAttribute("aria-invalid",String(Boolean(mismatch)));
    if (!form.dataset.saving && mismatch) notice(feedback,"请与上方「"+phrase+"」完全一致。",true);
  };
  form.oninput=()=>{notice(feedback,"");check();};
  agree.addEventListener("blur",()=>{
    if (agree.value && agree.value!==phrase) notice(feedback,"请与上方「"+phrase+"」完全一致。",true);
  });
  form.onsubmit=async event=>{
    event.preventDefault();
    if (send.disabled || agree.value!==phrase || !password.value) return;
    form.dataset.saving="true";
    cancel.disabled=send.disabled=agree.disabled=password.disabled=true;
    send.textContent="处理中…";
    try {
      await onConfirm(agree.value,password.value);
    } catch (error) {
      notice(feedback,error.message,true);
    } finally {
      password.value="";
      delete form.dataset.saving;
      cancel.disabled=agree.disabled=password.disabled=false;
      send.textContent=submit;
      check();
    }
  };
  check();
  return form;
}

function restoreDialog(item,info) {
  if (revealRequired()) return;
  const confirm = confirmSensitive({
    title:"恢复至 "+localTime(item.created),
    detail:"仅恢复全局配置和缺失记录。恢复后仍处于维护模式，核对后请手动关闭。",
    phrase:"恢复配置和记录", caption:"输入",submit:"确认恢复",onCancel:()=>backupDialog(info),
    onConfirm:async (confirmation,current_password)=>{
      const result = await api("/api/admin/maintenance/restore","POST",{snapshot:item.id,current_password,confirmation});
      byId("admin-dialog").close();
      await refreshAdmin();
      feedbackToast("已恢复配置，补回 "+result.restored_runs+" 条记录。请核对维护模式。");
    }
  });
  adminDialog("确认恢复",confirm);
}

async function startClosure() {
  if (platformUser?.role!=="user" || revealRequired() || !confirmLeavingSettings(byId("admin-dialog"))) return;
  const owner = platformUser;
  const panel = node("p","正在核对绑定数量…","muted");
  adminDialog("注销签到台账号",panel);
  try {
    const list = await api("/api/credentials");
    if (!panel.isConnected || platformUser!==owner) return;
    const confirm=confirmSensitive({
      title:"将永久删除账号及 "+list.length+" 个绑定",
      detail:"所有设备会退出登录。角色、推送码、个人设置和记录均会清除，无法恢复。不会注销第三方账号。加密备份最长保留 7 天，恢复时会排除已注销用户。",
      phrase:owner.username,caption:"输入当前用户名",submit:"永久注销",onCancel:()=>showProfile(),
      onConfirm:async(username,current_password)=>{
        await api("/api/auth/me","DELETE",{username,current_password,binding_count:list.length});
        sessionChannel?.postMessage("changed");
        expireSession("closed");
      }
    });
    adminDialog("注销签到台账号",confirm);
  } catch (error) {
    if (panel.isConnected) notice(panel,error.message,true);
  }
}
