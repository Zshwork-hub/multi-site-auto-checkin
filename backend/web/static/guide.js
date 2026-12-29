"use strict";

// 不依赖登录状态。停用脚本时仍可按锚点浏览全文及原图。
const links = [...document.querySelectorAll("#chapters a")];
const chapters = links.map(link => document.getElementById(link.hash.slice(1)));
const picker = document.getElementById("chapter-select");
const previous = document.getElementById("previous-chapter");
const next = document.getElementById("next-chapter");
const zoom = document.getElementById("zoom");
const tour = document.getElementById("walkthrough");
for (const [i,link] of links.entries()) picker.add(new Option((i+1)+" · "+link.textContent,link.hash));

function showChapter(focus) {
  const current = Math.max(0,links.findIndex(link => link.hash === location.hash));
  for (const [i,link] of links.entries()) {
    chapters[i].hidden = i !== current;
    if (i === current) link.setAttribute("aria-current","page");
    else link.removeAttribute("aria-current");
  }
  picker.value = links[current].hash;
  document.title = links[current].textContent + " · 使用手册 · 个人签到台";
  previous.hidden = !current;
  if (current) {
    previous.href = links[current-1].hash;
    previous.textContent = "← " + links[current-1].textContent;
  }
  next.href = links[current+1]?.hash || "/";
  next.textContent = (links[current+1]?.textContent || "返回签到台") + " →";
  if (tour.open) tour.close();
  if (zoom.open) zoom.close();
  if (focus) chapters[current].querySelector("h2").focus({preventScroll:true});
  window.scrollTo(0,0);
}
picker.hidden = false;
picker.onchange = () => { location.hash = picker.value; };
document.querySelector(".reading-nav").hidden = false;
document.body.classList.add("guide-ready");
window.addEventListener("hashchange",()=>showChapter(true));
showChapter(false);
window.addEventListener("load",()=>window.scrollTo(0,0),{once:true});


const zoomToggle = document.getElementById("zoom-toggle");
function showOriginal(original) {
  zoom.classList.toggle("original", original);
  zoomToggle.textContent = original ? "适应宽度" : "原图";
  zoomToggle.setAttribute("aria-pressed",String(original));
  zoom.querySelector(".dialog-body").scrollTo(0,0);
}
zoomToggle.onclick = () => showOriginal(!zoom.classList.contains("original"));
const preview = document.getElementById("zoom-image");
function resizePreview() {
  if (!zoom.open) return;
  const fits = preview.naturalWidth <= zoom.querySelector(".dialog-body").clientWidth;
  if (fits && zoom.classList.contains("original")) showOriginal(false);
  zoomToggle.hidden = fits;
}
preview.addEventListener("load",resizePreview);
new ResizeObserver(resizePreview).observe(zoom);
for (const link of document.querySelectorAll("figure a")) {
  link.addEventListener("click",event=>{
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    preview.src = link.querySelector("img").currentSrc || link.href;
    preview.alt = link.querySelector("img").alt;
    document.getElementById("image-title").textContent = preview.alt.split(" · ")[0]+"示例图";
    showOriginal(false);
    zoom.showModal();
    resizePreview();
  });
}
const frames = [...document.querySelectorAll(".demo-screen")];
const tips = [
  ["找到未完成的角色","在「今日」核对出错的游戏和区服，点「补签 1 个角色」。"],
  ["核对清单再确认","确认是晴川的原神世界树角色。清单正确时点「确认补签」，有误可以取消。"],
  ["查看最新进度","当前任务已完成。周历汇总所有任务，其他任务未完成时仍会显示感叹号。"]
];

const play = document.getElementById("play");
const back = document.getElementById("prev-step");
const forward = document.getElementById("next-step");
const launch = document.getElementById("show-demo");
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
let step = 0;
let timer = null;

function showStep(index, playing=false) {
  clearTimeout(timer);
  timer = null;
  step = index;
  frames.forEach((el,i)=>{ el.hidden = i !== index; });
  document.getElementById("demo-step").textContent = (index+1)+"/"+frames.length+" · "+tips[index][0];
  document.getElementById("demo-tip").textContent = tips[index][1];
  const last = index === frames.length-1;
  back.disabled = index === 0;
  forward.disabled = last;
  tour.classList.toggle("playing",playing && !last);
  play.textContent = last ? "重播" : playing ? "暂停" : "播放";
  if (playing && !last) timer = setTimeout(()=>showStep(index+1,true),5500);
}
launch.hidden = false;
launch.onclick = () => {
  tour.showModal();
  showStep(0,!reduced.matches);
};
play.onclick = () => showStep(step === frames.length-1 ? 0 : step, timer === null);
back.onclick = () => showStep(step-1);
forward.onclick = () => showStep(step+1);
tour.addEventListener("close",()=>showStep(0));
document.addEventListener("visibilitychange",()=>{
  if (document.hidden && timer !== null) showStep(step);
});
