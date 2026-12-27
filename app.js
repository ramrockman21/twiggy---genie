/* Twiggy Genie frontend — vanilla JS, no build step, no CDN.
   Talks to: /api/chat/stream (SSE agent), /api/cart, /api/orders, /api/restaurants. */
"use strict";
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const inr = (n) => "₹" + Number(n || 0).toLocaleString("en-IN");
const ALLERGENS = ["peanut", "dairy", "gluten", "soy", "egg", "tree_nut", "shellfish"];
let token = localStorage.getItem("twiggy_token") || "";
let user = null, cart = null, currentOrderId = null, eventSource = null;
let previewState = null; // sidebar preview -> double-confirm-above-2000 state

/* ---------- helpers ---------- */
function toast(msg, ms = 3200) {
  const t = $("#toast"); t.textContent = msg; t.classList.remove("hidden");
  setTimeout(() => t.classList.add("hidden"), ms);
}
async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: "Bearer " + token } : {}), ...(opts.headers || {}) },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || data.message || `Request failed (${res.status})`);
  return data;
}
const spice = (n) => "🌶️".repeat(Math.min(5, n || 0)) || "no spice";
function vegDot(vt) {
  const cls = vt === "nonveg" ? "nonveg" : vt === "egg" ? "egg" : "";
  const label = vt === "nonveg" ? "Non-veg" : vt === "egg" ? "Egg" : "Veg";
  return `<span class="vegdot ${cls}" title="${label}"></span>`;
}
function md(text) {
  return esc(text).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/\n/g, "<br>");
}
function speak(text) {
  if (!$("#speakToggle").checked || !("speechSynthesis" in window)) return;
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text.slice(0, 400)); u.lang = "en-IN"; speechSynthesis.speak(u);
}

/* ---------- session ---------- */
async function ensureSession() {
  if (token) {
    try { user = (await api("/api/auth/me")).user; } catch { token = ""; }
  }
  if (!user) {
    // One-click demo profile (also the shape the brief's tests use).
    const data = await api("/api/eval/token", {
      method: "POST",
      body: JSON.stringify({ diet: "veg", allergens: [], city: $("#citySelect").value, budget: 500 }),
    });
    token = data.token; localStorage.setItem("twiggy_token", token);
    user = (await api("/api/auth/me")).user;
  }
  renderProfile();
}
function renderProfile() {
  if (!user) return;
  $("#profileLabel").textContent = user.name || "Guest";
  $("#citySelect").value = user.city || "Bengaluru";
  $("#profileSummary").innerHTML =
    `<span class="tag">${esc(user.diet)}</span><span class="tag">${esc(user.city)}</span><span class="tag">budget ${inr(user.budget)}</span><br>` +
    (user.allergens.length ? "🚫 Allergens: <b>" + user.allergens.map(esc).join(", ") + "</b> — blocked in code"
                           : "No allergens recorded — <a href='#' id='editAllergens'>add yours</a> so Genie protects you.");
  const link = document.querySelector("#editAllergens");
  if (link) link.onclick = (e) => { e.preventDefault(); openAuth("profile"); };
  // fill profile form
  $("#pName").value = user.name || ""; $("#pCity").value = user.city || "Bengaluru";
  $("#pDiet").value = user.diet || "veg"; $("#pBudget").value = user.budget || 500;
  $("#pAddress").value = user.address_line || "";
  document.querySelectorAll("#allergenChips input").forEach((cb) => { cb.checked = (user.allergens || []).includes(cb.value); });
}

