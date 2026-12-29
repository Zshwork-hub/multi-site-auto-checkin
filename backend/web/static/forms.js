"use strict";

// 所有登录入口共用一个可见性控件。每次只显示一栏，焦点离开、窗口切换时自动遮盖。
function hidePasswords(container = document) {
  for (const wrapper of container.querySelectorAll(".secret-field")) wrapper.reveal(false);
}

function passwordControl(input, label) {
  const wrapper = node("div", "", "secret-field");
  const eye = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  eye.setAttribute("viewBox", "0 0 24 24");
  eye.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(eye.namespaceURI, "path");
  path.setAttribute("d","M2 12Q12-4 22 12Q12 28 2 12Z M15 12a3 3 0 1 1-6 0a3 3 0 1 1 6 0");
  eye.append(path);
  const caption = node("span");
  const toggle = button("", () => {
    if (input.disabled) return;
    const visible = input.type === "password";
    hidePasswords();
    wrapper.reveal(visible);
    input.focus({preventScroll:true});
  });
  toggle.className = "reveal";
  toggle.append(eye, caption);
  if (input.id) toggle.setAttribute("aria-controls", input.id);
  wrapper.reveal = visible => {
    input.type = visible ? "text" : "password";
    caption.textContent = visible ? "隐藏" : "显示";
    toggle.setAttribute("aria-label", caption.textContent + (input.labels?.[0]?.textContent || label));
    toggle.setAttribute("aria-pressed", String(visible));
  };
  wrapper.reveal(false);
  wrapper.addEventListener("focusout", e => {
    if (!wrapper.contains(e.relatedTarget)) wrapper.reveal(false);
  });
  toggle.addEventListener("pointerdown", event => {
    if (document.activeElement === input) event.preventDefault();
  });
  input.spellcheck = false;
  input.autocapitalize = "off";
  input.before(wrapper);
  wrapper.append(input, toggle);
  return wrapper;
}

// 注册、重置和个人设置共用相同的提示。已有账号登录只检查输入范围。
const newNameHint = "以字母或汉字开头，可加数字和 . _ -";
const newPasswordHint = "建议组合几个无关的词，避开用户名";
const nameExample = "3～16 个字符，如 晴川_07";
const passwordExample = "设置 15～64 位密码";
const comparable = value => value.normalize("NFKC").trim().toLowerCase();

function nameProblem(raw, creating) {
  const value = raw.trim();
  const count = [...value].length;
  if (!count) return "请输入签到台用户名";
  if (!creating) {
    if (count<3 || count>40) return "请核对登录用户名，长度应为 3～40 个字符";
    if (/[^\p{L}\p{N}._-]/u.test(value)) return "请输入签到台用户名，可用文字、数字和 . _ -";
    return "";
  }
  if (count<3 || count>16) return "用户名须为 3～16 个字符";
  if (!/^\p{L}/u.test(value)) return "用户名请以字母或汉字开头";
  if (/[^\p{L}\p{Nd}._-]/u.test(value)) return "用户名只能用字母、汉字、数字和 . _ -";
  if (/[._-]{2}|[._-]$/u.test(value)) return "用户名中的 . _ - 不能连用或放在末尾";
  return "";
}

