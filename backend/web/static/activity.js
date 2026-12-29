"use strict";

// 日期以北京时间为准；用 UTC 做纯日历运算，避免随访问者的时区变化。
function weekDates() {
  const today = new Date(beijingDay()+"T00:00:00Z");
  return Array.from({length:7},(_,index)=>{
    const day = new Date(today);
    day.setUTCDate(today.getUTCDate() - 6 + index);
    return {key:day.toISOString().slice(0,10),number:day.getUTCDate(),
      name:(day.getUTCMonth()+1)+"月"+day.getUTCDate()+"日",weekday:"周"+"日一二三四五六"[day.getUTCDay()]};
  });
}

function populateDates(selected=byId("history-date").value) {
  const control = byId("history-date");
  const options = weekDates().reverse().map(day=>new Option(day.name+" "+day.weekday,day.key));
  control.replaceChildren(new Option("全部日期",""),...options);
  if (options.some(option=>option.value===selected)) control.value = selected;
}

function openHistory({day="", task="", binding="", failed=false}={}) {
  populateDates(day);
  byId("history-account").value = binding;
  byId("history-task").value = task;
  byId("history-failed").checked = failed;
  useHistory(false);
  historyOffset = 0;
  if (location.hash === "#history") {
    void loadHistory(false,true);
    void loadScheduleIssues().catch(e=>notice(byId("history-status"),e.message,true));
  } else location.hash = "#history";
}

function batchStatus(batch) {
  if (batch.running) return "running";
  if (batch.errors) return batch.done ? "partial" : "failed";
  if (batch.skipped) return batch.done ? "partial" : "skipped";
  return "success";
}

function runCaption(run, includeName=false) {
  const role = profiles.find(r=>r.credential_id===run.credential_id && r.account_id===run.account_id);
  const meta = role?.metadata || {};
  const binding = credentials.find(c=>c.credential_id===run.credential_id);
  const label = binding || run.credential_name ? bindingLabel(binding || run) : "已解绑账号";
  return [label, meta.game_name, meta.region_name || meta.region,
    !privateView && includeName && role?.name].filter(Boolean).join(" · ");
}


function renderBatches() {
  const groups = new Map();
  const dates = new Map(weekDates().map(day=>[day.key,day]));
  const filter = byId("history-account").value;
  history.replaceChildren();
  for (const batch of visibleRuns) {
    if (!groups.has(batch.day)) {
      const day = dates.get(batch.day);
      const group = deskBox("","","batch-list");
      groups.set(batch.day,group);
      history.append(node("h3",day ? day.name+" · "+day.weekday : batch.day,"batch-date"),group);
    }
    const state = batchStatus(batch);
    const badge = markStatus(state,state==="success" ? "已完成" : statusLabels[state]);
    const count = batch.total>1 ? batch.done+" / "+batch.total+" 项完成" : runCaption(batch);
    const subtitle = batch.problem ? runCaption(batch)+" · "+resultText(batch.problem) : count;
    const row = deskLine(taskLabel(batch.task_id),subtitle,()=>showBatch(batch,filter),
      node("time",beijingClock.format(new Date(batch.started_at))),badge);
    if (batch.errors) row.classList.add("has-error");
    groups.get(batch.day).append(row);
  }
  if (!visibleRuns.length) {
    const message = empty("暂无符合条件的签到记录","可调整日期、账号或任务筛选。");
    message.classList.add("no-batches");
    history.append(message);
  }
  renderScheduleIssues();
}


async function loadHistory(append=false, reset=false) {
  const request = ++historyRequest;
  populateDates();
  renderScheduleIssues();
  const more = byId("history-more");
  const fields = {day:"history-date",credential_id:"history-account",task_id:"history-task"};
  const query = new URLSearchParams();
  for (const [key,id] of Object.entries(fields)) if (byId(id).value) query.set(key,byId(id).value);
  if (byId("history-failed").checked) query.set("failed_only","true");
  byId("clear-filters").hidden = !query.toString();
  const offset = append ? historyOffset : 0;
  const wanted = reset || append ? 20 : Math.max(20,historyOffset);
  more.disabled = byId("refresh-history").disabled = true;
  history.setAttribute("aria-busy","true");
  notice(byId("history-status"),"");
  if (reset) {
    historyOffset = 0;
    visibleRuns = [];
    more.hidden = true;
    history.replaceChildren();
  }
  try {
    const results = [];
    let hasMore;
    do {
      const size = Math.min(50,wanted-results.length);
      query.set("offset",offset+results.length);
      query.set("limit",size+1);
      const rows = await api("/api/activity/batches?"+query);
      if (request!==historyRequest || requests.signal.aborted) return;
      results.push(...rows.slice(0,size));
      hasMore = rows.length>size;
    } while (hasMore && results.length<wanted);
    historyOffset = offset+results.length;
    const records = append ? [...visibleRuns,...results] : results;
    visibleRuns = [...new Map(records.map(r=>[JSON.stringify([r.day,r.task_id,r.batch]),r])).values()];
    more.hidden = !hasMore;
    renderBatches();
  } catch (error) {
    if (request===historyRequest) notice(byId("history-status"),error.message,true);
  } finally {
    if (request===historyRequest) {
      history.setAttribute("aria-busy","false");
      more.disabled = byId("refresh-history").disabled = false;
    }
  }
}

async function showBatch(batch,filter="") {
  const panel = node("div","正在读取明细…","batch-items");
  panel.setAttribute("aria-live","polite");
  adminDialog(taskLabel(batch.task_id),panel);
  const query = filter ? "?credential_id="+encodeURIComponent(filter) : "";
  try {
    const rows = await api("/api/activity/batches/"+encodeURIComponent(batch.run_id)+query);
    if (!panel.isConnected || requests.signal.aborted) return;
    panel.replaceChildren(node("p",stamp(batch.started_at)+" · "+batch.done+" / "+batch.total+" 项完成","muted"));
    const completed = [];
    for (const row of rows) {
      const entry = node("section","","batch-detail");
      const name = node("div","","box-heading");
      name.append(node("strong",runCaption(row,true)),stateLabel(row.status));
      entry.append(name);
      const items = row.items || [];
      if (items.length && !privateView) {
        for (const item of items) {
          const desc = [...new Set([item.role_uid && "UID "+item.role_uid,item.message,item.reward].filter(Boolean))];
          if (desc.length) entry.append(node("p",desc.join(" · "),"muted"));
        }
      } else if (row.summary && (!privateView || row.status!=="success")) {
        entry.append(node("p",resultText(row.summary),"muted"));
      }
      if (row.status==="success" && batch.errors) completed.push(entry);
      else panel.append(entry);
    }
    if (completed.length) panel.append(fold("已完成 "+completed.length+" 项",completed));
    if (platformUser && batch.errors && batch.day===beijingDay() &&
        catalog.some(mod=>mod.tasks.some(t=>t.task_id===batch.task_id))) {
      panel.append(button("查看今日任务",()=>{
        byId("admin-dialog").close();
        openTodayTask(batch.task_id);
      }));
    }
  } catch (error) {
    if (panel.isConnected) panel.replaceChildren(node("p",error.message,"notice error"),
      button("重新读取",()=>showBatch(batch,filter)));
  }
}