/* ---------- cart ---------- */
async function refreshCart() {
  try { cart = await api("/api/cart"); } catch { return; }
  previewState = null;
  const body = $("#cartBody");
  if (!cart.items.length) {
    body.innerHTML = `<p class="muted">Your cart is empty — Genie will fill it as you chat.</p>`;
    return;
  }
  const warns = [];
  if (cart.total > 2000) warns.push(`⚠️ Total ${inr(cart.total)} is above ₹2,000 — you'll confirm twice before ordering.`);
  else if (user && cart.total > user.budget) warns.push(`Total ${inr(cart.total)} is above your default budget of ${inr(user.budget)}.`);
  body.innerHTML =
    `<div class="muted small">From <b>${esc(cart.restaurant_name)}</b> · ETA ~${cart.eta_minutes} min · ${cart.is_open ? "open" : "closed"}</div>` +
    cart.items.map((i) => `
      <div class="cart-item">${vegDot(i.veg_type)}
        <div class="item-main">
          <div class="item-name">${esc(i.name)}</div>
          <div class="item-meta">${inr(i.price)} · ${spice(i.spice_level)}${i.jain_friendly ? " · Jain-friendly" : ""}<br>
            ${i.allergens.length ? i.allergens.map((a) => `<span class="allergen-tag">${esc(a)}</span>`).join(" ") : ""} ${i.safe_for_user === false ? `<span class="allergen-tag">${esc(i.blocked_reason || "unsafe for you")}</span>` : `<span class="safe-tag">safe for you ✓</span>`}
          </div>
        </div>
        <div class="qty"><button data-act="dec" data-id="${i.id}">−</button><b>${i.qty}</b><button data-act="inc" data-id="${i.id}">+</button></div>
        <b>${inr(i.line_total)}</b>
      </div>`).join("") +
    warns.map((w) => `<div class="warn-box">${esc(w)}</div>`).join("") +
    `<div class="totals"><div><span>Subtotal</span><span>${inr(cart.subtotal)}</span></div>
     <div><span>Delivery ${cart.delivery_fee === 0 ? "(FREE above ₹499)" : ""}</span><span>${inr(cart.delivery_fee)}</span></div>
     <div class="grand"><span>Total</span><span>${inr(cart.total)}</span></div></div>
     <button class="primary-btn" id="sidebarPlaceBtn" style="margin-top:10px">Preview &amp; place order</button>
     <p class="muted small" id="sidebarPlaceHint">Uses the same preview → confirmation flow as MCP. Above ₹2,000 asks twice.</p>`;
  body.querySelectorAll("[data-act]").forEach((b) => b.onclick = async () => {
    const item = cart.items.find((x) => x.id === b.dataset.id);
    const qty = b.dataset.act === "inc" ? item.qty + 1 : item.qty - 1;
    if (qty <= 0) await api(`/api/cart/items/${item.id}`, { method: "DELETE" });
    else await api(`/api/cart/items/${item.id}?qty=${qty}`, { method: "PATCH" });
    refreshCart();
  });
  $("#sidebarPlaceBtn").onclick = sidebarPlace;
  $("#clearCartBtn").onclick = async () => { await api("/api/cart/clear", { method: "POST" }); refreshCart(); toast("Cart cleared"); };
}
async function sidebarPlace() {
  const btn = $("#sidebarPlaceBtn");
  if (!previewState) {
    const preview = await api("/api/orders/preview", { method: "POST" });
    previewState = { ...preview, askedTwice: false };
    btn.textContent = preview.total > 2000 ? `Confirm ${inr(preview.total)} (1 of 2)` : `Place order · ${inr(preview.total)}`;
    toast(`Preview ready — ETA ~${preview.eta_minutes} min. Tap again to place.`);
    return;
  }
  if (previewState.total > 2000 && !previewState.askedTwice) {
    previewState.askedTwice = true;
    btn.textContent = `Confirm again · ${inr(previewState.total)} (2 of 2)`;
    toast("Above ₹2,000 — tap once more to confirm.");
    return;
  }
  const order = await api("/api/orders", { method: "POST", body: JSON.stringify({ confirmation_id: previewState.confirmation_id }) });
  previewState = null;
  addMessage("assistant", `Order ${order.id} placed from the cart panel — ₹${order.total}. Watch it live below!`);
  currentOrderId = order.id; startTracking(order); refreshCart(); refreshUsual();
}

