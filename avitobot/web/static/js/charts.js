import { h, add } from "./dom.js";
import { ads, count, isoDay, day, money, num, short } from "./fmt.js";

const NS = "http://www.w3.org/2000/svg";
function s(tag, attrs, ...kids) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined) el.setAttribute(k, v);
  add(el, kids);
  return el;
}
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));

/** График, который рисуется под настоящую ширину экрана и перерисовывается вместе с ней. */
function chart(height, label, draw) {
  const box = h("div", { class: "chart" });
  let last = 0;
  new ResizeObserver(() => {
    const w = Math.round(box.clientWidth);
    if (!w || w === last) return;
    last = w;
    const svg = s("svg", { viewBox: `0 0 ${w} ${height}`, height, role: "img", "aria-label": label });
    box.replaceChildren(svg);
    draw(svg, w, box);
  }).observe(box);
  return box;
}
function tipAt(box, tip, x, lines) {
  tip.replaceChildren(...lines.map((t) => h("div", null, t)));
  tip.hidden = false;
  tip.style.transform = `translate(${clamp(x - tip.offsetWidth / 2, 0, box.clientWidth - tip.offsetWidth)}px, -4px)`;
}
/** Палец или мышь над графиком: ближайшая точка. */
function track(svg, xs, show, hide) {
  const move = (e) => {
    const x = e.clientX - svg.getBoundingClientRect().left;
    show(xs.reduce((best, v, i) => (Math.abs(v - x) < Math.abs(xs[best] - x) ? i : best), 0));
  };
  svg.addEventListener("pointerdown", move);
  svg.addEventListener("pointermove", move);
  svg.addEventListener("pointerleave", hide);
}
function niceStep(raw) {
  const p = 10 ** Math.floor(Math.log10(raw)), m = raw / p;
  return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p;
}

/** Шкала «красная цена»: где эта цена среди похожих. */
export function gauge(m, price) {
  const lo = Math.min(m.low * 0.85, price ? price * 0.95 : Infinity), hi = Math.max(m.high * 1.15, price ? price * 1.05 : 0);
  return chart(74, `Красная цена ${money(m.median)}, обычно от ${money(m.low)} до ${money(m.high)}${price ? `, здесь ${money(price)}` : ""}`, (svg, w) => {
    const x = (v) => 6 + ((v - lo) / (hi - lo)) * (w - 12);
    add(svg, [
      s("rect", { x: 0, y: 34, width: w, height: 8, rx: 4, fill: "var(--line)" }),
      s("rect", { x: x(m.low), y: 34, width: Math.max(4, x(m.high) - x(m.low)), height: 8, class: "fill", opacity: 0.45 }),
      s("line", { x1: x(m.median), x2: x(m.median), y1: 22, y2: 48, class: "red" }),
      price && s("circle", { cx: x(price), cy: 38, r: 8, class: "me" }),
    ]);
    const red = s("text", { y: 14, class: "strong" }, `Красная цена ${money(m.median)}`);
    const low = s("text", { y: 66, x: x(m.low) }, short(m.low, m.high)), high = s("text", { y: 66, x: x(m.high) }, short(m.high));
    add(svg, [red, low, high]);
    const place = (t, at, a = "middle") => {
      const half = t.getComputedTextLength() / 2;
      t.setAttribute("x", clamp(at, half, w - half)); t.setAttribute("text-anchor", a);
      return half;
    };
    place(red, x(m.median));
    const a = place(low, x(m.low)), b = place(high, x(m.high));
    if (x(m.high) - x(m.low) < a + b + 8) { low.textContent = `${short(m.low, m.high)} – ${short(m.high)}`; high.remove(); place(low, (x(m.low) + x(m.high)) / 2); }
  });
}

