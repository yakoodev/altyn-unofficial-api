"use strict";
// Altyn API web UI: plain JS, talks to this service's own API with the key from sessionStorage.

const $ = (id) => document.getElementById(id);
const KEY = "altyn-key";
let scopes = [];
let opsCursor = null;

const NETS = {
  usdt: [["trc20", "TRC20 (Tron)"], ["ton", "TON"], ["bsc", "BNB Chain (BEP20)"], ["polygon", "Polygon"],
         ["arbitrum", "Arbitrum"], ["erc20", "Ethereum (ERC20)"]],
  usdc: [["polygon", "Polygon"], ["bsc", "BNB Chain (BEP20)"], ["arbitrum", "Arbitrum"], ["erc20", "Ethereum (ERC20)"]],
};
const OUT_TYPES = ["withdraw", "transfer_out", "payment", "purchase"];
const TR_STATUS = {
  pending: "⏳ ждёт подтверждения в боте", confirmed: "🔄 отправляется", submitted: "✅ отправлен",
  rejected: "❌ отклонён", expired: "⌛ сгорел", failed: "⚠️ не прошёл", needs_step: "❓ нужен ещё шаг",
};

function toast(text) {
  const t = $("toast"); t.textContent = text; t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => (t.hidden = true), 2200);
}

function el(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v; else if (k.startsWith("on")) n.addEventListener(k.slice(2), v); else n.setAttribute(k, v);
  }
  for (const c of children) if (c != null) n.append(c);
  return n;
}

function rub(v, sign) {
  const n = Number(v);
  if (!isFinite(n)) return String(v ?? "—");
  const s = Math.abs(n).toLocaleString("ru-RU", { minimumFractionDigits: n % 1 ? 2 : 0, maximumFractionDigits: 2 });
  return (n < 0 ? "−" : sign && n > 0 ? "+" : "") + s + " ₽";
}

function when(v) {
  const d = typeof v === "number" ? new Date(v * 1000) : new Date(v);
  return isNaN(d) ? "" : d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { ...(opts.headers || {}), Authorization: "Bearer " + sessionStorage.getItem(KEY) } });
  if (r.status === 401) { logout(); throw new Error("ключ не подошёл"); }
  if (!r.ok) {
    let msg = r.status + "";
    try { const j = await r.json(); msg = typeof j.detail === "string" ? j.detail : j.detail?.detail?.detail || JSON.stringify(j.detail); } catch {}
    throw new Error(msg);
  }
  return opts.raw ? r : r.json();
}

async function copy(text) {
  try { await navigator.clipboard.writeText(text); toast("Скопировано"); } catch { toast("Не удалось скопировать"); }
}

// --- login -------------------------------------------------------------------
function logout() { sessionStorage.removeItem(KEY); location.reload(); }

async function start() {
  if (!sessionStorage.getItem(KEY)) { $("login").hidden = false; return; }
  try {
    const me = await api("/v2/me");
    scopes = me.scopes; $("version").textContent = me.version;
  } catch (e) {
    sessionStorage.removeItem(KEY); $("login").hidden = false;
    $("login-error").textContent = "Не вошёл: " + e.message; $("login-error").hidden = false; return;
  }
  $("app").hidden = false;
  buildTabs();
  loadOverview();
}

$("login-form").addEventListener("submit", (e) => {
  e.preventDefault(); sessionStorage.setItem(KEY, $("key").value.trim()); $("key").value = ""; start();
});
$("logout").addEventListener("click", logout);

// --- tabs ----------------------------------------------------------------------
function buildTabs() {
  const tabs = [["overview", "Обзор"], ["topup", "Пополнение"]];
  if (scopes.includes("card")) tabs.push(["card", "Карта"]);
  if (scopes.includes("transfer")) tabs.push(["transfer", "Переводы"]);
  const nav = $("tabs"); nav.innerHTML = "";
  for (const [id, title] of tabs) nav.append(el("button", { "data-id": id, onclick: () => show(id) }, title));
  show("overview");
}
function show(id) {
  document.querySelectorAll("section[data-tab]").forEach((s) => (s.hidden = s.dataset.tab !== id));
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.id === id));
  if (id === "card") loadCards();
  if (id === "topup" && !$("network").options.length) fillNets();
}

