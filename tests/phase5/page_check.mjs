// Headless check of the TEMPORARY /test page's own JavaScript against the running Mimir server (Phase 5 live test).
//
// node tests/phase5/page_check.mjs --port 8780 --html <copy of GET /test> --out <json>
// The token is read from the MIMIR_TEST_TOKEN environment variable (never from the command line).
//
// It runs the page's <script> in a Node vm with a tiny stand-in for the DOM (no browser, no jsdom), with fetch()
// pointed at http://127.0.0.1:<port>. Then it clicks through the page like a person: the chat list loads, New chat,
// pick the character story and persona, Start, type a message, Send (the reply streams in), Regenerate, Stop.
// It records every path the page fetched, how the reply arrived (line by line or all at once) and the status texts.
// A real phone check is still needed: this does not test layout, touch or a real browser's fetch streaming.
import fs from "node:fs";
import vm from "node:vm";

const args = Object.fromEntries(process.argv.slice(2).reduce((acc, v, i, a) => {
  if (v.startsWith("--")) acc.push([v.slice(2), a[i + 1]]);
  return acc;
}, []));
const port = Number(args.port || 8780);
const token = process.env.MIMIR_TEST_TOKEN || "";
const html = fs.readFileSync(args.html, "utf8");
const result = { fetches: [], errors: [], steps: [], ok: false };
const t0 = Date.now();
const now = () => (Date.now() - t0) / 1000;
const step = (name, extra) => result.steps.push({ at: now(), name, ...(extra || {}) });

// ------------------------------------------------------------------ DOM stand-in
class ClassList {
  constructor() { this.s = new Set(); }
  add(c) { this.s.add(c); }
  remove(c) { this.s.delete(c); }
  contains(c) { return this.s.has(c); }
  toggle(c, force) {
    const on = force === undefined ? !this.s.has(c) : !!force;
    if (on) this.s.add(c); else this.s.delete(c);
    return on;
  }
}
class El {
  constructor(tag, id) {
    this.tagName = String(tag).toLowerCase(); this.id = id || ""; this.children = []; this.classList = new ClassList();
    this._text = ""; this._value = undefined; this.disabled = false; this.dataset = {}; this.listeners = {};
    this.parentNode = null;
  }
  set className(v) { this.classList = new ClassList(); String(v).split(/\s+/).filter(Boolean).forEach((c) => this.classList.add(c)); }
  get className() { return [...this.classList.s].join(" "); }
  set textContent(v) { this.children = []; this._text = String(v); }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  set innerHTML(v) { throw new Error("innerHTML used"); }
  get value() {
    if (this.tagName === "select") return this._value !== undefined ? this._value : (this.children[0] ? this.children[0].value : "");
    return this._value !== undefined ? this._value : "";
  }
  set value(v) { this._value = String(v); }
  appendChild(c) { c.parentNode = this; this.children.push(c); return c; }
  insertBefore(c, ref) {
    const i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(c); else this.children.splice(i, 0, c);
    c.parentNode = this; return c;
  }
  removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); return c; }
  get firstChild() { return this.children[0] || null; }
  addEventListener(n, f) { (this.listeners[n] = this.listeners[n] || []).push(f); }
  click() { if (this.disabled) throw new Error("clicked a disabled button: " + this.id); (this.listeners.click || []).forEach((f) => f({})); }
}
const tags = {};
for (const m of html.matchAll(/<(\w+)[^>]*\sid="([^"]+)"/g)) tags[m[2]] = m[1];
const byId = {};
const document = {
  getElementById(id) {
    if (!(id in tags)) return null;
    if (!byId[id]) {
      byId[id] = new El(tags[id], id);
      // the page's static HTML: hidden sections and the disabled Stop button
      const tagHtml = html.match(new RegExp(`<\\w+[^>]*\\sid="${id}"[^>]*>`))[0];
      const cls = tagHtml.match(/class="([^"]*)"/);
      if (cls) byId[id].className = cls[1];
      if (/\sdisabled[\s>]/.test(tagHtml)) byId[id].disabled = true;
    }
    return byId[id];
  },
  createElement(tag) { return new El(tag); },
  body: { scrollHeight: 0 },
};
const store = new Map([["mimir_test_token", token]]);
const window = {
  localStorage: {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  },
  crypto: globalThis.crypto, innerHeight: 800, scrollY: 0, scrollTo() {},
};
function pageFetch(path, opts) {
  result.fetches.push({ at: now(), method: (opts && opts.method) || "GET", path: String(path).replace(/\?.*$/, "") });
  if (String(path).indexOf("/v1/") !== 0) result.errors.push("fetched a non /v1/ path: " + path);
  return fetch(`http://127.0.0.1:${port}${path}`, opts);
}
const ctx = vm.createContext({
  window, document, fetch: pageFetch, TextDecoder, AbortController, setTimeout, clearTimeout, console,
});
process.on("unhandledRejection", (e) => result.errors.push("unhandled: " + (e && e.message ? e.message : String(e))));