function passwordProblem(raw, creating, username="") {
  if (!raw) return creating ? "请输入新密码" : "请输入签到台密码";
  const count = [...raw].length;
  if (!creating) return count>128 ? "请核对密码，最多 128 个字符" : "";
  if (count<15 || count>64) return "新密码须为 15～64 个字符";
  if (/[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(raw)) return "密码中不能包含换行或控制字符";
  const value = comparable(raw);
  if (!/[^\s\p{Cf}]/u.test(value)) return "密码不能全是空白或不可见字符";
  if (username && comparable(username)===value) return "密码不能与用户名相同";
  const sequences = ["0123456789","abcdefghijklmnopqrstuvwxyz","qwertyuiopasdfghjklzxcvbnm"];
  if ([...value].length===1 || (value+value).slice(1,-1).includes(value) ||
      sequences.some(seq=>seq.repeat(8).includes(value)||[...seq].reverse().join("").repeat(8).includes(value))) {
    return "请避开重复或连续字符，试试几个无关的词";
  }
  if (/^(?:password|passw0rd|qwerty|admin|administrator|letmein|iloveyou|checkin)[^\p{L}\p{Nl}\p{No}]*$/u.test(value)) {
    return "这个密码太常见，请换一个更难猜的长密码";
  }
  return "";
}

function authMessage(input, message="") {
  const hint = byId(input.getAttribute("aria-describedby"));
  hint.textContent = message || input.dataset.hint || "";
  hint.classList.toggle("error", Boolean(message));
  hint.hidden = !hint.textContent;
  input.setAttribute("aria-invalid", String(Boolean(message)));
}

// 按 Unicode 字符计数。输入过长时给出错误，避免把粘贴的密码静默截短。
function configurePlatformFields(mode) {
  const creating = mode!=="login";
  const name = byId("platform-name");
  const password = byId("platform-password");
  name.placeholder = creating ? nameExample : "输入用户名，不区分大小写";
  name.dataset.hint = mode==="register" ? newNameHint : "";
  password.placeholder = creating ? passwordExample : "输入密码，区分大小写";
  password.dataset.hint = creating ? newPasswordHint : "";
  password.autocomplete = creating ? "new-password" : "current-password";
  hidePasswords(byId("platform-login"));
  for (const input of [name,password,byId("captcha-answer")]) authMessage(input);
}

function checkPlatformField(input) {
  const mode = byId("platform-auth").dataset.mode;
  let message = "";
  if (input.id==="platform-name" && mode!=="reset") {
    message = nameProblem(input.value,mode==="register");
  } else if (input.id==="platform-password") {
    message = passwordProblem(input.value,mode!=="login",mode==="register" ? byId("platform-name").value : "");
  } else if (input.id==="captcha-answer" && mode==="register" && !/^[A-Za-z0-9]{5}$/.test(input.value)) {
    message = "请输入图片中的 5 位字符";
  }
  authMessage(input,message);
  return !message;
}

function checkPlatformForm() {
  const inputs = [...byId("platform-login").querySelectorAll("input[required]")];
  const bad = inputs.filter(input=>!checkPlatformField(input));
  if (bad.length) bad[0].focus();
  return !bad.length;
}

function initializeForms() {
  const form = byId("platform-login");
  for (const input of form.querySelectorAll("input")) {
    input.addEventListener("blur",()=>{
      if (input.required && input.value) checkPlatformField(input);
    });
    input.addEventListener("input", event=>{
      if (event.isComposing) return;
      if (input.getAttribute("aria-invalid")==="true") checkPlatformField(input);
      if (input.id==="platform-name" && registration && byId("platform-password").getAttribute("aria-invalid")==="true") {
        checkPlatformField(byId("platform-password"));
      }
    });
  }
  for (const input of document.querySelectorAll('input[type="password"]')) {
    passwordControl(input, input.labels[0].textContent);
  }
  window.addEventListener("blur", () => hidePasswords());
  // 长时间停留在改时间页面，跨过计划时刻后及时更新预览。
  const refreshClock = () => document.querySelector(".schedule-editor")?.refreshPreview();
  window.addEventListener("focus", refreshClock);
  window.setInterval(refreshClock, 30000);
  document.addEventListener("visibilitychange", () => { if (document.hidden) hidePasswords(); });
  document.addEventListener("submit", () => hidePasswords(), true);
  const dialog = byId("admin-dialog");
  const close = dialog.querySelector(".dialog-heading form");
  close.addEventListener("submit", event => {
    if (!confirmLeavingSettings(dialog)) event.preventDefault();
  });
  dialog.addEventListener("cancel", event => {
    if (!confirmLeavingSettings(dialog)) event.preventDefault();
  });
  const code = byId("mihoyo-code");
  const hint = byId("code-hint");
  const validate = () => {
    const invalid = code.value && !/^[0-9]{6}$/.test(code.value);
    hint.textContent = invalid ? "请输入完整的 6 位数字" : "";
    code.setAttribute("aria-invalid", String(Boolean(invalid)));
  };
  code.addEventListener("paste", event => {
    const value = event.clipboardData.getData("text").trim().replace(/[\s-]/g, "");
    if (/^[0-9]{6}$/.test(value)) {
      event.preventDefault();
      code.value = value;
      validate();
    } else if (value.length > 6 || /\D/.test(value)) {
      event.preventDefault();
      hint.textContent = "请只粘贴 6 位数字";
    }
  });
  code.addEventListener("input", () => {
    code.value = code.value.replace(/\D/g, "");
    hint.textContent = "";
    code.removeAttribute("aria-invalid");
  });
  code.addEventListener("blur", validate);
  code.addEventListener("invalid", () => { hint.textContent = "请输入完整的 6 位数字"; });
  byId("mihoyo-mobile").addEventListener("input", updateResend);
}

function updateResend() {
  const send = byId("send-mihoyo-code");
  clearTimeout(login?.smsTimer);
  if (!login || login.mode !== "sms") return;
  const same = login.sentTo === byId("mihoyo-mobile").value.trim().replace(/^\+86\s*/, "");
  const seconds = same ? Math.ceil((login.retryAt - Date.now()) / 1000) : 0;
  send.disabled = login.saving || seconds > 0;
  send.textContent = seconds > 0 ? seconds + " 秒后重发" : login.webSession ? "重新发送" : "发送验证码";
  if (seconds > 0) login.smsTimer = setTimeout(updateResend, 1000);
}

function watchChanges(form, changed, restore) {
  const submit = form.querySelector("button[type=submit]");
  const feedback = form.querySelector(".notice");
  const actions = node("div", "", "save-row");
  const undo = button("撤销修改", () => form.restore());
  submit.before(actions);
  actions.append(submit, undo);
  form.check = () => {
    const dirty = changed();
    if (dirty) form.dataset.dirty = "true";
    else delete form.dataset.dirty;
    submit.disabled = undo.disabled = !dirty || Boolean(form.saving);
  };
  form.restore = () => {
    restore();
    notice(feedback, "");
    form.check();
  };
  form.addEventListener("input", () => { notice(feedback, ""); form.check(); });
  form.check();
}

function clockSelect(max, label, unit) {
  const control = node("select");
  control.setAttribute("aria-label", label);
  for (let n = 0; n < max; n++) {
    const part = String(n).padStart(2, "0");
    control.add(new Option(part + " " + unit, part));
  }
  return control;
}

function scheduleEditor(module, task) {
  const hours = clockSelect(24, "小时", "时");
  const minutes = clockSelect(60, "分钟", "分");
  const selectors = node("div", "", "time-select");
  selectors.append(hours, node("span", "∶"), minutes);
  const field = node("fieldset", "", "daily-clock");
  const caption = node("legend", "每日时间");
  caption.append(node("span", "北京时间 · 24 小时制", "muted"));
  field.append(caption, selectors);
  const enabled = Object.assign(node("input"), {type:"checkbox"});
  const read = () => hours.value + ":" + minutes.value;
  const preview = node("div", "", "plan-preview");
  preview.setAttribute("aria-live", "polite");
  function describe() {
    const time = read();
    const from = task.scheduled ? task.time : task.time + " 暂停";
    const to = enabled.checked ? time : time + " 暂停";
    const change = from === to ? "当前 " + from : from + " → " + to;
    const later = time > beijingClock.format(new Date());
    const message = !enabled.checked ? "定时已关闭，保留所选时间。"
      : module.audience === "paused" ? "模块已暂停，恢复开放后才会执行。"
      : !schedulerEnabled ? schedulerText()+"，请核对运行状态。"
      : later ? "预计今天 " + time + " 执行。已有今日定时记录的用户，明天执行。"
      : "预计明天 " + time + " 执行。";
    if (preview.textContent !== change + message) preview.replaceChildren(node("strong", change), node("p", message));
  }
  function reset() {
    [hours.value, minutes.value] = task.time.split(":");
    enabled.checked = task.scheduled;
    describe();
  }
  reset();
  const form = settingForm([
    node("p", "适用于所有启用此任务的用户。", "muted"), field,
    settingField("启用定时执行", enabled), preview
  ], "保存时间", async feedback => {
    const time = read();
    const scheduled = enabled.checked;
    const previous = {time:task.time,enabled:task.scheduled};
    const write = (next,expected)=>api("/api/admin/schedules/"+encodeURIComponent(task.task_id),"PUT",{
      ...next,expected_time:expected.time,expected_enabled:expected.enabled
    });
    const next = {time,enabled:scheduled};
    await write(next,previous);
    task.time = time;
    task.scheduled = scheduled;
    form.restore();
    if (form.closest("dialog")) byId("admin-dialog").close();
    renderSchedules();
    renderOverview(protection);
    feedbackToast(scheduled?"已保存 · 每天 "+time:"定时已暂停",async()=>{
      await write(previous,next);
      await refreshAdmin();
    });
  });
  form.classList.add("schedule-editor");
  form.addEventListener("input", describe);
  form.refreshPreview = describe;
  watchChanges(form, () => read() !== task.time || enabled.checked !== task.scheduled, reset);
  return form;
}

function numberFields(entries, values, usage = {}) {
  const group = node("div", "", "policy-grid");
  const controls = {};
  for (const [key,[title, min, max]] of Object.entries(entries)) {
    const field = node("div", "", "quantity");
    const label = node("label", title);
    const input = Object.assign(node("input"), {
      type:"number", inputMode:"numeric", min, max, required:true, value:values[key]
    });
    controls[key] = input;
    const step = node("div", "", "stepper");
    const hint = node("p", "", "field-hint");
    hint.setAttribute("aria-live", "polite");
    input.id = "setting-" + key;
    label.htmlFor = input.id;
    input.setAttribute("aria-label", title);
    function adjust(amount) {
      const n = input.valueAsNumber;
      input.value = Math.min(max, Math.max(min, Number.isInteger(n) ? n + amount : values[key]));
      input.dispatchEvent(new Event("input", {bubbles:true}));
    }
    const minus = button("−", () => adjust(-1));
    const plus = button("+", () => adjust(1));
    minus.setAttribute("aria-label", "减少" + title);
    plus.setAttribute("aria-label", "增加" + title);
    const update = () => {
      const n = input.valueAsNumber;
      const used = usage[key];
      const invalid = !input.validity.valid;
      minus.disabled = n <= min;
      plus.disabled = n >= max;
      hint.classList.toggle("error", invalid || used > n);
      hint.textContent = invalid ? "请填写 " + min + "～" + max + " 的整数" : used === undefined ? ""
        : used > n ? "已用 " + used + "，停止新增，已有名额保留"
        : "已用 " + used + " · 剩余 " + (n-used);
    };
    input.addEventListener("input",update);
    input.refresh = update;
    update();
    step.append(minus, input, plus);
    label.append(node("span", min + "～" + max, "muted"));
    field.append(label, step, hint);
    group.append(field);
  }
  return {
    group,
    read: () => Object.fromEntries(Object.entries(controls).map(([key,input]) => [key,input.valueAsNumber])),
    reset: () => {
      for (const [key, input] of Object.entries(controls)) {
        input.value = values[key];
        input.refresh();
      }
    }
  };
}

function showProfile(mode = "password") {
  if (!platformUser) return;
  const rename = mode === "name";
  const tabs = node("div", "", "view-switch");
  for (const [key, title] of [["password","修改密码"],["name","修改用户名"]]) {
    const tab = button(title, () => {
      if (mode === key || !confirmLeavingSettings(byId("admin-dialog"))) return;
      showProfile(key);
    });
    tab.setAttribute("aria-pressed", String(mode === key));
    tabs.append(tab);
  }
  function field(label, key, complete) {
    const box = node("div", "", "profile-field");
    const input = Object.assign(node("input"), { id:"profile-" + key, required:true, autocomplete:complete });
    const caption = node("label",label);
    caption.htmlFor = input.id;
    const hint = node("p", "", "field-hint");
    hint.id = input.id + "-hint";
    hint.setAttribute("aria-live", "polite");
    input.setAttribute("aria-describedby", hint.id);
    box.append(caption, input, hint);
    if (complete === "username") {
      input.placeholder = nameExample;
      input.autocapitalize = "off";
      input.spellcheck = false;
      // 当前用户名已显示在上方，旧账号改名时也从空的“新用户名”开始。
    } else {
      input.placeholder = key==="current" ? "输入当前签到台密码" : key==="repeat" ? "再次输入新密码" : passwordExample;
      passwordControl(input, label);
    }
    return { box, input, hint };
  }
  const current = field("当前密码", "current", "current-password");
  const next = rename ? field("新用户名", "name", "username") : field("新密码", "next", "new-password");
  const repeat = rename ? null : field("确认新密码", "repeat", "new-password");
  const entries = rename ? [next,current] : [current,next,repeat];
  const help = rename ? newNameHint : newPasswordHint;
  const read = f => f.input.value;
  function check(f, show) {
    const value = read(f);
    let message = "";
    if (show) {
      if (!value) message = "请填写" + f.box.querySelector("label").textContent;
      else if (f === next && rename) {
        if (value.trim() === platformUser.username) message = "请填写不同的用户名";
        else message = nameProblem(value,true);
      } else if (f === current) message = passwordProblem(value,false);
      else if (f === next) message = value===read(current) ? "新密码不能与当前密码相同"
        : passwordProblem(value,true,platformUser.username);
      else if (f === repeat && value !== read(next)) message = "两次输入的新密码不一致";
    }
    f.hint.textContent = message || (f === next ? help : "");
    f.hint.classList.toggle("error", Boolean(message));
    f.input.setAttribute("aria-invalid", String(Boolean(message)));
    return !message;
  }
  const form = settingForm([
    node("p", "保存后所有设备需重新登录，已绑定的账号与任务不变。", "muted"),
    ...entries.map(f => f.box)
  ], "保存并重新登录", async () => {
    const invalid = entries.filter(f => !check(f,true));
    if (invalid.length) { invalid[0].input.focus(); return; }
    const changes = rename ? {username:read(next).trim()} : {new_password:read(next)};
    await api("/api/auth/profile", "PUT", {current_password:read(current), ...changes});
    delete form.dataset.dirty;
    sessionChannel?.postMessage("changed");
    expireSession("updated");
  });
  form.noValidate = true;
  form.classList.add("profile-form");
  for (const f of entries) {
    check(f,false);
    f.input.addEventListener("blur", () => check(f,true));
    f.input.addEventListener("input", () => {
      check(f,f.input.getAttribute("aria-invalid")==="true");
      if (f===current && !rename && read(next)) check(next,true);
      if (f === next && repeat && read(repeat)) check(repeat,true);
    });
  }
  watchChanges(form, () => entries.some(f => read(f) !== ""), () => {
    hidePasswords(form);
    for (const f of entries) {
      f.input.value = "";
      check(f,false);
    }
  });
  const extra = platformUser.role==="user" ? [actionButton("注销签到台账号",startClosure,"close-account")] : [];
  adminDialog("账号与安全", node("p","当前用户 · " + platformUser.username,"muted"), tabs, form,...extra);
}

async function showNotificationSettings() {
  try {
    const config = await api("/api/personal/notification");
    if (!platformUser || privateView) return;
    updateNotification(config);
    notificationForm(config);
  } catch (error) { notice(byId("platform-status"), error.message, true); }
}

function notificationForm(config, message = "") {
  const status = node("p", config.configured ? "PushPlus · 已绑定" : "PushPlus · 未绑定", "muted");
  const token = Object.assign(node("input"), {type:"password", maxLength:256, autocomplete:"off",
    id:"push-token", placeholder:"粘贴个人推送码", spellcheck:false});
  const help = node("a","打开 PushPlus 个人中心");
  help.href = "https://www.pushplus.plus/uc-account.html";
  help.target = "_blank";
  help.rel = "noopener noreferrer";
  const credentialsBox = node("div", "", "token-entry");
  const label = node("label", "PushPlus 推送码");
  label.htmlFor = token.id;
  credentialsBox.append(label,token,help);
  credentialsBox.hidden = config.configured;
  const change = button("更换推送码", () => {
    credentialsBox.hidden = !credentialsBox.hidden;
    change.textContent = credentialsBox.hidden ? "更换推送码" : "取消更换";
    token.value = "";
    form.check();
    if (!credentialsBox.hidden) token.focus();
  });
  change.hidden = !config.configured;
  const heading = node("div", "", "token-heading");
  heading.append(status, change);
  const choices = node("fieldset", "", "notification-options");
  choices.append(node("legend", "定时任务通知"));
  for (const [value, title] of [["failure","仅失败时"],["always","每次执行后"],["off","关闭通知"]]) {
    const radio = Object.assign(node("input"), { type:"radio", value, name:"mode", checked:config.mode === value });
    const item = node("label");
    item.append(radio,node("span",title));
    choices.append(item);
  }
  const mode = () => choices.querySelector(":checked").value;
  const newToken = () => credentialsBox.hidden ? "" : token.value.trim();
  const form = settingForm([heading, credentialsBox, choices], "保存设置", async () => {
    const next = newToken();
    if (!next && !credentialsBox.hidden && (config.configured || mode() !== "off")) {
      token.focus();
      throw new Error(config.configured ? "请填写新推送码或取消更换" : "请先填写推送码");
    }
    const saved = await api("/api/personal/notification","PUT",{mode:mode(),token:next || null});
    token.value = "";
    delete form.dataset.dirty;
    welcomeInfo = undefined;
    updateNotification(saved);
    notificationForm(saved, "已保存");
    void showWelcome();
  });
  const feedback = form.querySelector(".notice");
  notice(feedback,message);
  const test = button("发送测试", async () => {
    test.disabled = true;
    try {
      const result = await api("/api/personal/notification/test", "POST");
      notice(feedback,result.message);
      if (form.isConnected) { receipt.hidden=false; receipt.disabled=false; }
    } catch (error) { notice(feedback,error.message,true); }
    finally { test.disabled = false; }
  });
  const remove = button("解除绑定", async () => {
    if (!window.confirm("解除后将删除推送码，停止微信通知。确认解除？")) return;
    remove.disabled = true;
    try {
      const saved = await api("/api/personal/notification", "DELETE");
      token.value = "";
      welcomeInfo = undefined;
      updateNotification(saved);
      if (form.isConnected) notificationForm(saved,"已解除绑定");
    } catch (error) { notice(feedback,error.message,true); }
    finally { remove.disabled = false; }
  });
  watchChanges(form, () => {
    const dirty = mode() !== config.mode || Boolean(newToken());
    test.disabled = remove.disabled = dirty;
    return dirty;
  }, () => {
    token.value = "";
    credentialsBox.hidden = config.configured;
    change.textContent = "更换推送码";
    for (const radio of choices.querySelectorAll("input")) radio.checked = radio.value === config.mode;
  });
  const receipt = button("我已收到",()=>{
    receipt.hidden=true;
    notice(feedback,"你已确认收到微信测试通知。");
  });
  receipt.hidden=true;
  form.addEventListener("input",()=>{ receipt.hidden=true; });
  const actions = node("div","","actions");
  if (config.configured) actions.append(test,receipt,remove);
  adminDialog("微信通知", form, actions);
}
