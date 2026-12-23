import { h, fill, add, btn, busy, checkbox, copy, dialog, icon, iconBtn, isSale, menu, seg, tag, toast, wait } from "./dom.js";
import { ago, cap, count, money, num, siteName, versus, when } from "./fmt.js";
import { attempt, back, backBtn, failed, go, store, views } from "./app.js";
import * as api from "./api.js";
import { gauge, priceSteps } from "./charts.js";
import { star } from "./feed.js";
import { gallery } from "./gallery.js";
import { safety } from "./safety.js";
import { buzz, openLink } from "./tg.js";

const list = (items, pic, cls) => h("ul", { class: "pros" }, items.map((t) => h("li", null, (() => { const i = icon(pic); i.classList.add(cls); return i; })(), cap(t))));

views.item = ({ pk }) => {
  const node = h("div", { class: "docked" }, h("header", { class: "top" }, backBtn(), h("h1", null, "Объявление")), h("div", { class: "sheet" }, wait("Открываю…")));
  const load = async () => {
    let d;
    try { d = await api.get(`items/${pk}`); } catch (e) { fill(node, h("header", { class: "top" }, backBtn(), h("h1", null, "Объявление")), failed(e, load)); return; }
    draw(node, d);
    if ((!d.full || d.stale) && !d.gone) {          // полное описание подгружаем сами: вопросы и риски видны только в нём
      try {
        const full = await api.post(`items/${pk}/open`), line = node.querySelector(".loading");
        if (!node.isConnected) return;
        // читали давно, но ничего не поменялось — экран не перерисовываем: человек мог уже отметить вопросы
        if (d.stale && line && same(d, full)) {
          fill(line, h("p", { class: "note" }, full.warn ? `${full.warn}.` : "Проверил сейчас: ещё продаётся, цена та же."));
          node.querySelector(".about")?.replaceWith(about(full) || "");
        } else {
          draw(node, full, true);
          if (d.stale && d.price && full.price && full.price !== d.price) toast(`Цена изменилась, была ${money(d.price)}`);
        }
      } catch (e) {
        const w = node.querySelector(".loading"); if (w) fill(w, h("p", { class: "note" }, e.message));
      }
    }
  };
  load();
  return node;
};

const plain = (d) => JSON.stringify([d.price, d.gone, d.reason, d.text.replace(/\s+/g, " "), d.params]), same = (a, b) => plain(a) === plain(b);

