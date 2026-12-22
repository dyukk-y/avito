// Связь с Telegram без внешнего скрипта: telegram.org бывает недоступен, а протокол событий открытый
// (https://core.telegram.org/api/web-events). Вне Telegram всё это просто молчит.
const hash = new URLSearchParams(location.hash.slice(1));
export const initData = hash.get("tgWebAppData") || "";
const listeners = {};

function post(type, data = {}) {
  try {
    if (window.TelegramWebviewProxy) window.TelegramWebviewProxy.postEvent(type, JSON.stringify(data));
    else if (window.external && "notify" in window.external) window.external.notify(JSON.stringify({ eventType: type, eventData: data }));
    else if (window.parent !== window) window.parent.postMessage(JSON.stringify({ eventType: type, eventData: data }), "https://web.telegram.org");
    else return false;
    return true;
  } catch { return false; }
}

function receive(type, data) { (listeners[type] || []).forEach((f) => f(data || {})); }
window.Telegram = { ...window.Telegram, WebView: { receiveEvent: receive } };
window.TelegramGameProxy = { receiveEvent: receive };
window.TelegramGameProxy_receiveEvent = receive;
window.addEventListener("message", (e) => {
  if (e.source !== window.parent || e.origin !== "https://web.telegram.org") return;
  try { const m = JSON.parse(e.data); receive(m.eventType, m.eventData); } catch { /* чужое сообщение */ }
});
export const on = (type, f) => (listeners[type] ||= []).push(f);

// --- тема: светлая или тёмная, как в самом Telegram
function dark(hex) {
  const n = parseInt(String(hex || "").slice(1), 16);
  return Number.isNaN(n) ? matchMedia("(prefers-color-scheme: dark)").matches : ((n >> 16) * 299 + (n >> 8 & 255) * 587 + (n & 255) * 114) / 1000 < 128;
}
function theme(p) {
  const isDark = dark(p.bg_color);
  document.documentElement.dataset.theme = isDark ? "dark" : "light";
  const bg = isDark ? "#0e1420" : "#e9edf2";
  post("web_app_set_header_color", { color: bg });
  post("web_app_set_background_color", { color: bg });
}

export function start() {
  let p = {};
  try { p = JSON.parse(hash.get("tgWebAppThemeParams") || "{}"); } catch { /* по умолчанию */ }
  theme(p);
  on("theme_changed", (d) => theme(d.theme_params || {}));
  if (window.parent !== window) post("iframe_ready");
  post("web_app_ready");
  post("web_app_expand");
  post("web_app_setup_swipe_behavior", { allow_vertical_swipe: false });
}

export const backButton = (visible) => post("web_app_setup_back_button", { is_visible: visible });
export const tick = () => post("web_app_trigger_haptic_feedback", { type: "selection_change" });
export const buzz = (kind = "success") => post("web_app_trigger_haptic_feedback", { type: "notification", notification_type: kind });
export const close = () => post("web_app_close");
export function openLink(url) {
  if (!/^https?:\/\//.test(url)) return;
  if (!post("web_app_open_link", { url })) window.open(url, "_blank", "noopener");
}