/** Сколько объявлений в каждой ценовой ступеньке. */
export function histogram(prices, stats) {
  const cut = stats ? prices.filter((p) => p >= stats.low * 0.4 && p <= stats.high * 2.2) : prices;
  const list = cut.length ? cut : prices, min = list[0], max = list[list.length - 1];
  const step = niceStep(Math.max(1, (max - min) / 9)), from = Math.floor(min / step) * step, n = Math.max(1, Math.floor((max - from) / step) + 1);
  const bins = Array.from({ length: n }, (_, i) => ({ a: from + i * step, b: from + (i + 1) * step, n: 0 }));
  for (const p of list) bins[Math.min(n - 1, Math.floor((p - from) / step))].n++;
  const top = Math.max(...bins.map((b) => b.n)), H = 150, base = 122;
  return chart(H, `Цены: больше всего объявлений от ${money(bins.find((b) => b.n === top).a)}`, (svg, w, box) => {
    const slot = w / n, bw = Math.min(24, slot - 2), y = (v) => base - (v / top) * 92, mid = (i) => slot * (i + 0.5);
    add(svg, s("line", { x1: 0, x2: w, y1: base, y2: base, class: "grid" }));
    const bars = bins.map((b, i) => {
      if (!b.n) return null;
      const x0 = mid(i) - bw / 2, t = y(b.n), r = Math.min(4, base - t);
      return s("path", { class: "fill", d: `M${x0} ${base}V${t + r}q0 ${-r} ${r} ${-r}h${bw - 2 * r}q${r} 0 ${r} ${r}V${base}z` });
    });
    add(svg, bars);
    const every = Math.ceil((n * 76) / w);
    bins.forEach((b, i) => { if (i % every === 0) add(svg, s("text", { x: clamp(slot * i, 0, w), y: base + 17, "text-anchor": i ? "middle" : "start" }, short(b.a, bins.at(-1).b))); });
    if (stats) {
      const x = clamp(((stats.median - from) / (n * step)) * w, 1, w - 1), t = s("text", { y: 12, class: "strong" }, `Красная цена ${short(stats.median)}\u00a0₽`);
      add(svg, [s("line", { x1: x, x2: x, y1: 18, y2: base, class: "red" }), t]);
      const half = t.getComputedTextLength() / 2;
      t.setAttribute("x", clamp(x, half, w - half)); t.setAttribute("text-anchor", "middle");
    }
    const tip = h("div", { class: "tip", hidden: true });
    box.append(tip);
    track(svg, bins.map((_, i) => mid(i)), (i) => {
      bars.forEach((b, j) => b && b.setAttribute("opacity", j === i ? 1 : 0.45));
      tipAt(box, tip, mid(i), [`${short(bins[i].a, bins[i].b)} – ${short(bins[i].b)}\u00a0₽`, ads(bins[i].n)]);
    }, () => { bars.forEach((b) => b && b.removeAttribute("opacity")); tip.hidden = true; });
  });
}

function yAxis(svg, w, lo, hi, top, bottom) {
  const step = niceStep((hi - lo) / 3 || Math.max(1, hi / 4)), a = Math.floor(lo / step) * step, b = Math.max(a + step, Math.ceil(hi / step) * step);
  const y = (v) => bottom - ((v - a) / (b - a)) * (bottom - top);
  for (let v = a; v <= b + step / 2; v += step) add(svg, [s("line", { x1: 0, x2: w, y1: y(v), y2: y(v), class: "grid" }), s("text", { x: 0, y: y(v) - 4 }, short(v, b))]);
  return y;
}

/** Куда идёт рынок: медиана по дням и полоса, в которой лежит половина объявлений. */
export function trend(days) {
  return chart(178, `Красная цена по дням: было ${money(days[0][1])}, сейчас ${money(days[days.length - 1][1])}`, (svg, w, box) => {
    const y = yAxis(svg, w, Math.min(...days.map((d) => d[2])), Math.max(...days.map((d) => d[3])), 16, 150);
    const t0 = Date.parse(days[0][0]), span = Date.parse(days[days.length - 1][0]) - t0 || 1, L = 46, R = w - 8;
    const xs = days.map((d) => L + ((Date.parse(d[0]) - t0) / span) * (R - L));
    const pts = (k) => days.map((d, i) => `${xs[i].toFixed(1)} ${y(d[k]).toFixed(1)}`);
    add(svg, [
      s("path", { class: "band", d: `M${pts(3).join("L")}L${pts(2).reverse().join("L")}z` }),
      s("path", { class: "stroke", d: `M${pts(1).join("L")}` }),
      s("text", { x: L, y: 171 }, isoDay(days[0][0])), s("text", { x: R, y: 171, "text-anchor": "end" }, isoDay(days[days.length - 1][0])),
    ]);
    const cross = s("line", { y1: 12, y2: 150, class: "cross", visibility: "hidden" }), dot = s("circle", { r: 5, class: "dot", cx: xs[xs.length - 1], cy: y(days[days.length - 1][1]) });
    const tip = h("div", { class: "tip", hidden: true });
    add(svg, [cross, dot]); box.append(tip);
    const at = (i) => { dot.setAttribute("cx", xs[i]); dot.setAttribute("cy", y(days[i][1])); };
    track(svg, xs, (i) => {
      at(i); cross.setAttribute("x1", xs[i]); cross.setAttribute("x2", xs[i]); cross.setAttribute("visibility", "visible");
      tipAt(box, tip, xs[i], [isoDay(days[i][0]), `${money(days[i][1])}`, `обычно ${short(days[i][2], days[i][3])} – ${short(days[i][3])}`]);
    }, () => { at(days.length - 1); cross.setAttribute("visibility", "hidden"); tip.hidden = true; });
  });
}

