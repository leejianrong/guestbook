"use strict";

const $ = (id) => document.getElementById(id);
const form = $("sign");
const fields = { name: $("name"), message: $("message"), code: $("code") };
const MAX = { name: 40, message: 500 };

// Name and message survive a reload. The invite code is never stored.
const DRAFT = "guestbook-draft";
let draft = {};
try { draft = JSON.parse(sessionStorage.getItem(DRAFT)) || {}; } catch { /* storage is off */ }
fields.name.value = draft.name || "";
fields.message.value = draft.message || "";

function saveDraft() {
  draft.name = fields.name.value;
  draft.message = fields.message.value;
  try { sessionStorage.setItem(DRAFT, JSON.stringify(draft)); } catch { /* storage is off */ }
}

// The same words keep the same id, so sending them again cannot post them twice.
// (crypto.randomUUID is missing on plain http.)
function requestId(name, message) {
  const words = JSON.stringify([name, message]);
  if (draft.words !== words) {
    draft.words = words;
    draft.id = Array.from(crypto.getRandomValues(new Uint8Array(16)),
      (byte) => byte.toString(16).padStart(2, "0")).join("");
  }
  saveDraft();
  return draft.id;
}

function count() {
  const over = [...fields.message.value.trim()].length;
  $("count").hidden = over < MAX.message - 100;
  $("count").textContent = `${over} / ${MAX.message}`;
  $("count").classList.toggle("over", over > MAX.message);
}

form.addEventListener("input", () => { saveDraft(); count(); $("status").textContent = ""; });

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const send = $("send");
  if (send.disabled) return;
  const sent = { name: fields.name.value, message: fields.message.value, invite_code: fields.code.value };
  sent.request_id = requestId(sent.name, sent.message);
  send.disabled = true;
  send.textContent = "Signing…";
  $("status").textContent = "";
  let text = "Couldn't confirm that. Your words are still here. Press Sign again: it won't post twice.";
  try {
    const response = await fetch("/api/messages", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sent),
      signal: AbortSignal.timeout(10000),
    });
    if (response.status === 201) {
      // Anything typed while it was sending stays.
      if (fields.message.value === sent.message) fields.message.value = "";
      delete draft.words;
      saveDraft();
      count();
      text = "Signed. Thank you.";
      poll();
    } else if (response.status < 500) {
      text = (await response.json()).detail || text;
    }
  } catch { /* offline, timed out, or an answer that is not ours: keep the default text */ }
  $("status").textContent = text;
  send.disabled = false;
  send.textContent = "Sign the book";
});

const day = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });
const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
let newestSeen = null;

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text; // text only: a message is never read as HTML
  if (className) node.className = className;
  return node;
}

function render(messages) {
  $("entries").replaceChildren(...messages.map((m) => {
    const when = new Date(m.created_at);
    const time = element("time", "");
    time.dateTime = m.created_at;
    time.append(element("span", day.format(when)), element("span", clock.format(when)));
    const words = element("div", "");
    words.append(element("p", m.message), element("p", m.name, "by"));
    const item = element("li", "", newestSeen !== null && m.id > newestSeen ? "new" : "");
    item.append(time, words);
    return item;
  }));
  $("empty").hidden = messages.length > 0;
  newestSeen = messages.length ? messages[0].id : 0;
}

// Ask for news every few seconds, only while the page is in view. An unchanged list costs a 304.
let etag = null;
let timer = null;
let polling = false;
let again = false;

async function poll() {
  clearTimeout(timer);
  if (polling) { again = true; return; }
  polling = true;
  let failed = false;
  try {
    const response = await fetch("/api/messages", {
      cache: "no-store",
      headers: etag ? { "If-None-Match": etag } : {},
      signal: AbortSignal.timeout(10000),
    });
    if (response.status === 200) {
      const body = await response.json();
      form.hidden = !body.posting_enabled;
      $("closed").hidden = body.posting_enabled;
      render(body.messages);
      etag = response.headers.get("ETag");
    } else if (response.status !== 304) {
      throw new Error(response.status);
    }
    const [version, pod, node] = ["Version", "Pod", "Node"].map(
      (key) => response.headers.get(`X-Guestbook-${key}`));
    $("replica").textContent = `Version ${version} · pod ${pod} · node ${node}`;
  } catch {
    failed = true;
  }
  $("offline").hidden = !failed;
  polling = false;
  if (again) { again = false; poll(); return; }
  clearTimeout(timer);
  if (!document.hidden) timer = setTimeout(poll, (failed ? 10000 : 4000) + Math.random() * 1000);
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) clearTimeout(timer);
  else poll();
});

count();
poll();