// --- overview ------------------------------------------------------------------
async function loadOverview() {
  fetch("/health").then((r) => r.json()).then((h) => {
    $("health").textContent = `Telegram: ${h.telegram} · мини-апп: ${h.miniapp}`;
  }).catch(() => {});
  try {
    const b = await api("/v2/balance");
    $("balance").textContent = b.accounts.map((a) => rub(a.balance)).join(" · ") || "—";
  } catch (e) {
    try { const b = await api("/balance"); $("balance").textContent = rub(b.balance); $("health").textContent += " · баланс из сообщений бота"; }
    catch { $("balance").textContent = "—"; $("health").textContent += " · " + e.message; }
  }
  opsCursor = null; $("ops").innerHTML = ""; loadOps();
}

async function loadOps() {
  const type = $("ops-filter").value;
  const q = new URLSearchParams(); if (opsCursor) q.set("cursor", opsCursor); if (type) q.set("type", type);
  $("ops-more").disabled = true;
  try {
    const page = await api("/v2/operations?" + q);
    for (const o of page.operations) $("ops").append(opRow(o));
    opsCursor = page.next_cursor; $("ops-more").hidden = !opsCursor;
    if (!$("ops").children.length) $("ops").append(el("div", { class: "muted small" }, "Операций нет"));
  } catch (e) {
    $("ops").append(el("div", { class: "error small" }, "Операции не загрузились: " + e.message));
  } finally { $("ops-more").disabled = false; }
}

function opRow(o) {
  const out = OUT_TYPES.includes(o.type);
  const orig = o.original_currency && o.original_currency !== o.currency ? ` · ${o.original_amount} ${o.original_currency}` : "";
  const pending = String(o.status) === "2" ? "" : " · в обработке";
  return el("div", { class: "op", onclick: () => openOp(o.token) },
    el("div", {}, o.label || o.type, el("div", { class: "sub" }, when(o.created_at) + orig + pending)),
    el("div", { class: "amt" + (out ? "" : " in") }, rub(out ? -o.amount : o.amount, true)));
}

async function openOp(token) {
  $("drawer").hidden = false; $("d-content").innerHTML = "Загружаю…";
  try {
    const d = await api("/v2/operations/" + token);
    const rows = [["Сумма", rub(d.amount) + " " + (d.currency !== "RUB" ? d.currency : "")], ["Когда", when(d.created_at)],
      ["Тип", d.type], ["Получатель / источник", d.label], ["Комиссия", d.provider_fee], ["Курс", d.rate],
      ["Баланс до", d.account_balance_before && rub(d.account_balance_before)], ["Баланс после", d.account_balance && rub(d.account_balance)],
      ["Метод", d.method_key], ["Комментарий", d.comment], ["ID", d.token]];
    const kv = el("div", { class: "kv" });
    for (const [k, v] of rows) if (v != null && v !== "") kv.append(el("div", {}, k), el("div", {}, String(v)));
    const btn = el("button", { class: "ghost", onclick: () => receipt(token, btn) }, "Квитанция PDF");
    $("d-content").replaceChildren(kv, el("div", { class: "row" }, btn));
  } catch (e) { $("d-content").textContent = "Не загрузилось: " + e.message; }
}