/* ---------- tracking (SSE) ---------- */
function renderTracking(order) {
  $("#trackingCard").classList.remove("hidden");
  $("#cancelOrderBtn").classList.toggle("hidden", !(order.status === "PLACED" || order.status === "ACCEPTED"));
  const stages = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
  const cur = order.cancelled ? -1 : stages.indexOf(order.status);
  $("#trackingBody").innerHTML =
    `<div class="muted small"><b>${esc(order.id)}</b> · ${esc(order.restaurant_name)} · ₹${order.total} · ETA ~${order.eta_minutes} min</div>
     <ul class="steps">${order.cancelled
       ? `<li class="now"><span class="dot">✕</span><div>Cancelled <small>${esc(order.cancel_reason || "")}</small></div></li>`
       : stages.map((s, i) => `<li class="${i < cur ? "done" : i === cur ? "done now" : ""}"><span class="dot">${i < cur ? "✓" : i + 1}</span><div>${s.replaceAll("_", " ")} <small>${order.history[i] ? new Date(order.history[i].at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" }) : ""}</small></div></li>`).join("")}
     </ul>`;
}
function startTracking(order) {
  renderTracking(order);
  if (eventSource) eventSource.close();
  if (["DELIVERED", "CANCELLED"].includes(order.status)) return;
  eventSource = new EventSource(`/api/orders/${order.id}/events?token=${encodeURIComponent(token)}`);
  eventSource.addEventListener("status", (e) => { const o = JSON.parse(e.data); renderTracking(o); if (["DELIVERED","CANCELLED"].includes(o.status)) { eventSource.close(); if (o.status === "DELIVERED") toast("🎉 Order delivered!"); } });
  eventSource.onerror = () => { /* polling below still updates via chat/cart refreshes */ };
}
async function refreshLatestOrder() {
  const { orders } = await api("/api/orders");
  if (orders.length) { currentOrderId = orders[0].id; startTracking(orders[0]); }
}

/* ---------- preference memory / suggestions ---------- */
async function refreshUsual() {
  try {
    const { usual } = await api("/api/preferences/usual");
    if (!usual) { $("#usualCard").classList.add("hidden"); return; }
    $("#usualCard").classList.remove("hidden");
    $("#usualBody").innerHTML =
      `<p style="margin:4px 0">Your usual: <b>${esc(usual.dish.name)}</b> from ${esc(usual.restaurant_name)} — ordered ${usual.times_ordered}×.</p>
       ${usual.still_safe_for_user ? "" : '<p class="muted small">⚠️ It no longer fits your current diet/allergens.</p>'}
       <button class="ghost-btn" id="reorderUsual">Reorder my usual</button>`;
    $("#reorderUsual").onclick = () => sendChat("your usual");
  } catch {}
}
async function refreshSuggestions() {
  try {
    const s = await api(`/api/suggestions?hour=${new Date().getHours()}`);
    $("#suggestionText").innerHTML = `<b>${esc(s.title)}:</b> ${esc(s.suggestion_text)} <span class="muted">(${s.dishes.join(" · ")})</span>`;
  } catch {}
}

/* ---------- restaurants explorer ---------- */
async function loadRestaurants() {
  const params = new URLSearchParams({
    city: $("#citySelect").value,
    open_only: $("#fOpen").checked ? "true" : "false",
    veg_only: $("#fVeg").checked ? "true" : "false",
    limit: "60",
  });
  if ($("#fSearch").value) params.set("search", $("#fSearch").value);
  if ($("#fCuisine").value) params.set("cuisine", $("#fCuisine").value);
  const data = await api(`/api/restaurants?${params}`);
  $("#restaurantGrid").innerHTML = data.restaurants.length ? data.restaurants.map((r) => `
    <article class="rest">
      <div><h3>${esc(r.name)}</h3>
      <span class="badge ${r.is_open ? "open" : "closed"}">${r.is_open ? "Open" : "Closed"}</span>
      <span class="badge cuisine">${esc(r.cuisine)}</span></div>
      <div class="meta">⭐ ${r.rating} · ${esc(r.city)} · ${"₹".repeat(r.price_band)} · ${esc(r.open_hours)}${r.eta_minutes ? ` · ~${r.eta_minutes} min delivery` : ""}</div>
      <p class="desc">${esc(r.description)}</p>
      <div class="foot"><span class="muted small">${r.id}</span>
      <button class="menu-btn" data-menu="${r.id}" ${r.is_open ? "" : "disabled"}>${r.is_open ? "View menu" : "Closed"}</button></div>
    </article>`).join("") : `<p class="muted">No restaurants match those filters.</p>`;
  document.querySelectorAll("[data-menu]").forEach((b) => (b.onclick = () => openMenu(b.dataset.menu)));
}
async function openMenu(rid) {
  const menu = await api(`/api/restaurants/${rid}/menu`);
  $("#menuBody").innerHTML =
    `<h3 style="margin-top:0">${esc(menu.restaurant.name)} <span class="badge ${menu.restaurant.is_open ? "open" : "closed"}">${menu.restaurant.is_open ? "Open" : "Closed"}</span></h3>
     <p class="muted">${esc(menu.restaurant.cuisine)} · ⭐ ${menu.restaurant.rating} · ${esc(menu.restaurant.description)}</p>
     <p class="muted small">Dishes unsafe for your profile are marked — the backend will refuse them anyway (guardrails in code).</p>` +
    menu.dishes.map((d) => `
      <div class="dish-row">${vegDot(d.veg_type)}
        <div class="grow"><b>${esc(d.name)}</b> · ${inr(d.price)} · ${spice(d.spice_level)}
          <div class="muted small">⭐ ${d.rating} · prep ${d.prep_minutes} min${d.jain_friendly ? " · Jain-friendly" : ""}
          ${d.allergens.length ? " · " + d.allergens.map((a) => `<span class="allergen-tag">${esc(a)}</span>`).join(" ") : ""}
          ${d.safe_for_user === false ? `<span class="allergen-tag">blocked: ${esc(d.blocked_reason || "")}</span>` : `<span class="safe-tag">safe ✓</span>`}</div>
        </div>
        <button class="add-btn" data-add="${d.id}" ${d.safe_for_user === false ? "disabled title='Unsafe for your profile'" : ""}>Add</button>
      </div>`).join("");
  $("#menuModal").classList.remove("hidden");
  document.querySelectorAll("[data-add]").forEach((b) => (b.onclick = async () => {
    try { await api("/api/cart/items", { method: "POST", body: JSON.stringify({ dish_id: b.dataset.add, qty: 1 }) }); toast("Added to cart"); refreshCart(); }
    catch (e) { toast(e.message); }
  }));
}

/* ---------- chat ---------- */
function addMessage(role, text, trace) {
  const box = $("#messages");
  const div = document.createElement("div");
  div.className = "msg " + role;
  div.innerHTML = `<div class="avatar">${role === "user" ? "🧑" : "🧞"}</div>
    <div class="bubble">${md(text)}${trace && trace.length ? traceHtml(trace) : ""}</div>`;
  box.appendChild(div); box.scrollTop = box.scrollHeight;
  return div.querySelector(".bubble");
}
function traceHtml(trace) {
  return `<div class="trace"><details open><summary>🔧 Tool calls (${trace.length}) — same MCP tools, server-side</summary>
    ${trace.map((t) => `<div><b>${esc(t.tool)}</b> <span class="muted">${esc(JSON.stringify(t.args))}</span><pre>${esc(JSON.stringify(t.result_summary || t.status))}</pre></div>`).join("")}
    </details></div>`;
}
async function sendChat(text) {
  addMessage("user", text);
  const bubble = addMessage("assistant", `<span class="dots"><span>.</span><span>.</span><span>.</span></span>`);
  const trace = [];
  let streamed = "";
  try {
    const res = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
      body: JSON.stringify({ message: text }),
    });
    if (!res.ok || !res.body) throw new Error("stream failed");
    const reader = res.body.getReader(); const dec = new TextDecoder();
    let buf = "", final = null;
    while (true) {
      const { done, value } = await reader.read(); if (done) break;
      buf += dec.decode(value, { stream: true });
      const parts = buf.split("\n\n"); buf = parts.pop();
      for (const part of parts) {
        const lines = part.split("\n");
        const ev = (lines.find((l) => l.startsWith("event:")) || "").slice(6).trim();
        const dataLine = lines.find((l) => l.startsWith("data:"));
        if (!dataLine) continue;
        const data = JSON.parse(dataLine.slice(5).trim());
        if (ev === "tool_call") { trace.push(data); bubble.innerHTML = md(streamed || "Working on it…") + traceHtml(trace); }
        if (ev === "token") { streamed += data.token; bubble.innerHTML = md(streamed) + traceHtml(trace); $("#messages").scrollTop = 1e9; }
        if (ev === "done") final = data;
      }
    }
    if (!final) throw new Error("no result");
    bubble.innerHTML = md(final.reply) + traceHtml(final.tool_calls || trace);
    if (final.action === "preview") {
      bubble.innerHTML += `<div class="preview-box ${final.preview?.requires_double_confirmation ? "amber" : ""}">
        🧾 Ready to order · ${inr(final.preview?.total)} · ETA ~${final.preview?.eta_minutes} min
        <div class="inline-actions"><button class="confirm-btn" id="chatYes">Yes, place it</button>
        <button class="edit-btn" id="chatEdit">Keep editing</button></div></div>`;
      bubble.querySelector("#chatYes").onclick = () => sendChat("yes");
      bubble.querySelector("#chatEdit").onclick = () => { bubble.querySelector(".preview-box")?.remove(); toast("No problem — tell me the change (e.g. “make it two”)"); };
    }
    if (final.order) { currentOrderId = final.order.id; startTracking(final.order); refreshUsual(); }
    speak(final.reply);
  } catch (e) {
    try {
      const r = await api("/api/chat", { method: "POST", body: JSON.stringify({ message: text }) });
      bubble.innerHTML = md(r.reply) + traceHtml(r.tool_calls || []);
      if (r.order) { currentOrderId = r.order.id; startTracking(r.order); refreshUsual(); }
      speak(r.reply);
    } catch (e2) { bubble.innerHTML = "⚠️ " + esc(e2.message); }
  }
  refreshCart();
  $("#messages").scrollTop = 1e9;
}

/* voice in (bonus) — Web Speech API where available */
$("#micBtn").onclick = () => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) { toast("Voice input needs Chrome/Edge. Typing works everywhere — Hinglish welcome!"); return; }
  const rec = new SR(); rec.lang = "en-IN"; rec.interimResults = false;
  $("#micBtn").classList.add("listening");
  rec.onresult = (e) => { const text = e.results[0][0].transcript; $("#chatText").value = text; sendChat(text); };
  rec.onend = () => $("#micBtn").classList.remove("listening");
  rec.onerror = () => $("#micBtn").classList.remove("listening");
  rec.start(); toast("Listening… say your order (English or Hinglish)");
};

/* ---------- wiring ---------- */
$("#chatForm").onsubmit = (e) => {
  e.preventDefault();
  const text = $("#chatText").value.trim(); if (!text) return;
  $("#chatText").value = ""; sendChat(text);
};
document.querySelectorAll("#chips button, .example-link").forEach((b) =>
  b.onclick = () => sendChat(b.dataset.prompt || b.textContent.trim()));
$("#citySelect").onchange = async (e) => {
  if (user) { user = await api("/api/profile", { method: "PATCH", body: JSON.stringify({ city: e.target.value }) }).then((r) => r.user); renderProfile(); }
  loadRestaurants();
};
["fSearch", "fCuisine", "fVeg", "fOpen"].forEach((id) => $("#" + id).addEventListener("input", loadRestaurants));
$("#cancelOrderBtn").onclick = async () => {
  if (!currentOrderId) return;
  try { const o = await api(`/api/orders/${currentOrderId}/cancel`, { method: "POST" }); renderTracking(o); toast("Order cancelled"); }
  catch (e) { toast(e.message); }
};

/* auth/profile modal */
function openAuth(tab = "profile") {
  $("#authModal").classList.remove("hidden");
  switchTab(tab);
}
function switchTab(tab) {
  ["Profile", "Login", "Signup"].forEach((t) => {
    $("#tab" + t).classList.toggle("active", t.toLowerCase() === tab);
    $("#" + t.toLowerCase() + "Form").classList.toggle("hidden", t.toLowerCase() !== tab);
  });
  $("#authTitle").textContent = tab === "profile" ? "Your profile — diet, allergens, budget" : tab === "login" ? "Log in to Twiggy" : "Create your Twiggy account";
}
$("#tabProfile").onclick = () => switchTab("profile");
$("#tabLogin").onclick = () => switchTab("login");
$("#tabSignup").onclick = () => switchTab("signup");
$("#profileBtn").onclick = () => openAuth("profile");
$("#editProfileBtn2").onclick = () => openAuth("profile");
document.querySelectorAll("[data-close]").forEach((b) => (b.onclick = () => $("#" + b.dataset.close).classList.add("hidden")));
document.querySelectorAll(".modal").forEach((m) => m.addEventListener("click", (e) => { if (e.target === m) m.classList.add("hidden"); }));

$("#profileForm").onsubmit = async (e) => {
  e.preventDefault();
  const allergens = [...document.querySelectorAll("#allergenChips input:checked")].map((c) => c.value);
  user = (await api("/api/profile", {
    method: "PATCH",
    body: JSON.stringify({ name: $("#pName").value, city: $("#pCity").value, diet: $("#pDiet").value,
      budget: Number($("#pBudget").value || 500), address_line: $("#pAddress").value, allergens }),
  })).user;
  renderProfile(); loadRestaurants();
  $("#authModal").classList.add("hidden"); toast("Profile saved — guardrails updated everywhere");
};
$("#loginForm").onsubmit = async (e) => {
  e.preventDefault();
  const data = await api("/api/auth/login", { method: "POST", body: JSON.stringify({ email: $("#lEmail").value, password: $("#lPassword").value }) });
  token = data.token; localStorage.setItem("twiggy_token", token); user = data.user;
  renderProfile(); refreshCart(); refreshUsual(); loadRestaurants();
  $("#authModal").classList.add("hidden"); toast("Welcome back, " + user.name);
};
$("#signupForm").onsubmit = async (e) => {
  e.preventDefault();
  const data = await api("/api/auth/signup", {
    method: "POST",
    body: JSON.stringify({ name: $("#sName").value, email: $("#sEmail").value, password: $("#sPassword").value, city: $("#citySelect").value }),
  });
  token = data.token; localStorage.setItem("twiggy_token", token); user = data.user;
  renderProfile(); refreshCart(); refreshUsual();
  $("#authModal").classList.add("hidden"); switchTab("profile"); openAuth("profile");
  toast("Account created — now set your diet & allergens");
};

/* ---------- init ---------- */
(async function init() {
  $("#allergenChips").innerHTML = ALLERGENS.map((a) => `<label><input type="checkbox" value="${a}"> ${a}</label>`).join("");
  try {
    const cfg = await (await fetch("/api/config")).json();
    cfg.cuisines.forEach((c) => { const o = document.createElement("option"); o.value = c; o.textContent = c; $("#fCuisine").appendChild(o); });
    $("#mcpStatus").innerHTML = `<i></i> MCP <b>/mcp</b> live · agent: ${esc(cfg.agent_mode)}`;
  } catch {}
  await ensureSession();
  await Promise.all([refreshCart(), loadRestaurants(), refreshUsual(), refreshSuggestions(), refreshLatestOrder()]);
})();