const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const $ = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(pred, ms, what) {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (pred()) return true; await sleep(50); }
  throw new Error("timed out waiting for " + what);
}
const status = () => $("status").textContent;
const countBlocks = (node) => node.children.filter((c) => c.className.startsWith("blk")).length;

try {
  vm.runInContext(script, ctx, { filename: "test.html" });
  // 1. the token is already stored, so the page opens the chat list
  await until(() => !$("listView").classList.contains("hidden"), 5000, "the chat list");
  await until(() => status() !== "", 5000, "the status text");
  step("list", { status: status(), chats: $("chatList").children.length });

  // 2. New chat: stories and personas
  $("newChatBtn").click();
  await until(() => $("storySel").children.length > 0 && $("personaSel").children.length > 0, 10000, "the title lists");
  const stories = $("storySel").children.map((o) => o.value);
  step("new chat form", { stories, personas: $("personaSel").children.map((o) => o.value) });
  $("storySel").value = stories.includes("sty_jinyun01") ? "sty_jinyun01" : stories[0];
  $("personaSel").value = "ply_hyun0001";
  $("chatTitle").value = "page check";
  $("startBtn").click();
  await until(() => ctx.state.chatId && !$("chatView").classList.contains("hidden") && $("messages").children.length > 0, 10000, "the new chat");
  step("chat opened", { chat_id: ctx.state.chatId, messages: $("messages").children.length, title: $("title").textContent });

  // 3. Send: the reply streams into a live element
  $("input").value = "*I set down the water bucket* The well was frozen again, Master. I came as fast as I could.";
  $("sendBtn").click();
  await until(() => ctx.state.stream, 10000, "the stream to start");
  const live = ctx.state.stream.liveEl;
  const growth = [];
  let lastCount = 0;
  while (ctx.state.stream) {
    const n = countBlocks(live);
    if (n !== lastCount) { growth.push({ at: now(), blocks: n }); lastCount = n; }
    await sleep(25);
    if (now() > 240) throw new Error("the reply took too long");
  }
  growth.push({ at: now(), blocks: countBlocks(live), final: true });
  step("reply streamed", { growth, status: status(), stop_disabled: $("stopBtn").disabled });
  await sleep(1500);                               // finish() reloads the history
  const msgs = $("messages").children;
  step("history after reply", { messages: msgs.length, last_kind: msgs[msgs.length - 1].className,
                                 last_blocks: countBlocks(msgs[msgs.length - 1]) });

  // 4. Regenerate, then Stop after two lines
  $("regenBtn").click();
  await until(() => ctx.state.stream, 10000, "the regenerate stream");
  const live2 = ctx.state.stream.liveEl;
  await until(() => countBlocks(live2) >= 2 || !ctx.state.stream, 120000, "two lines of the new version");
  const before = countBlocks(live2);
  $("stopBtn").click();
  await until(() => !ctx.state.stream, 60000, "the stop to finish");
  step("regenerate + stop", { lines_before_stop: before, lines_shown: countBlocks(live2), status: status() });
  await sleep(1500);
  const msgs2 = $("messages").children;
  const lastTag = msgs2[msgs2.length - 1].children.filter((c) => c.className === "tag").map((c) => c.textContent);
  step("history after stop", { messages: msgs2.length, last_tags: lastTag });

  // 5. Back to the list: the new chat is there
  $("backBtn").click();
  await sleep(1500);
  step("back to list", { chats: $("chatList").children.length });
  result.ok = result.errors.length === 0;
} catch (e) {
  result.errors.push(String(e && e.stack ? e.stack : e));
}
result.non_v1_fetches = result.fetches.filter((f) => f.path.indexOf("/v1/") !== 0).length;
result.paths = [...new Set(result.fetches.map((f) => f.method + " " + f.path.replace(/\/\d+(?=\/|$)/g, "/{id}").replace(/s_[0-9a-f]{16}/, "{stream_id}")))].sort();
fs.writeFileSync(args.out, JSON.stringify(result, null, 2));
console.log(JSON.stringify({ ok: result.ok, errors: result.errors, steps: result.steps.map((s) => s.name) }));
process.exit(0);
