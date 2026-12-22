import { initData } from "./tg.js";

export class ApiError extends Error {
  constructor(text, status, code) { super(text); this.status = status; this.code = code; }
}

async function call(method, path, data) {
  let r;
  try {
    r = await fetch(`api/${path}`, {
      method, headers: { Authorization: `tma ${initData}`, ...(data === undefined ? {} : { "Content-Type": "application/json" }) },
      body: data === undefined ? undefined : JSON.stringify(data),
    });
  } catch { throw new ApiError("Нет связи с ботом. Проверьте интернет и попробуйте ещё раз", 0, "net"); }
  let out = null;
  try { out = await r.json(); } catch { /* ответ не от бота */ }
  if (!r.ok || out === null) throw new ApiError(out?.error || "Бот сейчас не отвечает. Попробуйте чуть позже", r.status, out?.code || "");
  return out;
}

export const get = (path, query) => call("GET", query ? `${path}?${new URLSearchParams(query)}` : path);
export const post = (path, data = {}) => call("POST", path, data);
export const patch = (path, data) => call("PATCH", path, data);
export const del = (path) => call("DELETE", path);