/** Как продавец менял цену: ступеньки. */
export function priceSteps(points) {
  const now = Date.now() / 1000, list = [...points, [Math.max(now, points[points.length - 1][0] + 3600), points[points.length - 1][1]]];
  return chart(140, `Цена менялась: ${points.map((p) => money(p[1])).join(", ")}`, (svg, w, box) => {
    const prices = points.map((p) => p[1]), y = yAxis(svg, w, Math.min(...prices), Math.max(...prices), 18, 112);
    const L = 46, R = w - 8, x = (t) => L + ((t - list[0][0]) / (list[list.length - 1][0] - list[0][0])) * (R - L);
    let d = `M${x(list[0][0])} ${y(list[0][1])}`;
    for (const [t, p] of list.slice(1)) d += `H${x(t)}V${y(p)}`;
    add(svg, [s("path", { class: "stroke", d }), points.map((p) => s("circle", { cx: x(p[0]), cy: y(p[1]), r: 5, class: "dot" })),
      s("text", { x: L, y: 133 }, day(points[0][0])), s("text", { x: R, y: 133, "text-anchor": "end" }, "сейчас")]);
    const tip = h("div", { class: "tip", hidden: true });
    box.append(tip);
    track(svg, points.map((p) => x(p[0])), (i) => tipAt(box, tip, x(points[i][0]), [day(points[i][0]), money(points[i][1])]), () => { tip.hidden = true; });
  });
}

/** Сколько нового по дням. */
export function perDay(values) {
  const top = Math.max(1, ...values), n = values.length;
  const label = (i) => (i === n - 1 ? "сегодня" : i === n - 2 ? "вчера" : day(Date.now() / 1000 - (n - 1 - i) * 86400));
  return chart(96, `Новых за ${n} дней: ${values.reduce((a, b) => a + b, 0)}`, (svg, w, box) => {
    const slot = w / n, bw = Math.min(24, slot - 2), base = 72;
    add(svg, s("line", { x1: 0, x2: w, y1: base, y2: base, class: "grid" }));
    values.forEach((v, i) => {
      if (!v) return;
      const x0 = slot * (i + 0.5) - bw / 2, t = base - (v / top) * 52, r = Math.min(4, base - t);
      add(svg, s("path", { class: "fill", d: `M${x0} ${base}V${t + r}q0 ${-r} ${r} ${-r}h${bw - 2 * r}q${r} 0 ${r} ${r}V${base}z` }));
    });
    const best = values.indexOf(top);
    if (values[best]) add(svg, s("text", { x: slot * (best + 0.5), y: 14, "text-anchor": "middle", class: "strong" }, num(top)));
    add(svg, [s("text", { x: 0, y: 90 }, label(0)), s("text", { x: w, y: 90, "text-anchor": "end" }, "сегодня")]);
    const tip = h("div", { class: "tip", hidden: true });
    box.append(tip);
    track(svg, values.map((_, i) => slot * (i + 0.5)), (i) => tipAt(box, tip, slot * (i + 0.5), [label(i), count(values[i], "новое", "новых", "новых")]), () => { tip.hidden = true; });
  });
}

/** Почему не прошли: полоски с числом. */
export function reasons(list, total) {
  return h("div", { class: "why" }, list.slice(0, 8).map(([text, n]) => [h("span", null, text), h("span", null, num(n)),
    h("div", { class: "track" }, h("i", { vars: { "--w": (n / total) * 100 } }))]));
}
export const marketLegend = () => h("div", { class: "legend" }, h("span", null, "красная цена"), h("span", { class: "l-band" }, "половина объявлений"));
