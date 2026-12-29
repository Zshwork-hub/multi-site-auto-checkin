"use strict";

// 在首屏样式加载前应用设备偏好。只记录固定选项，不存账号标识、搜索词或凭据。
function devicePreference(key, choices) {
  try {
    const value = localStorage.getItem("desk." + key);
    if (choices.includes(value)) return value;
  } catch { /* 禁用本地存储时使用默认选项 */ }
  return choices[0];
}
function rememberPreference(key, value) {
  try { localStorage.setItem("desk." + key, value); } catch { /* 当前页面仍可使用 */ }
}
const systemDark = matchMedia("(prefers-color-scheme: dark)");
let themeChoice = devicePreference("theme", ["auto","light","dark"]);
let privateView = devicePreference("privacy", ["off","on"]) === "on";
let todayView = devicePreference("view", ["week","account","timeline"]);
function applyTheme() {
  const dark = themeChoice === "auto" ? systemDark.matches : themeChoice === "dark";
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", dark ? "#182521" : "#10644f");
}
applyTheme();
systemDark.addEventListener("change", applyTheme);
