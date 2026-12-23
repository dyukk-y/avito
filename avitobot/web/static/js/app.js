// Общее состояние и переходы между экранами. Экран — функция (параметры) → элемент; прежний экран хранится целиком,
// поэтому «назад» возвращает ровно туда, где человек был.
import { h, fill, icon, toast } from "./dom.js";
import { backButton, tick } from "./tg.js";

export const store = { user: {}, settings: {}, searches: [], dict: {}, limits: {}, deals: 0 };
export const views = {};
const TABS = [["feed", "feed", "Лента"], ["searches", "watch", "Слежу"], ["create", "plus", ""], ["deals", "star", "Сделки"], ["settings", "tune", "Настройки"]];
const root = () => document.getElementById("view");
let stack = [];

function show(entry, restore) {
  fill(root(), entry.node);
  const deep = stack.length > 1, nav = document.getElementById("nav");
  backButton(deep);
  nav.hidden = !!entry.node.querySelector(".dock");
  drawNav(stack[0].name);
  window.scrollTo(0, restore ? entry.y : 0);
  if (restore) entry.node.dispatchEvent(new Event("back"));
}
export function go(name, params = {}) {
  if (stack.length) stack[stack.length - 1].y = window.scrollY;
  const entry = { name, params, y: 0 };
  stack.push(entry);
  entry.node = views[name](params);
  show(entry);
}
export function back() {
  const top = [...document.querySelectorAll("dialog[open]")].pop();      // сначала закрываем то, что поверх экрана
  if (top) { top.close(); return; }
  if (stack.length < 2) return;
  stack.pop();
  show(stack[stack.length - 1], true);
}
export function tab(name, params) { stack = []; go(name, params); }
/** Перерисовать нынешний экран на том же месте. */
export function redraw() {
  const e = stack[stack.length - 1];
  e.node = views[e.name](e.params);
  show(e);
}
/** Изменилась нижняя панель экрана — меню внизу надо спрятать или вернуть. */
export const syncNav = () => { document.getElementById("nav").hidden = !!root().querySelector(".dock"); };
export const isRoot = () => stack.length < 2;

function drawNav(active) {
  fill(document.getElementById("nav"), h("div", null, TABS.map(([name, pic, label]) => h("button", {
    class: name === "create" ? "plus" : "", "aria-label": name === "create" ? "Новое отслеживание" : null,
    "aria-current": active === name ? "page" : null, onclick: () => { tick(); tab(name); },
  }, name === "create" ? h("span", null, icon(pic)) : [icon(pic), label]))));
}

/** Показывает ошибку и возвращает false — для кнопок: if (!(await attempt(...))) return; */
export async function attempt(work) {
  try { return (await work()) ?? true; } catch (e) { toast(e.message); return false; }
}
export const backBtn = () => (isRoot() ? null : h("button", { class: "icon", "aria-label": "Назад", onclick: back }, icon("back")));
export function failed(e, retry) {
  return h("div", { class: "sheet empty" }, h("h2", null, "Не получилось"), h("p", { class: "note" }, e.message), h("button", { class: "btn main", onclick: retry }, "Попробовать ещё раз"));
}
