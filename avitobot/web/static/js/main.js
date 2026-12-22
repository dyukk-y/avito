import { h, fill, btn } from "./dom.js";
import { back, go, store, tab } from "./app.js";
import * as api from "./api.js";
import * as tg from "./tg.js";
import "./editor.js";
import "./feed.js";
import "./item.js";
import "./searches.js";
import "./deals.js";
import "./settings.js";

tg.start();
tg.on("back_button_pressed", back);

const stop = (title, text, action) => fill(document.getElementById("view"), h("section", { class: "sheet empty" }, h("h1", null, title), h("p", { class: "note gap" }, text), action));

async function boot() {
  if (!tg.initData) { stop("Откройте из Telegram", "Приложение работает внутри чата с ботом: напишите ему /app или нажмите «Приложение» рядом с полем ввода."); return; }
  try { Object.assign(store, await api.get("boot")); } catch (e) {
    if (e.code === "closed") stop("Это закрытый бот", e.message);
    else if (e.code === "login") stop("Нужно открыть заново", e.message, btn("Закрыть", tg.close, "main"));
    else stop("Не получилось загрузить", e.message, btn("Попробовать ещё раз", () => { location.reload(); }, "main"));
    return;
  }
  // бот открывает сразу нужное: ?item=…, ?search=…, ?tab=…
  const q = new URLSearchParams(location.search), id = (k) => (/^\d+$/.test(q.get(k) || "") ? Number(q.get(k)) : 0);
  tab(["feed", "searches", "create", "deals", "settings"].includes(q.get("tab")) ? q.get("tab") : "feed");
  if (id("item")) go("item", { pk: id("item") });
  else if (id("search")) go("search", { id: id("search") });
}
boot();
