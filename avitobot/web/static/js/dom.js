import { tick } from "./tg.js";

// Все данные объявлений попадают на страницу только текстом, разметкой — никогда
export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "vars") for (const [n, x] of Object.entries(v)) el.style.setProperty(n, x);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  add(el, kids);
  if (tag === "button" && !props?.type) el.type = "button";
  return el;
}
export function add(el, ...kids) {
  for (const k of kids.flat(9)) if (k !== null && k !== undefined && k !== false && k !== "") el.append(k);
  return el;
}
export const fill = (el, ...kids) => { el.replaceChildren(); return add(el, kids); };

const P = {
  feed: "M4 5.5h7.2l8.3 8.3-6 6L5 11.5V5.5zM8.2 9.2h.01", watch: "M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13zM15.3 15.3 20.5 20.5",
  plus: "M12 5v14M5 12h14", star: "m12 3.8 2.5 5.2 5.7.8-4.1 4 1 5.7-5.1-2.7-5.1 2.7 1-5.7-4.1-4 5.7-.8z",
  tune: "M4 7h9M17 7h3M4 17h3M11 17h9M15 4.8v4.4M9 14.8v4.4", back: "M15 5l-7 7 7 7", dots: "M5.5 12h.01M12 12h.01M18.5 12h.01",
  check: "m5 12.5 4.5 4.5L19 7.5", minus: "M6 12h12", close: "M6 6l12 12M18 6 6 18", photo: "M4 6h16v12H4zM8.5 10h.01M4 16l5-4 4 3 3-2.5 4 3.5",
  search: "M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13zM15.3 15.3 20.5 20.5", hide: "M4 4l16 16M9.9 5.8A9 9 0 0 1 21 12a13 13 0 0 1-2.3 3M6.5 7.5A13 13 0 0 0 3 12a9.5 9.5 0 0 0 12.5 5.5M10 10.2a2.8 2.8 0 0 0 3.9 3.9",
  person: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM5 20c.8-3.5 3.5-5 7-5s6.2 1.5 7 5M4 4l16 16", down: "M12 5v13M6.5 12.5 12 18l5.5-5.5", word: "M5 6h14M12 6v12M4 20 20 4",
  open: "M9 5H5v14h14v-4M13 5h6v6M19 5l-9 9", copy: "M9 9h10v11H9zM5 15V4h10", bell: "M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15zM10 20.5h4",
  file: "M6 3.5h8l4 4v13H6zM9 12h6M9 16h6", trash: "M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13", refresh: "M19 12a7 7 0 1 1-2-5M19 4v4h-4", go: "M5 12h13M12 6l6 6-6 6", undo: "M8 5 4 9l4 4M4 9h10a5.5 5.5 0 0 1 0 11h-4",
};
export function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"), p = document.createElementNS(s.namespaceURI, "path");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("class", "i"); s.setAttribute("aria-hidden", "true");
  p.setAttribute("d", P[name]); s.append(p);
  return s;
}
export const iconBtn = (name, label, onclick, props) => h("button", { class: "icon", "aria-label": label, onclick, ...props }, icon(name));
export const btn = (text, onclick, kind = "", props) => h("button", { class: `btn ${kind}`, onclick, ...props }, text);

export function photo(src, label = "") {
  const box = h("div", { class: "photo" });
  if (!src || !/^(https:|data:image\/|\/)/.test(src)) return add(box, icon("photo"));
  const img = h("img", { src, alt: label, loading: "lazy", decoding: "async", referrerpolicy: "no-referrer" });
  img.addEventListener("error", () => fill(box, icon("photo")), { once: true });
  return add(box, img);
}

/** Ценник. Жёлтый — только если объявление правда дешевле похожих. */
export function tag(price, sale, size = "") {
  if (!price) return h("span", { class: "note" }, "Цена не указана");
  return h("span", { class: `tag ${size} ${sale ? "sale" : ""}` }, new Intl.NumberFormat("ru-RU").format(price), h("i", null, "₽"));
}
export const isSale = (c) => c.diff !== null && c.diff !== undefined && c.diff <= -10 && !c.risk;

export const wait = (text) => h("p", { class: "wait" }, h("span", { class: "spin" }), text);
export function busy(b, on) {
  b.disabled = on;
  if (on) { b.dataset.w = "1"; b.prepend(h("span", { class: "spin" })); } else if (b.dataset.w) { delete b.dataset.w; b.querySelector(".spin")?.remove(); }
}

let timer;
export function toast(text, action) {
  const box = document.getElementById("toast");
  fill(box, h("div", null, h("span", null, text), action && h("button", { onclick: () => { fill(box); action.run(); } }, action.text)));
  clearTimeout(timer);
  timer = setTimeout(() => fill(box), action ? 9000 : 3800);
}