async function receipt(token, btn) {
  btn.disabled = true;
  try {
    const r = await api(`/v2/operations/${token}/receipt`, { raw: true });
    const url = URL.createObjectURL(await r.blob());
    window.open(url, "_blank"); setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch (e) { toast("Квитанции нет: " + e.message); } finally { btn.disabled = false; }
}

$("d-close").addEventListener("click", () => ($("drawer").hidden = true));
$("drawer").addEventListener("click", (e) => { if (e.target.id === "drawer") $("drawer").hidden = true; });
$("ops-more").addEventListener("click", loadOps);
$("ops-filter").addEventListener("change", () => { opsCursor = null; $("ops").innerHTML = ""; loadOps(); });

// --- 3DS code --------------------------------------------------------------------
$("code-get").addEventListener("click", async () => {
  const b = $("code-get"); b.disabled = true; $("code").textContent = "······";
  $("code-note").textContent = "Жду код до 60 секунд: оплати на сайте, Altyn пришлёт его в бот…";
  try {
    const since = Math.floor(Date.now() / 1000) - 300;
    const r = await api(`/code?since=${since}&wait=60`);
    if (r.code) {
      $("code").textContent = r.code; $("code-copy").hidden = false; $("code-copy").onclick = () => copy(r.code);
      $("code-note").textContent = "Код пришёл в " + when(r.at) + ". Он выдан, повторно не выдаётся.";
    } else { $("code-note").textContent = "Новых кодов за последние 5 минут нет."; }
  } catch (e) { $("code-note").textContent = "Не получилось: " + e.message; } finally { b.disabled = false; }
});

// --- top-up ------------------------------------------------------------------------
function fillNets() {
  const n = $("network"); n.innerHTML = "";
  for (const [v, t] of NETS[$("coin").value]) n.append(el("option", { value: v }, t));
}
$("coin").addEventListener("change", fillNets);
$("topup-get").addEventListener("click", async () => {
  const b = $("topup-get"); b.disabled = true; $("topup").hidden = true;
  try {
    const d = await api(`/v2/topup/${$("coin").value}?network=${$("network").value}`);
    $("addr").textContent = d.address; const rate = parseFloat(String(d.rate_rub).replace(/[^\d.,]/g, "").replace(",", "."));
    $("rate").textContent = (isFinite(rate) ? rub(rate) : d.rate_rub) + " за 1 " + $("coin").value.toUpperCase();
    $("topup").hidden = false;
  } catch (e) { toast("Не получилось: " + e.message); } finally { b.disabled = false; }
});
document.addEventListener("click", (e) => {
  const c = e.target.closest("[data-copy]"); if (c) copy($(c.dataset.copy).textContent);
});

// --- card ------------------------------------------------------------------------------
async function loadCards() {
  $("cards").innerHTML = "Загружаю…";
  try {
    const cards = await api("/v2/cards");
    $("cards").replaceChildren(...cards.map((c) => {
      const box = el("div");
      const btn = el("button", { class: "ghost", onclick: () => reveal(c.last_4_digits, box, btn) }, "Показать реквизиты");
      return el("div", { class: "op" },
        el("div", {}, `${c.payment_system || ""} ··${c.last_4_digits}`, el("div", { class: "sub" }, `${c.holder_name || ""} · ${c.effective_status || ""}`), box),
        el("div", {}, btn));
    }));
  } catch (e) { $("cards").textContent = "Не загрузились: " + e.message; }
}

async function reveal(last4, box, btn) {
  btn.disabled = true;
  try {
    const s = await api(`/v2/card/${last4}/secret`);
    const a = s.address || {};
    const rows = [["Номер", s.pan.replace(/(\d{4})(?=\d)/g, "$1 ")], ["Срок", s.expiry], ["CVV", s.cvv], ["Держатель", s.holder],
      ["Адрес", [a.addressLine, a.city, a.postalCode, a.country].filter(Boolean).join(", ")], ["Телефон", s.phone || "не задан"]];
    const kv = el("div", { class: "kv" });
    for (const [k, v] of rows) kv.append(el("div", {}, k), el("div", {}, el("code", { class: "copyable", title: "Нажми, чтобы скопировать", onclick: () => copy(v.replace(/ /g, k === "Номер" ? "" : " ")) }, v)));
    box.replaceChildren(kv); btn.hidden = true;
  } catch (e) { toast("Не получилось: " + e.message); btn.disabled = false; }
}

// --- transfers ---------------------------------------------------------------------------
$("tr-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const b = e.target.querySelector("button"); b.disabled = true; $("tr-status").textContent = "Открываю перевод в мини-аппе…";
  try {
    const t = await api("/v2/transfers", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ phone: $("tr-phone").value, amount: Number($("tr-amount").value) }) });
    trackTransfer(t.id);
  } catch (err) { $("tr-status").textContent = "Не получилось: " + err.message; } finally { b.disabled = false; }
});

function renderTransfer(t) {
  const p = t.preview || {};
  return el("div", { class: "op" },
    el("div", {}, `#${t.id} · ${p.recipient_name || t.phone}`,
      el("div", { class: "sub" }, `${TR_STATUS[t.status] || t.status}${t.result?.error ? " · " + t.result.error : ""}`)),
    el("div", { class: "amt" }, p.total || rub(t.amount)));
}

async function trackTransfer(id) {
  const row = el("div"); $("tr-list").prepend(row); $("tr-status").textContent = "";
  for (let i = 0; i < 400; i++) {
    try {
      const t = await api("/v2/transfers/" + id);
      row.replaceChildren(renderTransfer(t));
      if (!["pending", "confirmed"].includes(t.status)) return;
    } catch (e) { row.textContent = "Статус не получен: " + e.message; }
    await new Promise((r) => setTimeout(r, 3000));
  }
}

start();