function draw(node, d, loaded) {
  const y = window.scrollY, sale = isSale({ diff: d.market?.similar ? d.market.diff : null, risk: d.flags.length });
  const write = h("section", { class: "sheet", id: "write" });
  fill(node,
    h("header", { class: "top" }, backBtn(), h("span", { class: "grow note" }, d.search ? d.search.name : `${siteName[d.site]}, по ссылке`), iconBtn("dots", "Ещё", () => more(d))),
    h("section", { class: "shelf" }, gallery(d.photos, d.title), h("div", { class: "rail" }),
      h("div", { class: "hang" }, tag(d.price, sale, "big"), d.first > d.price && h("span", { class: "was" }, num(d.first))),
      h("div", { class: "body" }, h("h1", null, d.title),
        h("p", { class: "note" }, [d.specs, d.place, d.date || `увидел ${ago(d.seen)}`].filter(Boolean).join(", ")),
        d.gone && h("p", { class: "bad gap" }, "Снято с публикации"),
        d.reserved && h("p", { class: "note gap" }, "Забронировал другой покупатель. Бронь снимут — пришлю."),
        d.reason && !d.reserved && h("div", { class: "row wrap gap" }, h("span", { class: "bad" }, `Отсеяно: ${d.reason}`), !d.gone && btn("Вернуть", (e) => restore(node, d, e.currentTarget), "slim")))),
    d.market && h("section", { class: "sheet" }, h("h2", null, d.market.diff === null ? "Сколько просят" : cap(versus(d.market.diff).replace("похожих", d.market.similar ? "похожих" : "остальных"))), gauge(d.market, d.price),
      h("p", { class: "note small" }, d.market.similar ? `Сравнил с ${count(d.market.count, "похожим объявлением", "похожими объявлениями", "похожими объявлениями")}. Половина просит столько, сколько показано синим.`
        : `Точно таких же мало, поэтому сравнил со всей выдачей: ${d.market.count}.`)),
    d.flags.length > 0 && h("section", { class: "sheet" }, h("h2", null, "Осторожно"), h("ul", { class: "alert" }, d.flags.map((t) => h("li", null, t)))),
    (!d.full || d.stale) && !d.gone && !loaded && h("section", { class: "sheet loading" }, wait(d.full ? "Проверяю, не продано ли…" : "Читаю полное описание на сайте…")),
    d.warn && h("section", { class: "sheet note" }, `${d.warn}.`),
    d.score && h("section", { class: "sheet" }, h("h2", null, `Оценка ${d.score.value} из 100, ${d.score.label}`), list(d.score.plus, "check", "good"), list(d.score.minus, "minus", "bad"),
      d.missing.length > 0 && d.full && [h("h3", null, "Продавец не написал"), h("p", { class: "note" }, `${cap(d.missing.join(", "))}. Вопросы об этом уже отмечены ниже.`)]),
    write,
    d.history.length > 1 && h("section", { class: "sheet" }, h("h2", null, "Как менялась цена"), priceSteps(d.history)),
    about(d), safety(),
    h("div", { class: "dock" }, h("div", null, btn("Написать продавцу", () => write.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" }), "main"),
      iconBtn("open", "Открыть на сайте", () => openLink(d.url)), star({ pk: d.pk, fav: !!d.fav }, (f) => { d.fav = f; }))));
  writer(write, d);
  if (loaded) window.scrollTo(0, y);
}

function about(d) {
  const params = Object.entries(d.params || {});
  if (!d.text && !params.length && !d.seller.name && !d.seller.about.length) return null;
  const kind = d.seller.type && (d.seller.name ? d.seller.type.charAt(0).toLowerCase() + d.seller.type.slice(1) : d.seller.type);
  const who = [d.seller.name, kind, d.seller.rating && `рейтинг ${d.seller.rating}`].filter(Boolean).join(", ");
  return h("section", { class: "sheet about" }, h("h2", null, "Описание"), d.text ? h("p", { class: "pre" }, d.text) : h("p", { class: "note" }, "Описания нет."),
    params.length > 0 && [h("h3", null, "Характеристики"), h("dl", { class: "params" }, params.map(([k, v]) => [h("dt", null, k), h("dd", null, String(v))]))],
    (who || d.seller.about.length > 0) && [h("h3", null, "Продавец"), who && h("p", null, who), d.seller.about.length > 0 && h("p", { class: "note" }, cap(d.seller.about.join(", ")))],
    h("p", { class: "note small gap" }, [`Впервые увидел ${when(d.seen)}`, cap(d.views)].filter(Boolean).join(". ")));
}

// ---------------------------------------------------------------- сообщение продавцу

function writer(box, d) {
  let mode = "ask", style = d.style, text = "", token = 0;
  const keys = new Set(d.questions.filter((q) => q.on).map((q) => q.key)), body = h("div", { class: "gap" });
  const letter = h("div", { class: "letter", tabindex: "0" });
  const send = h("div", { class: "row gap" }, btn([icon("copy"), "Скопировать и открыть"], async () => {
    if (!text) { toast("Отметьте хотя бы один вопрос"); return; }
    const copied = await copy(text);
    buzz(copied ? "success" : "warning");
    if (!copied) { toast("Не дали скопировать. Выделите текст и скопируйте сами"); return; }
    openLink(d.url);
    if (!d.fav || d.fav.stage === "watch") toast("Скопировано. Вставьте в чат с продавцом", { text: "Отметить «Написал»", run: () => wrote(d) });
    else toast("Скопировано. Вставьте в чат с продавцом");
  }, "main wide"));
  const compose = async () => {
    const my = ++token;
    if (!keys.size) { text = ""; letter.textContent = "Отметьте вопросы — сообщение соберётся само."; return; }
    const r = await attempt(() => api.post(`items/${d.pk}/message`, { keys: [...keys], style }));
    if (r && my === token) { text = r.text; letter.textContent = text; }
  };
  const ask = () => {
    const row = (q) => checkbox(q.text, keys.has(q.key), (on) => { on ? keys.add(q.key) : keys.delete(q.key); compose(); });
    const first = d.questions.filter((q, i) => q.on || i < 6), rest = d.questions.filter((q) => !first.includes(q));
    const tail = h("div", { class: "rows" });
    fill(body, h("div", { class: "rows" }, first.map(row)), tail,
      rest.length > 0 && h("button", { class: "link", onclick: (e) => { add(tail, rest.map(row)); e.currentTarget.remove(); } }, `Ещё ${count(rest.length, "вопрос", "вопроса", "вопросов")}`),
      h("div", { class: "gap" }), seg([{ key: "full", label: "Списком" }, { key: "short", label: "Одной строкой" }], style, (v) => { style = v; compose(); }, "Вид сообщения"),
      h("div", { class: "gap" }), letter, send);
    letter.textContent = "Собираю сообщение…";
    compose();
  };
  const haggle = () => {
    const b = d.bargain;
    text = b.message; letter.textContent = text; ++token;
    fill(body, h("div", { class: "row wrap" }, h("div", { class: "grow" }, h("p", { class: "note" }, `Начните с, это −${b.percent}%`), tag(b.offer, false, "mid")),
      h("div", { class: "grow" }, h("p", { class: "note" }, "Хороший итог, до"), tag(b.aim, false, "mid"))),
    h("h3", null, `Шанс на скидку ${b.chance}`), h("ul", { class: "dots" }, b.reasons.map((t) => h("li", null, cap(t)))), h("div", { class: "gap" }), letter, send);
  };
  fill(box, h("h2", null, "Сообщение продавцу"),
    d.bargain && seg([{ key: "ask", label: "Вопросы" }, { key: "deal", label: "Торг" }], mode, (v) => { mode = v; v === "ask" ? ask() : haggle(); }, "О чём писать"), body);
  ask();
}

async function wrote(d) {
  if (!d.fav) { const r = await attempt(() => api.post(`items/${d.pk}/fav`, { on: true })); if (!r) return; d.fav = r.fav; store.deals++; }
  const f = await attempt(() => api.patch(`deals/${d.fav.id}`, { stage: "wrote" }));
  if (f) { d.fav = f; document.querySelector('.dock [aria-label="В сделки"]')?.setAttribute("aria-pressed", "true"); toast("Сделка на этапе «Написал»", { text: "Напомнить", run: () => go("deal", { deal: f }) }); }
}

// ---------------------------------------------------------------- «не то» и возврат

async function dislike(d, what, word) {
  const r = await attempt(() => api.post(`items/${d.pk}/dislike`, { what, ...(word && { word }) }));
  if (r) { toast(r.note); back(); }
}
function more(d) {
  const own = d.search;
  menu("Что сделать", [
    { icon: "hide", text: "Скрыть это объявление", run: () => dislike(d, "hide") },
    d.seller.known && { icon: "person", text: "Не показывать этого продавца", run: () => dislike(d, "seller") },
    own && d.price && { icon: "down", text: `Дорого: присылать дешевле ${money(d.price)}`, run: () => dislike(d, "price") },
    own && d.words.length > 0 && { icon: "word", text: "Лишнее слово в названии", run: () => dialog("Какое слово лишнее?", (close) => [
      h("p", { class: "note" }, `Объявления с ним больше не придут в «${own.name}».`), h("div", { class: "chips gap" }, d.words.map((w) => h("button", { class: "chip", onclick: () => { close(); dislike(d, "word", w); } }, w)))]) },
    own && { icon: "tune", text: "Настроить отслеживание", run: () => go("edit", { id: own.id }) },
    { icon: "open", text: `Открыть на ${d.site === "drom" ? "Дроме" : "Авито"}`, run: () => openLink(d.url) },
  ]);
}
async function restore(node, d, b) {
  busy(b, true);
  const r = await attempt(() => api.post(`items/${d.pk}/restore`));
  if (!r) { busy(b, false); return; }
  const fresh = await attempt(() => api.get(`items/${d.pk}`));
  if (fresh) draw(node, fresh, true);
  if (r.rule && d.search) toast("Вернул в ленту", { text: "Выключить это правило", run: async () => {
    if (await attempt(() => api.patch(`searches/${d.search.id}`, { rule_off: r.rule.key }))) toast("Правило выключено для этого отслеживания");
  } });
  else toast("Вернул в ленту");
}