/** Выбор одного из нескольких: вид «переключатель» или «чипы». */
function radios(cls, item, options, value, pick, label) {
  const box = h("div", { class: cls, role: "radiogroup", "aria-label": label });
  const draw = () => fill(box, options.map((o) => h("button", {
    class: item, role: "radio", "aria-checked": String(o.key === value), onclick: () => { if (o.key === value) return; value = o.key; tick(); draw(); pick(value); },
  }, o.label)));
  draw();
  box.set = (v) => { value = v; draw(); };
  return box;
}
export const seg = (options, value, pick, label) => radios("seg", "", options, value, pick, label);
/** Звук уведомлений: у всех, только у выгодных или без звука. */
export const sound = (o, change) => seg([{ key: "all", label: "У всех" }, { key: "good", label: "У выгодных" }, { key: "none", label: "Без звука" }],
  !o.silent ? "all" : o.loud_good ? "good" : "none", (v) => change({ silent: v !== "all", loud_good: v === "good" }), "Звук уведомлений");
export const oneOf = (options, value, pick, label) => radios("chips", "chip", options, value, pick, label);
export function manyOf(options, values, pick, label) {
  const set = new Set(values || []);
  return h("div", { class: "chips", role: "group", "aria-label": label }, options.map((o) => {
    const b = h("button", { class: "chip", "aria-pressed": String(set.has(o.key)), onclick: () => {
      set.has(o.key) ? set.delete(o.key) : set.add(o.key);
      b.setAttribute("aria-pressed", String(set.has(o.key))); tick(); pick([...set]);
    } }, o.label);
    return b;
  }));
}
export function toggle(title, hint, value, change) {
  const b = h("button", { class: "switch", role: "switch", "aria-checked": String(!!value), onclick: () => {
    const v = b.getAttribute("aria-checked") !== "true"; b.setAttribute("aria-checked", String(v)); tick(); change(v, b);
  } }, title && h("span", null, h("b", null, title), hint && h("small", null, hint)), h("span", { class: "knob" }));
  b.set = (v) => b.setAttribute("aria-checked", String(!!v));
  return b;
}
export function checkbox(text, value, change, hint) {
  const b = h("button", { class: "check", role: "checkbox", "aria-checked": String(!!value), onclick: () => {
    const v = b.getAttribute("aria-checked") !== "true"; b.setAttribute("aria-checked", String(v)); tick(); change(v);
  } }, h("span", { class: "box" }, icon("check")), h("span", null, text, hint && h("small", null, hint)));
  return b;
}
export const field = (label, input, hint) => h("label", { class: "field" }, h("span", null, label), input, hint && h("p", { class: "note small gap" }, hint));
export function select(options, value, change, label) {
  const s = h("select", { class: "input", "aria-label": label, onchange: () => change(options[s.selectedIndex].key) }, options.map((o) => h("option", null, o.label)));
  s.selectedIndex = Math.max(0, options.findIndex((o) => o.key === value));
  return s;
}
/** Поле для денег и километров: само расставляет пробелы, понимает «45к» и «1,5 млн». */
export function amount(value, change, placeholder, label) {
  const nf = new Intl.NumberFormat("ru-RU");
  const parse = (t) => {
    const m = t.toLowerCase().replace(/\s/g, "").match(/^(\d+(?:[.,]\d+)?)(к|k|т|тыс|м|млн|m)?/);
    if (!m) return null;
    const k = !m[2] ? 1 : /^(м|m)/.test(m[2]) ? 1e6 : 1e3;
    return Math.round(parseFloat(m[1].replace(",", ".")) * k) || null;
  };
  const el = h("input", { class: "input", inputmode: "text", autocomplete: "off", placeholder, "aria-label": label, value: value ? nf.format(value) : "" });
  el.addEventListener("input", () => {
    if (/^[\d\s]*$/.test(el.value)) { const d = el.value.replace(/\D/g, "").slice(0, 10); el.value = d ? nf.format(Number(d)) : ""; }
    change(parse(el.value));
  });
  el.addEventListener("blur", () => { const v = parse(el.value); el.value = v ? nf.format(v) : ""; });
  return el;
}

/** Окно снизу. build(close) возвращает содержимое. */
export function dialog(title, build) {
  const d = h("dialog", { "aria-label": title });
  const close = () => d.close();
  d.addEventListener("close", () => d.remove());
  d.addEventListener("click", (e) => { if (e.target === d) close(); });
  add(d, h("div", null, h("div", { class: "row" }, h("h2", { class: "grow" }, title), iconBtn("close", "Закрыть", close)), build(close)));
  document.body.append(d);
  d.showModal();
  return d;
}
export const menu = (title, items) => dialog(title, (close) => h("div", { class: "menu rows" }, items.filter(Boolean).map((x) =>
  h("button", { class: x.danger ? "bad" : "", onclick: () => { close(); x.run(); } }, icon(x.icon), x.text))));
export const confirm = (title, text, yes, run) => dialog(title, (close) => [h("p", { class: "note" }, text),
  h("div", { class: "row gap" }, btn("Отмена", close, "wide"), btn(yes, () => { close(); run(); }, "wide main"))]);

export async function copy(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* старый WebView — по-старому */ }
  const t = h("textarea", { value: text, readonly: true });
  document.body.append(t); t.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { /* не вышло */ }
  t.remove();
  return ok;
}
