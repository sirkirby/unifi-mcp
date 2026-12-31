// The control page. Everything a device or person named is put on the screen as text, never as markup.

import { BOTS } from "./bots.js";
import { EDITION } from "./edition.js";

// At home this page is all there is at its address. The relay serves it for each home under a name of its own.
const AWAY = location.pathname.startsWith("/manage/");
const HOME = AWAY ? location.pathname.slice("/manage/".length) : "";
const SESSION = `session${HOME}`;
// What this page needs a home to know. The relay can bring a page that is newer than the home.
const API = 1;
const NEW_DEVICE = /^#add=([\w-]+)$/;
const LEVELS = { off: ["Off", 0], look: ["Look", 1], change: ["Change", 2], disrupt: ["Disrupt", 3], doors: ["Disrupt, and doors", 3] };
const STATES = {
  connected: ["Connected", "good"], connecting: ["Connecting", ""], starting: ["Starting", ""], waiting: ["Not finished yet", ""],
  offline: ["Relay not reached", "bad"], refused: ["Relay refuses this home", "bad"], error: ["Not working", "bad"], stopped: ["Stopped", "bad"],
};

// The vaults a home can read, by the name it has for each.
const VAULTS = {
  op: {
    name: "1Password",
    make: "On 1password.com, open Developer > Directory > Other > Create a Service Account. Make it just for this home, and let it only read one vault that holds nothing else. Keep a copy of the token in 1Password.",
    rotate: "In 1Password, open Developer > Service accounts, choose the account and then Rotate Token. Let the old token work for another hour, so your home is never without one.",
  },
};

const screen = document.getElementById("page");
const dialog = document.getElementById("dialog");

let data = null; // the settings as the home has them
let edits = {}; // app name -> the level chosen here and not saved yet
let status = null;
let elsewhere = false; // the settings changed while there were edits here
let timer = 0;
let turn = 0; // which look at the home is the newest; what an older one brings no longer counts
let asked = 0; // which question the dialog shows
let saving = false; // what the dialog sent can no longer be stopped
let stopFirst = null; // the form of a dialog that Escape sends, because something has to be stopped before it closes
let opener = null; // the button that opened the dialog
let watching = null; // what an open dialog does with each new look at the home
let question = null; // what a passkey signs next, asked early: a phone shows its passkeys only right after a tap
let bots = null; // the bots and keys that reach this home, as the relay has them, or the problem with asking
let botTurn = 0; // as turn, for those
let botLooks = 0; // how many of those looks are under way
let settingUp = false; // from the first look at a home that is not linked until the person goes on

// -- small helpers -----------------------------------------------------------

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (typeof value === "boolean") node.toggleAttribute(name, value);
    else if (value !== undefined) node.setAttribute(name, value);
  }
  node.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

/** *more* can name it for someone who does not see what it stands next to, and give the id that keeps its focus. */
const button = (text, onclick, kind = "", more = {}) => el("button", { type: "button", class: `btn ${kind}`, onclick, ...more }, text);
const paragraphs = (texts, kind = "soft") => texts.map((text) => el("p", { class: kind }, text));
const brand = () => el("div", { class: "brand" }, el("img", { src: "icon.svg", alt: "" }), "UniFi MCP home");
const heading = (text) => el("h1", { tabindex: "-1" }, text);
const sentence = (words) => words.charAt(0).toUpperCase() + words.slice(1);
const list = (words) => (words.length > 1 ? `${words.slice(0, -1).join(", ")} and ${words.at(-1)}` : words.join(""));
const day = (time) => new Date(time).toLocaleDateString([], { dateStyle: "medium" });
const pretty = (fingerprint) => fingerprint.toUpperCase().match(/../g)?.join(":") ?? "";

function meter(level) {
  const [word, bars] = LEVELS[level];
  return el("span", { class: `lv l${bars}` }, el("i", { "aria-hidden": "true" }, el("b"), el("b"), el("b")), word);
}

// -- talking to the home -----------------------------------------------------

class Problem extends Error {
  constructor(kind, message, seconds = 0) {
    super(message);
    this.kind = kind;
    this.seconds = seconds;
  }
}

async function post(path, body = {}) {
  let answer, said;
  try {
    answer = await fetch(AWAY ? location.pathname + path : path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Session": sessionStorage.getItem(SESSION) ?? "" },
      body: JSON.stringify(body),
      credentials: "omit",
      redirect: "error",
    });
    said = await answer.json();
  } catch {
    throw new Problem("unreachable", AWAY ? "There was no answer. Check this device's internet connection, then try again."
      : "Your home device did not answer. Check that it is on and that you are on your home network.");
  }
  if (answer.ok) return said;
  if (said.error === "signed_out") signedOut(said.message);
  throw new Problem(said.error, said.message, said.seconds);
}

const call = (name, input) => post(`/call/${name}`, input);

const unsaved = () => Object.keys(edits).length > 0;

/** Show these settings. Of the choices not saved yet, those that still change something stay. */
function take(settings) {
  data = settings;
  edits = Object.fromEntries(data.apps.filter((app) => app.limit && app.name in edits && edits[app.name] !== levelOf(app)).map((app) => [app.name, edits[app.name]]));
  elsewhere = false;
}

const load = async () => {
  take(await call("settings"));
  if (!data.relay) settingUp = true;
};

/** Look what the home is doing, now and then again after a while. */
async function follow() {
  clearTimeout(timer);
  if (!sessionStorage.getItem(SESSION)) return;
  const mine = ++turn;
  if (!document.hidden) {
    const before = JSON.stringify([status, elsewhere, data]);
    try {
      const now = await call("status_now");
      if (mine !== turn) return;
      status = now;
      if (data && status.base === data.base) elsewhere = false;
      else if (data) {
        const settings = await call("settings");
        if (mine !== turn) return;
        // Asked only now: a choice may have been made, or a question opened, while this was on its way.
        if (unsaved() || dialog.open) elsewhere = true;
        else take(settings);
      }
    } catch (problem) {
      if (problem.kind === "signed_out" || mine !== turn) return;
      if (problem.kind === "unreachable") status = { state: "stopped", detail: "your home device does not answer" };
    }
    if (JSON.stringify([status, elsewhere, data]) !== before) draw();
    if (watching) watching();
    // The relay can take longer than the time between two looks, and a new one would make its answer count for nothing.
    else if (!botLooks) lookAtBots();
  }
  const settled = !watching && status?.away?.state !== "connecting" && status && status.running === status.base && ["connected", "refused", "error", "offline", "waiting"].includes(status.state);
  timer = setTimeout(follow, settled ? 15000 : 2000);
}

/** After a save: close the dialog and show what the home has now. */
async function saved(answer) {
  turn += 1;
  bots = null;
  if (answer.base !== data.base && data.relay) status = { state: "starting", detail: "your servers are starting again" };
  // What is asked from here on is about the settings this made.
  data.base = answer.base;
  dialog.close();
  try {
    await load();
  } catch (problem) {
    if (problem.kind === "signed_out") return;
    data.base = null; // so the next look reads them again
  }
  draw();
  follow();
}

// -- signing in --------------------------------------------------------------

function signedOut(message = "", off = false) {
  clearTimeout(timer);
  turn += 1;
  sessionStorage.removeItem(SESSION);
  stopFirst = null;
  botTurn += 1;
  [data, edits, status, elsewhere, saving, settingUp, bots] = [null, {}, null, false, false, false, null];
  if (dialog.open) dialog.close();
  if (AWAY && off) drawTrouble({ message: "Access from away is off now. You can turn it on again on the page at home." });
  else if (AWAY) knock(message);
  else drawDoor(message);
}

/** Whoever opens a new home first chooses its password. Until that is known, nothing is asked. */
async function knock(message = "") {
  try {
    const { way, api, nonce } = await post("/way-in");
    // Never ask for a password here: whoever stands in for this home at the relay could have it, and use it at home.
    if (AWAY && way !== "passkey") throw new Problem("failed", "Your home gave an answer this page does not expect. If this doesn't go away, look at the page at home.");
    if (AWAY) {
      if (!(api >= API)) throw new Problem("old", "This page is newer than your home. Update the container on your home device, then reload the page.");
      question = { nonce, asked: Date.now() };
      drawPasskey(message);
    } else if (way === "password") drawDoor();
    else if (way === "first") drawFirst();
    else drawInTerminal();
  } catch (problem) {
    drawTrouble(problem, el("div", { class: "acts gap" }, button("Try again", () => knock())));
  }
}

function drawTrouble(problem, ...content) {
  screen.replaceChildren(el("main", { class: "wrap" }, brand(), el("p", { class: "note bad", role: "alert" }, problem.message), content));
}

const startAgain = (why) => [
  el("p", {}, `${why} Start again with nothing. On the home device, run these, then the install command:`),
  ["docker rm -f unifi-mcp", "docker volume rm unifi-mcp"].map((command) => el("p", {}, el("code", {}, command)))];

/** A home that holds logins already is not for whoever opens its page first. */
function drawInTerminal() {
  screen.replaceChildren(el("main", { class: "wrap door" }, brand(), el("h1", {}, "Choose a password"),
    el("p", { class: "soft gap" }, "This home is set up already, and its page has no password yet. To choose one, run this on the home device:"),
    el("p", { class: "gap" }, el("code", {}, "docker exec -it unifi-mcp page")), button("Then go on", () => knock(), "main")));
}

function drawFirst() {
  const wrong = el("p", { class: "wrong", role: "alert" });
  const go = el("button", { class: "btn main" }, "Go on");
  const form = el("form", {
    onsubmit: async (event) => {
      event.preventDefault();
      if (go.disabled) return;
      const { password, again } = form.elements;
      wrong.textContent = password.value === again.value ? "" : "Those two are not the same.";
      if (wrong.textContent) return again.select();
      go.disabled = true;
      try {
        const answer = await post("/first-password", { password: password.value });
        sessionStorage.setItem(SESSION, answer.session);
        await open();
      } catch (problem) {
        wrong.textContent = problem.message;
        go.disabled = false;
        go.focus();
      }
    },
  }, secret("Password", { name: "password", minlength: "12" }), secret("The same password again", { name: "again" }),
  el("p", { class: "soft small gap" }, "At least 12 characters. Save it in your password manager."), wrong, go);
  screen.replaceChildren(el("main", { class: "wrap door" }, brand(), el("h1", {}, "Set up your home"),
    el("p", { class: "soft gap" }, "First, choose a password for this page. It keeps others on your network from changing what your bots may do."), form));
  form.querySelector("input").focus();
}

function drawDoor(message = "", withCode = false) {
  const input = el("input", withCode
    ? { name: "code", autocomplete: "one-time-code", autocapitalize: "off", spellcheck: "false", required: true }
    : { name: "password", type: "password", autocomplete: "current-password", required: true });
  const wrong = el("p", { class: "wrong", role: "alert" }, message);
  const go = el("button", { class: "btn main" }, "Sign in");
  const form = el("form", {
    onsubmit: async (event) => {
      event.preventDefault();
      go.disabled = true;
      wrong.textContent = "";
      try {
        const answer = await post(withCode ? "/sign-in-with-code" : "/sign-in", { [input.name]: input.value });
        sessionStorage.setItem(SESSION, answer.session);
        await open();
      } catch (problem) {
        wrong.textContent = problem.message;
        go.disabled = false;
        input.select();
      }
    },
  }, el("label", { class: "field" }, withCode ? "One-time code" : "Password", input), wrong, go);
  screen.replaceChildren(el("main", { class: "wrap door" }, brand(), el("h1", {}, "Sign in"),
    el("p", { class: "soft gap" }, withCode ? "On the home device, run this and choose the one-time code:" : "See and change what your bots may do."),
    withCode && el("p", {}, el("code", {}, "docker exec -it unifi-mcp page")),
    form,
    el("p", { class: "gap" }, el("button", { type: "button", class: "link", onclick: () => drawDoor("", !withCode) }, withCode ? "Use the password" : "Use a one-time code")),
    el("details", { class: "soft small gap" }, el("summary", {}, "Never chose a password?"),
      startAgain("Then someone else opened this page first, and may have changed things here."))));
  input.focus();
}

// -- signing in from away, with a passkey --------------------------------------

const toBytes = (text) => Uint8Array.from(atob(text.replaceAll("-", "+").replaceAll("_", "/")), (char) => char.charCodeAt(0));
const toText = (buffer) => btoa(String.fromCharCode(...new Uint8Array(buffer))).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");

/**
 * Whose passkey it is: this home, then something random. A password manager keeps one passkey for each of these, so with
 * the home alone a second device that shares it would throw away the first one's.
 */
const newUser = () => Uint8Array.from([...HOME.replaceAll("-", "").match(/../g).map((pair) => parseInt(pair, 16)), ...crypto.getRandomValues(new Uint8Array(16))]);
const homeOf = (user) => Array.from(new Uint8Array(user ?? []).slice(0, 16), (byte) => byte.toString(16).padStart(2, "0")).join("");

/** What this device signs. It names the home in this page's address, so another home cannot use it. */
const challenge = (purpose, nonce) => crypto.subtle.digest("SHA-256", new TextEncoder().encode(`unifi-mcp-home|${purpose}|${HOME}|${nonce}`));

const signed = ({ id, type, response }, ...parts) => ({ id, rawId: id, type, clientExtensionResults: {},
  response: Object.fromEntries(["clientDataJSON", ...parts].map((part) => [part, toText(response[part])])) });

/** Ask this device for a passkey. What it says when that fails is made for programmers. */
async function passkey(asking) {
  try {
    return await asking();
  } catch (error) {
    if (error instanceof Problem) throw error;
    if (error.name === "InvalidStateError") throw new Problem("known", "This device can open this home already, with the passkey it has or shares with your other devices. Sign in with that.");
    throw new Problem("passkey", error.name === "NotAllowedError" ? "No passkey was used. Try again when you are ready." : "This browser could not use a passkey here. Try another one.");
  }
}

/** A page of its own before someone is signed in: a heading, what it is about, one form, and what went wrong. */
function drawForm(title, content, action, act, after = [], message = "") {
  const wrong = el("p", { class: "wrong", role: "alert" }, message);
  const go = el("button", { class: "btn main" }, action);
  const form = el("form", {
    onsubmit: async (event) => {
      event.preventDefault();
      if (go.disabled) return;
      go.disabled = true;
      wrong.textContent = "";
      try {
        await act(form);
      } catch (problem) {
        wrong.textContent = problem instanceof Problem ? problem.message : "Something went wrong on this page. Reload it.";
        go.disabled = false;
        go.focus();
      }
    },
  }, content, wrong, go);
  screen.replaceChildren(el("main", { class: "wrap door" }, brand(), el("h1", {}, title), form, after));
  (form.querySelector("input") ?? go).focus();
}

const howToAdd = () => el("p", { class: "soft small gap" }, "Is this device new here? On a device that can open your home's page, go to Sign-in there and choose Add a device.");

function drawNoPasskeys() {
  screen.replaceChildren(el("main", { class: "wrap door" }, brand(), el("h1", {}, "Open this in your browser"),
    el("p", { class: "soft gap" }, "This app can't use passkeys. Open this address in Safari, Chrome, Edge or Firefox instead:"), el("p", { class: "gap" }, el("code", {}, location.href))));
}

function drawPasskey(message = "") {
  if (!window.PublicKeyCredential) return drawNoPasskeys();
  drawForm("Sign in", el("p", { class: "soft gap" }, "See and change what your bots may do at home."), "Sign in with your passkey", async () => {
    if (!question || Date.now() - question.asked > 8 * 60 * 1000) question = { nonce: (await post("/way-in")).nonce, asked: Date.now() };
    const { nonce } = question;
    const used = await passkey(async () => navigator.credentials.get({ publicKey: { challenge: await challenge("sign-in", nonce), userVerification: "required" } }));
    question = null; // it can be used once
    const answer = await post("/sign-in", { nonce, answer: signed(used, "authenticatorData", "signature") });
    sessionStorage.setItem(SESSION, answer.session);
    await open();
  }, howToAdd(), message);
}

/** The relay's own address, for whoever did not keep the one of their home. The passkey says which home it opens. */
function drawWhichHome() {
  if (!window.PublicKeyCredential) return drawNoPasskeys();
  drawForm("Find your home", el("p", { class: "soft gap" }, "Your passkey knows which home it opens. Keep the address you get to, and you can skip this."), "Use your passkey", async () => {
    const { response } = await passkey(() => navigator.credentials.get({ publicKey: { challenge: crypto.getRandomValues(new Uint8Array(32)), userVerification: "required" } }));
    const hex = homeOf(response.userHandle);
    if (hex.length !== 32) throw new Problem("passkey", "That passkey does not open a home.");
    location.assign(`/manage/${hex.replace(/^(.{8})(.{4})(.{4})(.{4})/, "$1-$2-$3-$4-")}`);
  }, howToAdd());
}

function thisDevice() {
  const { userAgent, maxTouchPoints } = navigator;
  const names = [["iPhone", "iPhone"], ["iPad", "iPad"], ["Android", "Android"], ["CrOS", "Chromebook"], ["Macintosh", maxTouchPoints > 1 ? "iPad" : "Mac"], ["Windows", "Windows computer"], ["Linux", "Linux computer"]];
  return names.find(([part]) => userAgent.includes(part))?.[1] ?? "";
}

/**
 * Someone opened the link that adds a device. The link is tried again right before a passkey is made: it may have been
 * used meanwhile, in another tab or by a try whose answer was lost, and then the new passkey would open nothing.
 */
async function drawNewDevice(code) {
  if (!window.PublicKeyCredential) return drawNoPasskeys();
  history.replaceState(null, "", location.pathname);
  const signIn = el("p", { class: "gap" }, el("button", { type: "button", class: "link", onclick: () => knock() }, "Sign in with a passkey you have"));
  // The same for every try here: when one was made but not saved, the next takes its place.
  const user = newUser();
  let name, ready = null;
  try {
    ({ name } = await post("/device", { code }));
  } catch (problem) {
    return drawTrouble(problem, signIn);
  }
  drawForm("Add this device", [
    el("p", { class: "soft gap" }, "It can then open the page of ", el("strong", {}, name), " from anywhere, with your face, your fingerprint or the code you unlock it with."),
    field("What to call this device", { name: "name", value: thisDevice(), maxlength: "60" })], "Make a passkey", async (form) => {
    // Safari wants a passkey made right after a tap. When the answer took too long for that, the next tap has it ready,
    // and the link is tried again while the browser asks: if it is used by then, the browser stops asking.
    const [stop, asking] = [new AbortController(), post("/device", { code })];
    let wrong;
    asking.catch((problem) => { wrong = problem; ready = null; stop.abort(); });
    const start = ready && Date.now() - ready.asked < 60 * 1000 ? ready.start : await asking;
    ready = { start, asked: Date.now() };
    // What a password manager lists it as. Some cut off a long one, so what tells it from the others is first.
    const label = [form.elements.name.value.trim(), start.name].filter(Boolean).join(" - ");
    const made = await passkey(async () => navigator.credentials.create({ signal: stop.signal, publicKey: {
      challenge: await challenge("add", start.nonce),
      rp: { name: "UniFi MCP home" },
      user: { id: user, name: label, displayName: label },
      pubKeyCredParams: [-7, -257, -8].map((alg) => ({ type: "public-key", alg })),
      authenticatorSelection: { residentKey: "required", requireResidentKey: true, userVerification: "required" },
      excludeCredentials: start.known.map((id) => ({ type: "public-key", id: toBytes(id) })),
    } })).catch((problem) => { throw wrong ?? problem; });
    ready = null;
    const answer = await post("/add-device", { code, name: form.elements.name.value, nonce: start.nonce, answer: signed(made, "attestationObject") });
    sessionStorage.setItem(SESSION, answer.session);
    await open();
  }, signIn);
}

// -- the page once someone is signed in ----------------------------------------

async function open() {
  try {
    await load();
  } catch (problem) {
    if (problem.kind === "signed_out") return;
    drawTrouble(problem, el("div", { class: "acts gap" }, button("Try again", open), button("Sign out", signOut)),
      // The one thing the home itself says no to here: its own settings.
      problem.kind === "problem" && el("div", { class: "soft gap" }, startAgain("If this doesn't go away, the settings saved on the home device can't be used. Starting again deletes them, with the logins and keys in them.")));
    return;
  }
  draw();
  follow();
}

async function signOut() {
  await post("/sign-out").catch(() => {});
  signedOut();
}

// The address names the page, so it is looked up in a Map: an object would also answer to names like "constructor".
const VIEWS = new Map([
  ["setup", { title: "Set up", content: drawSetup }],
  ["permissions", { title: "Permissions", content: drawPermissions }],
  ["connections", { title: "Connections", content: drawConnections }],
  ["consoles", { title: "Consoles", content: drawConsoles }],
  ["relay", { title: "Relay", content: drawRelay }],
  ["signin", { title: "Sign-in", content: drawSignIn }],
]);
function view() {
  const name = location.hash.slice(1);
  if (settingUp && !VIEWS.has(name)) return "setup";
  return VIEWS.has(name) && (name !== "setup" || settingUp) ? name : "permissions";
}
const levelOf = (app) => (app.doors ? "doors" : app.limit);

// These stay in the page and only change: a screen reader tells what changes in a status, not that there is a new one.
const live = el("span", { role: "status" });
const count = el("strong", { role: "status" });
const nav = [...VIEWS].map(([name, { title }]) => el("a", { href: `#${name}`, id: `nav-${name}` }, title));
const header = el("header", {}, el("div", { class: "wrap" }, brand(), live, el("nav", { "aria-label": "Pages" }, nav)));
const main = el("main", { class: "wrap" });
const bar = el("div", { id: "bar" }, el("div", { class: "wrap" }, count,
  el("div", { class: "acts" }, button("Undo all", () => { edits = {}; draw(); }), button("Review changes", review, "main", { id: "review" }))));

function say(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function draw() {
  if (!data) return;
  const focused = document.activeElement;
  const now = view();
  const [word, kind] = STATES[status?.state] ?? ["Checking", ""];
  if (!main.isConnected) screen.replaceChildren(header, main, bar);
  live.className = `live ${kind}`;
  say(live, word);
  nav[0].hidden = !settingUp;
  for (const link of nav) {
    if (link.id === `nav-${now}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  main.replaceChildren(...[
    elsewhere && el("div", { class: "note first bad", role: "alert" }, el("p", {}, "These settings were changed somewhere else in the meantime."),
      el("div", { class: "acts gap" }, button("Show them, and drop my changes", showThem, "", { id: "show-them" }))),
    status?.detail && kind === "bad" && el("p", { class: "note first bad" }, `${word}: ${status.detail}.`),
    ...(status?.logins ?? []).map((text) => el("p", { class: "note first" }, text)),
    ...VIEWS.get(now).content()].filter(Boolean));
  const changes = Object.keys(edits).length;
  bar.hidden = !changes || now !== "permissions";
  say(count, changes === 1 ? "1 change not saved yet" : `${changes} changes not saved yet`);
  if (!dialog.open && focused !== document.body) focusOn(focused?.id);
}

/** Put the focus where it was, or on the heading when that is gone. The page stays where the person is reading. */
function focusOn(id) {
  const node = id && document.getElementById(id);
  if (node) node.focus({ preventScroll: true });
  if (!node || document.activeElement !== node) main.querySelector("h1")?.focus({ preventScroll: true });
}

async function showThem() {
  try {
    const settings = await call("settings");
    edits = {};
    take(settings);
  } catch (problem) {
    if (problem.kind === "signed_out") return;
  }
  draw();
}

/** Setting up is the same pages and questions as later, in the order they are needed. */
function drawSetup() {
  const [consoles, used] = [data.consoles, data.apps.filter((app) => app.limit !== null)];
  const linked = Boolean(data.relay);
  const step = (number, title, done, ready, ...content) => el("section", { class: `box step${done ? " done" : ready ? "" : " later"}` },
    el("h2", {}, el("span", { class: "number", "aria-hidden": "true" }, done ? "✓" : `${number}`), title, done && el("span", { class: "unseen" }, " (done)")), el("div", {}, ready && content));
  return [
    el("div", { class: "top" }, el("div", {}, heading("Set up your home"), el("p", {}, "Three steps, and your bots can see your UniFi home. You can change everything later on these pages."))),
    step(1, "Your UniFi console", consoles.length > 0, true,
      consoles.length ? el("ul", {}, consoles.map((console) => el("li", {}, el("strong", {}, console.name), `, for ${list(console.apps.map((app) => app.title))}`)))
        : [el("p", { class: "soft" }, "The gateway, recorder or NAS that runs your UniFi apps. Make a local account for your bots first: in UniFi, open Settings > Admins & Users > Create New, then Restrict to Local Access Only. If your bots will only look, give it the View Only role.")],
      el("div", { class: "acts gap" }, button(consoles.length ? "Add another console" : "Add your console", () => askForConsole(), consoles.length ? "" : "main", { id: "setup-console" }))),
    step(2, "What bots may do", consoles.length > 0, consoles.length > 0,
      el("ul", {}, used.map((app) => el("li", {}, el("strong", {}, `${app.title}: `), whatTheyCan(app, levelOf(app))))),
      el("p", { class: "soft gap" }, "An app starts with bots only looking. API keys are optional, and add a few things in some apps."),
      el("div", { class: "acts gap" }, link("Change what bots may do", "permissions"), link("Add API keys", "consoles"))),
    step(3, "Your relay", linked, consoles.length > 0,
      linked ? [el("p", {}, `This home is linked to ${data.relay.address} as "${data.relay.location}".`), el("p", { class: "gap" }, howItGoes()),
        el("div", { class: "acts gap" }, button("Done", () => { settingUp = false; location.hash = "permissions"; draw(); }, "main", { id: "setup-done" }))]
        : [el("p", { class: "soft" }, "Your bots reach this home through your own relay. On your computer, run ", el("code", {}, "npx unifi-mcp-worker connect"), ". It shows one line with your home code."),
          relayButtons("main")]),
  ];
}

const link = (text, name) => el("a", { class: "btn", href: `#${name}` }, text);

function howItGoes() {
  const now = status?.running === data.base ? status.state : "starting";
  if (now === "connected") return el("strong", {}, "Connected. Go back to your computer to confirm it and add your bot.");
  if (now === "starting" || now === "connecting") return "Starting your servers. This can take a minute.";
  return `Not connected yet: ${status.detail || status.state}.`;
}

function relayButtons(kind = "") {
  return el("div", { class: "acts gap" },
    data.unfinished_link && button("Carry on with the last code", () => linkRelay(true), kind, { id: "relay-carry-on" }),
    button(data.relay ? "Link again" : "Enter your home code", () => linkRelay(false), data.unfinished_link ? "" : kind, { id: "relay-link" }));
}

function drawRelay() {
  return [
    el("div", { class: "top" }, el("div", {}, heading("Your relay"), el("p", {}, "Your bots reach this home through your own relay, in your Cloudflare account. This home calls out to it, so nothing has to be opened in your router."))),
    el("section", { class: "box" },
      data.relay ? el("div", { class: "rows" },
        el("div", {}, el("span", {}, "Relay"), el("span", {}, el("code", {}, data.relay.address))), el("div", {}, el("span", {}, "This home is called"), el("span", {}, data.relay.location)),
        el("div", {}, el("span", {}, "This page, from away"), el("span", { class: "soft" }, howAway()), link(status?.away ? "See devices" : "Set it up", "signin")))
        : el("p", {}, "This home is not linked yet."),
      data.consoles.length ? relayButtons() : el("p", { class: "soft gap" }, "Add your console first.")),
    data.relay && el("p", { class: "note" }, el("strong", {}, "To add a bot, or change what one may do, "), "go to ", el("a", { href: "#connections" }, "Connections"), "."),
  ];
}

function linkRelay(carryOn) {
  const again = data.relay && [el("p", { class: "warn" }, "The link it has now ends as soon as the new one works."),
    AWAY && el("p", { class: "warn" }, "This page is closed to you after that, until you confirm this home on your computer. With another relay, it stays closed until you turn it on again at home.")];
  const content = carryOn ? el("p", {}, "The last code may have been used, with only the answer lost. This tries the same one again.")
    : [el("p", { class: "soft" }, "Paste the whole line that ", el("code", {}, "npx unifi-mcp-worker connect"), " shows on your computer. A code works once, for an hour."),
      field("Home code", { name: "code", placeholder: "your-relay.workers.dev/#HOME-…" })];
  ask(carryOn ? "Carry on with the last code?" : "Link this home to your relay", [again, content], "Link this home", async (form, base) => {
    try {
      const answer = await call("link_relay", { base, code: carryOn ? "" : form.elements.code.value });
      return () => {
        status = { state: "starting", detail: "your servers are starting" };
        return saved(answer);
      };
    } catch (problem) {
      // The code may be waiting to be carried on with now.
      if (problem.kind === "problem") call("settings").then((now) => { if (data && now.base === data.base) data.unfinished_link = now.unfinished_link; }, () => {});
      throw problem;
    }
  }, { saves: true });
}

function drawPermissions() {
  const rows = data.apps.map((app) => {
    const level = edits[app.name] ?? levelOf(app);
    const choices = ["off", ...app.levels, ...(app.name === "access" ? ["doors"] : [])];
    const choose = app.limit === null ? el("span", { class: "soft" }, "Not on your consoles") : el("select", {
      id: `level-${app.name}`, "aria-label": `What bots may do in ${app.title}`,
      onchange: (event) => {
        if (event.target.value === levelOf(app)) delete edits[app.name];
        else edits[app.name] = event.target.value;
        draw();
      },
    }, choices.map((name) => el("option", { value: name, selected: name === level }, LEVELS[name][0])));
    return el("tr", { class: app.name in edits ? "touched" : "" },
      el("th", { class: "app", scope: "row" }, el("strong", {}, app.title), el("span", {}, sentence(app.about)), app.consoles.length > 1 && el("span", {}, `On ${list(app.consoles)}`)),
      el("td", { class: "home" }, choose),
      el("td", {}, app.limit !== null && [meter(level), el("p", {}, whatTheyCan(app, level))]));
  });
  return [
    el("div", { class: "top" }, el("div", {}, heading("What bots may do"), el("p", {}, "This is the most any bot or app can do in your home. Each one also has its own level on your relay, and never goes past what you allow here."))),
    data.consoles.length ? el("div", { class: "grid" }, el("table", {}, el("thead", {}, el("tr", {}, el("th", { class: "app", scope: "col" }, "UniFi app"), el("th", { class: "home", scope: "col" }, "Your home allows"), el("th", { scope: "col" }, "What that means"))), el("tbody", {}, rows))) : el("p", { class: "note first" }, "Add your console first. Then you can choose for each app it runs."),
    el("div", { class: "key" },
      el("div", {}, meter("look"), el("p", {}, "Sees things and changes nothing.")),
      el("div", {}, meter("change"), el("p", {}, "Also makes everyday changes that lock nobody out, like renaming a device or turning on a light.")),
      el("div", {}, meter("disrupt"), el("p", {}, "Also does things you'd be upset to find done without asking: cutting devices off, lowering protection, or deleting."))),
    data.relay && el("p", { class: "note" }, el("strong", {}, "To change what one bot may do, "), "go to ", el("a", { href: "#connections" }, "Connections"), "."),
  ];
}

function whatTheyCan(app, level) {
  if (level === "off") return "Bots don't see this app. Its login and key stay saved.";
  if (level === "look") return "Bots can only look.";
  if (level === "change") return `For example, bots can also ${app.changes}.`;
  const doors = level === "doors" ? ", and lock and unlock doors" : app.name === "access" ? ". They can't unlock doors" : "";
  return `For example, bots can also ${[app.changes, app.disrupts].filter(Boolean).join(", ")}${doors}.`;
}

// -- the bots and keys that reach this home ----------------------------------

/** Ask the relay what reaches this home, while that is on the screen. */
async function lookAtBots() {
  if (!data?.relay || view() !== "connections") return;
  const mine = ++botTurn;
  let now;
  botLooks += 1;
  try {
    now = await call("connections");
  } catch (problem) {
    if (problem.kind === "signed_out") return;
    // A home from before this page does not know the question.
    now = { problem: problem.kind === "bad_request" ? "This page is newer than your home. To see your bots here, update the container on your home device." : problem.message };
  } finally {
    botLooks -= 1;
  }
  if (mine !== botTurn || JSON.stringify(now) === JSON.stringify(bots)) return;
  bots = now;
  draw();
}

/** What a bot or key at this level can do here: never more than the home allows. */
function whatItCan(level) {
  const most = LEVELS[level][1];
  const apps = data.apps.filter((app) => app.limit && app.limit !== "off");
  const reach = (app) => Math.max(...app.levels.map((name) => LEVELS[name][1]).filter((bars) => bars <= Math.min(most, LEVELS[levelOf(app)][1])));
  const at = (bars) => apps.filter((app) => reach(app) === bars).map((app) => app.title);
  const [change, disrupt] = [at(2), at(3)];
  const held = apps.every((app) => LEVELS[levelOf(app)][1] < most) && " Your home allows no more.";
  if (!change.length && !disrupt.length) return ["Can only look.", held];
  return [disrupt.length > 0 && `Can do everything you allow in ${list(disrupt)}. `, change.length > 0 && `Can make everyday changes in ${list(change)}. `,
    at(1).length > 0 && "Only looks at the rest.", held];
}

function drawConnections() {
  const shown = bots?.connections;
  const [apps, keys] = ["bot", "key"].map((kind) => (shown ?? []).filter((one) => one.kind === kind));
  return [
    el("div", { class: "top" }, el("div", {}, heading("Connections"), el("p", {}, "The bots and apps that can reach this home through your relay. After 30 days without use, one has to be added again.")),
      shown && bots.address && button("Connect a bot or app", connectBot, "main", { id: "connect" })),
    !data.relay && el("p", { class: "note first" }, "Your bots reach this home through your relay. ", el("a", { href: "#relay" }, "Link this home to it first"), "."),
    data.relay && !bots && el("p", { class: "soft", role: "status" }, "Asking your relay…"),
    bots?.problem && el("div", { class: "note first bad", role: "alert" }, el("p", {}, bots.problem), el("div", { class: "acts gap" }, button("Try again", lookAtBots, "", { id: "ask-again" }))),
    shown && !bots.address && el("p", { class: "note first" }, "Bots can't sign in to your relay yet. On your computer, run ", el("code", {}, "npx unifi-mcp-worker@latest connect"), "."),
    shown && bots.address && !apps.length && el("p", { class: "soft" }, "Nothing is connected yet."),
    apps.map(drawBot),
    shown && (keys.length > 0 || bots.master_key) && [
      el("h2", { class: "part" }, "Access keys"), el("p", { class: "soft gap" }, "For scripts and tools that can't sign in. Whoever has a key can use it, so prefer signing in where you can."),
      el("section", { class: "box gap" }, el("div", { class: "rows" }, keys.map((key) => el("div", {}, el("span", {}, key.name, el("span", { class: "soft small line" }, `Added ${day(key.added)}`)),
        el("span", { class: "soft" }, whatItCan(key.level), !key.yours && el("span", { class: "line" }, SHARED)),
        key.yours && button("Remove", () => endConnection(key), "risk", { id: `end-${key.id}`, "aria-label": `Remove ${key.name}` }))),
      bots.master_key && el("div", {}, el("span", {}, "Master key", el("span", { class: "soft small line" }, "Made with your relay")),
        el("span", { class: "soft" }, whatItCan("disrupt"), el("span", { class: "line" }, "To replace it, run ", el("code", {}, "npx unifi-mcp-worker rotate-tokens"), " on the computer where you set up your relay.")))))],
    shown && [el("div", { class: "note" }, el("h2", {}, "Finish in the bot's own settings"), finishing()),
      el("p", { class: "note" }, el("strong", {}, "Using a UniFi plugin in Claude Code or Codex? "), "It isn't listed here. It runs on that computer and signs in to your console directly, so the limits on this page don't apply to it.")],
  ].flat(Infinity);
}

const SHARED = "It reaches your other homes too, so you change it on the computer where you set up your relay.";

const finishing = () => el("ul", { class: "gap" }, el("li", {}, "Set ", el("strong", {}, "Read"), " to always allow, so looking things up doesn't interrupt you."),
  el("li", {}, "Set ", el("strong", {}, "Change"), " and ", el("strong", {}, "Disrupt"), " to ask first. This page decides what a bot is able to do. Its own settings decide what it checks with you."));

function drawBot(bot) {
  return el("section", { class: "box bot" },
    el("div", {}, el("h2", {}, bot.name), el("p", { class: bot.publisher ? "soft small" : "warn small" }, bot.publisher ? `Published by ${bot.publisher}` : "Publisher not verified"),
      el("p", { class: "soft small" }, `Added ${day(bot.added)}. ${bot.used ? `Last used ${day(bot.used)}` : "Not used yet"}.`)),
    el("div", {}, meter(bot.level), el("p", { class: "soft small" }, whatItCan(bot.level)), !bot.yours && el("p", { class: "soft small" }, SHARED)),
    bot.yours && el("div", { class: "acts" }, button("Set level", () => setLevel(bot), "", { id: `level-${bot.id}`, "aria-label": `Set what ${bot.name} may do` }), button("Rename", () => renameBot(bot), "", { id: `rename-${bot.id}`, "aria-label": `Rename ${bot.name}` }),
      button("Disconnect", () => endConnection(bot), "risk", { id: `end-${bot.id}`, "aria-label": `Disconnect ${bot.name}` })));
}

/** Have the relay change something, and show what it has then, also when it said no. */
async function atRelay(name, given) {
  try {
    await call(name, given);
  } finally {
    await lookAtBots();
  }
  return () => dialog.close();
}

function setLevel(bot) {
  const now = data.apps.some((app) => app.limit && LEVELS[levelOf(app)][1] === 3);
  const risk = el("p", { class: "warn gap", role: "status" });
  const chosen = (level) => say(risk, level !== "disrupt" || bot.level === "disrupt" ? ""
    : `${now ? "Disrupt includes things you'd be upset to find done without asking." : "If you allow Disrupt for an app later, that includes this bot."} A bot can be tricked by text it reads, such as the name of a guest's phone.`);
  ask(`What ${bot.name} may do`, [el("div", { role: "radiogroup", "aria-labelledby": "dialog-title" }, ["look", "change", "disrupt"].map((level) => el("label", { class: "pick" },
    el("input", { type: "radio", name: "level", value: level, checked: level === bot.level, onchange: () => chosen(level) }), el("span", {}, LEVELS[level][0], el("span", {}, whatItCan(level)))))), risk],
  "Save", (form) => atRelay("set_connection_level", { id: bot.id, level: form.elements.level.value }), { saves: true });
}

function renameBot(bot) {
  ask(`Rename ${bot.name}`, [field("What to call it here", { name: "name", value: bot.name, maxlength: "60" })], "Save",
    (form) => atRelay("rename_connection", { id: bot.id, name: form.elements.name.value }), { saves: true });
}

function endConnection(one) {
  const bot = one.kind === "bot";
  ask(`${bot ? "Disconnect" : "Remove"} ${one.name}?`, [el("p", {}, bot ? "It loses access right away. To use it again, you connect it again with a new code." : "Whatever uses this key loses access right away.")],
    bot ? "Disconnect" : "Remove", () => atRelay("end_connection", { id: one.id }), { saves: true, kind: "risk" });
}

function connectBot() {
  let typed = false;
  const called = (bot) => (bot.id === "other" ? "" : bot.title.split(" (")[0]);
  const name = field("What to call it here", { name: "name", value: called(BOTS[0]), maxlength: "60", placeholder: "Such as Claude on my phone", oninput: () => { typed = true; } });
  ask("Connect a bot or app", [
    el("p", { class: "soft" }, "Anything that takes a remote MCP server and can sign in will work. Your choice only changes the instructions."),
    el("div", { class: "gap", role: "radiogroup", "aria-label": "What to connect" }, BOTS.map((bot, index) => el("label", { class: "pick" },
      el("input", { type: "radio", name: "bot", value: bot.id, checked: index === 0, onchange: () => { if (!typed) name.querySelector("input").value = called(bot); } }), el("span", {}, bot.title)))),
    name, el("p", { class: "soft small gap" }, "It starts with only looking. You can allow more afterwards."),
  ], "Show me how", async (form) => {
    const bot = BOTS.find(({ id }) => id === form.elements.bot.value);
    const called = form.elements.name.value.trim();
    const made = await call("add_connection", { name: called, level: "look" });
    return () => showCode(bot, called, made);
  }, { saves: true });
}

/** Text to take to another app. */
function toCopy(text, what) {
  const code = el("code", {}, text);
  return el("span", { class: "copy" }, code, button("Copy", async (event) => {
    const pressed = event.currentTarget;
    try {
      await navigator.clipboard.writeText(text);
      pressed.textContent = "Copied";
      pressed.setAttribute("aria-label", `Copied the ${what}`);
    } catch {
      getSelection().selectAllChildren(code);
    }
  }, "", { "aria-label": `Copy the ${what}` }));
}

function showCode(bot, name, { id, address, code }) {
  const WAITING = "Waiting for it to sign in…";
  const now = el("p", { class: "gap", role: "status" }, WAITING);
  const steps = bot.steps(address).map((step) => {
    const [what, copied] = [step].flat();
    return el("li", {}, what, copied && toCopy(copied, copied === address ? "address" : "message"));
  });
  let over = false;
  ask(`Connect ${name}`, [el("ol", {}, steps, el("li", {}, "Your browser opens your relay's sign-in page. Check that its address starts with ", el("code", {}, new URL(address).origin + "/"), ". Enter this code there, then approve.", toCopy(code, "code"))),
    el("p", { class: "soft small" }, "The code works once, for 10 minutes. Enter it only on that page, never in a chat. Keep this open until the bot has signed in."), now], "Stop", async (form) => {
    try {
      // It may have signed in just before.
      const { state } = await call("stop_adding", { id });
      stopFirst = null;
      return () => (state === "done" ? connected(name) : dialog.close());
    } catch (problem) {
      // From here on it can be closed all the same: nobody is kept in here because the relay is away.
      if (stopFirst) form.querySelector(".acts").prepend(button("Close anyway", () => dialog.close()));
      stopFirst = null;
      throw new Problem(problem.kind, `The code was not stopped. ${problem.message} If you close this anyway, the code works until its 10 minutes are over.`);
    }
  }, { only: true, kind: "", saves: true, stops: true });
  const mine = asked;
  let asking = false;
  watching = async () => {
    if (asking || over) return;
    asking = true;
    let state, problem;
    try {
      ({ state } = await call("connection_added", { id }));
    } catch (error) {
      problem = error.message;
    }
    asking = false;
    if (mine !== asked || !dialog.open || saving) return;
    over = state === "over";
    if (over) {
      stopFirst = null;
      dialog.querySelector(".acts").replaceChildren(button("Close", () => dialog.close()));
    }
    if (state === "done") return connected(name);
    say(now, problem ?? (over ? "This code does not work any more. Close this, then connect it again." : state === "approved" ? "Approved. Waiting for it to finish…" : WAITING));
  };
  follow();
}

async function connected(name) {
  const mine = asked;
  stopFirst = null;
  await lookAtBots();
  if (mine === asked && dialog.open) ask(`${name} is connected`, [el("p", {}, "It can only look for now. You can allow more here. Then, in its own settings:"), finishing()], "Done", async () => () => dialog.close(), { only: true });
}

function drawConsoles() {
  return [
    el("div", { class: "top" }, el("div", {}, heading("Consoles and keys"), el("p", {}, data.choose_from?.op ? `Passwords and keys are saved on your home device or stay in ${VAULTS.op.name}. They can be replaced here, but never shown.` : "Passwords and keys are saved on your home device. They can be replaced here, but never shown.")), button("Add a console", () => askForConsole(), "main", { id: "add-console" })),
    ...data.consoles.map((console) => el("section", { class: "box" },
      el("div", { class: "head" }, el("div", {}, el("h2", {}, console.name), el("p", { class: "soft" }, `${console.address}, for ${list(console.apps.map((app) => app.title))}`)),
        data.consoles.length > 1 && button("Remove", () => removeConsole(console), "risk", { id: `remove-${console.id}`, "aria-label": `Remove ${console.name}` })),
      el("div", { class: "rows" },
        el("div", {}, el("span", {}, "Login"), el("span", { class: "soft" }, console.username ? [el("code", {}, console.username), console.vault ? `, password in ${inVault(console.vault)}` : ", password saved"] : "No login, only a key"), button("Sign in again", () => askForConsole(console), "", { id: `sign-in-${console.id}`, "aria-label": `Sign in again to ${console.name}` })),
        console.apps.filter((app) => app.key).map((app) => el("div", {}, el("span", {}, `${app.title} API key`),
          el("span", { class: "soft" }, app.key.vault ? `In ${inVault(app.key.vault)}` : app.key.saved ? "Saved" : `None. It adds ${app.key.adds}.`),
          el("div", { class: "acts" }, keyButton(console, app, app.key.saved ? "Replace" : "Add", askForKey), app.key.saved && keyButton(console, app, "Remove", removeKey, "risk"))))))),
    data.choose_from?.op && el("section", { class: "box" }, el("h2", {}, VAULTS.op.name),
      el("div", { class: "rows" },
        el("div", {}, el("span", {}, "Passwords and keys"), el("span", { class: "soft" }, "Read when your servers start"), button("Read again", readVaultAgain, "", { id: "vault-again", "aria-label": `Read ${VAULTS.op.name} again` })),
        el("div", {}, el("span", {}, "Service account token"), el("span", { class: "soft" }, "Saved on your home device, and deleted once nothing here uses it"), button("Replace", replaceToken, "", { id: "vault-token", "aria-label": `Replace the ${VAULTS.op.name} token` })))),
  ];
}

function keyButton(console, app, word, act, kind = "") {
  const more = { id: `${word === "Remove" ? "remove-" : ""}key-${console.id}-${app.name}`, "aria-label": `${word} the ${app.title} API key on ${console.name}` };
  return button(word, () => act(console, app), kind, more);
}

function howAway() {
  if (!status) return "Checking";
  if (!status.away) return "Off";
  return { on: "On", connecting: "Connecting to your relay" }[status.away.state] ?? status.away.detail;
}

function drawSignIn() {
  const away = status?.away;
  return [
    el("div", { class: "top" }, el("div", {}, heading("Signing in to this page"), el("p", {}, "Bots and connected apps can't open this page, so none can raise its own permissions.")), button("Sign out", signOut, "", { id: "sign-out" })),
    el("section", { class: "box" }, el("h2", {}, "At home"),
      el("p", { class: "soft gap" }, AWAY ? "At home, this page opens with its password. You can change that there." : ["Anyone on your home network can reach the sign-in screen at ", el("code", {}, location.origin), "."]),
      el("div", { class: "rows" },
        !AWAY && el("div", {}, el("span", {}, "Password"), el("span", { class: "soft" }, "Changing it signs out every other browser"), button("Change", changePassword, "", { id: "change-password", "aria-label": "Change the password" })),
        el("div", {}, el("span", {}, "Signs you out"), el("span", { class: "soft" }, "After 30 minutes without use, or 12 hours in all"), el("span")))),
    el("section", { class: "box" },
      el("div", { class: "head" }, el("div", {}, el("h2", {}, "Away from home"), el("p", { class: "soft gap" }, "Open this page from anywhere through your own relay, with a passkey on your phone or computer.")),
        away ? button("Turn off", turnOffAway, "risk", { id: "away-off", "aria-label": "Turn off access from away" })
          : status && data.relay && button("Turn on", turnOnAway, "main", { id: "away-on", "aria-label": "Turn on access from away" })),
      !data.relay && el("p", { class: "gap" }, "Link this home to your relay first."),
      away && el("div", { class: "rows" },
        el("div", {}, el("span", {}, "Now"), el("span", { class: away.detail ? "warn" : "soft", role: "status" }, howAway()),
          away.state === "replaced" ? button("Use this one", takeAwayBack, "", { id: "away-again" }) : el("span")),
        away.url && el("div", {}, el("span", {}, "Address"), el("span", {}, el("code", {}, away.url)), el("span")),
        away.devices.map((device) => el("div", {}, el("span", {}, device.name), el("span", { class: "soft" }, `Added ${day(device.added * 1000)}`),
          button("Remove", () => removeDevice(device), "risk", { id: `device-${device.id}`, "aria-label": `Remove ${device.name}` })))),
      away && !away.devices.length && el("p", { class: "soft gap" }, "No device can open it yet."),
      away?.url && el("div", { class: "acts gap" }, button("Add a device", addDevice, away.devices.length ? "" : "main", { id: "add-device" }))),
    !AWAY && el("p", { class: "note" }, el("strong", {}, "Lost the password? "), "Run ", el("code", {}, "docker exec -it unifi-mcp page"), " on the home device."),
  ];
}

// -- opening this page from away -----------------------------------------------

/** Close the dialog and show access from away as it is now. */
const awayIsNow = ({ away }) => () => {
  if (AWAY && !away) return signedOut("", true);
  turn += 1;
  if (status) status.away = away;
  dialog.close();
  follow();
};

function turnOnAway() {
  ask("Open this page from away?", [
    el("p", {}, "This lets you manage everything through your relay, including limits and console logins. Only devices you add can sign in."),
    el("p", { class: "warn" }, "Whoever controls your Cloudflare account can change the relay and see what you type, so turn on two-step sign-in there."),
  ], "Turn it on", async () => awayIsNow(await call("turn_on_away")), { saves: true });
}

function takeAwayBack() {
  ask("Use this device?", [el("p", {}, "Your relay then talks to this one again, and the other one is disconnected. If you don't know the other one, make a new home code and link this home again instead.")],
    "Use this one", async () => awayIsNow(await call("turn_on_away")), { saves: true });
}

function turnOffAway() {
  ask("Turn off access from away?", [el("p", {}, "This page then opens at home only. If you turn it on again later, you add your devices again."),
    AWAY && el("p", { class: "warn" }, "You are using it now. You are signed out, and can turn it on again only at home.")],
  "Turn it off", async () => awayIsNow(await call("turn_off_away")), { saves: true, kind: "risk" });
}

function removeDevice(device) {
  const last = status.away.devices.length === 1;
  ask(`Remove ${device.name}?`, [el("p", {}, "The passkey it was added with no longer opens this page. You can also delete it in that device's own password settings."),
    !last && el("p", { class: "gap" }, "Did you lose this device? If it shares a password manager with others here, it has their passkeys too. Shut it out of that password manager first, then remove every device that shares it."),
    AWAY && el("p", { class: "warn" }, last ? "It is the only one. You are signed out, and can add a device again only at home." : "If it is the one you are using now, you are signed out.")],
  "Remove", async () => awayIsNow(await call("remove_device", { device: device.id })), { saves: true, kind: "risk" });
}

function addDevice() {
  ask("Add a device", [el("p", {}, "You get a link that works once, for 10 minutes. The device that opens it makes a passkey, and can then manage everything here from anywhere.")],
    "Show the link", async () => {
      const made = await call("add_device");
      return () => showDeviceLink(made);
    });
}

function showDeviceLink({ url, picture }) {
  const before = status?.away?.devices.length ?? 0;
  ask("Open this on the new device", [
    el("p", {}, "Point your phone's camera at this. Keep it to yourself: whoever opens it first gets in."), drawPicture(picture),
    el("details", { class: "soft small gap" }, el("summary", {}, "Use the link instead"), el("p", {}, el("code", {}, url))),
    !AWAY && el("p", { class: "gap" }, el("a", { href: url, target: "_blank", rel: "noopener" }, "Add the device you are using now")),
  ], "Done", async () => () => dialog.close(), { only: true });
  // As soon as the device is there, the list says so better than this does.
  watching = () => { if ((status?.away?.devices.length ?? 0) > before) dialog.close(); };
  follow();
}

/** A QR code: dark squares on white, with the empty edge a camera needs, in light and dark mode alike. */
function drawPicture(rows) {
  const [dot, edge] = [6, 4];
  const size = (rows.length + 2 * edge) * dot;
  const canvas = el("canvas", { class: "picture", width: size, height: size, role: "img", "aria-label": "The link, for a camera" });
  const paint = canvas.getContext("2d");
  paint.fillStyle = "#fff";
  paint.fillRect(0, 0, size, size);
  paint.fillStyle = "#000";
  rows.forEach((row, y) => [...row].forEach((dark, x) => { if (dark === "1") paint.fillRect((x + edge) * dot, (y + edge) * dot, dot, dot); }));
  return canvas;
}

// -- saving what bots may do -------------------------------------------------

function review() {
  const lines = data.apps.filter((app) => app.name in edits).map((app) => {
    const [from, to] = [levelOf(app), edits[app.name]];
    const more = LEVELS[to][1] > LEVELS[from][1] || to === "doors";
    return el("li", {}, el("strong", {}, `${app.title}: from ${LEVELS[from][0]} to ${LEVELS[to][0]}. `),
      el("span", { class: more && LEVELS[to][1] === 3 ? "warn" : "soft" }, whatTheyCan(app, to)),
      to === "doors" && el("p", { class: "warn" }, "Unlocking a door lets someone into your home. A bot can be tricked by text it reads, such as a visitor's name."));
  });
  // Exactly what the lines above say, whatever happens to the page behind them.
  const apps = Object.fromEntries(Object.entries(edits).map(([name, level]) => [name, { limit: level === "doors" ? "disrupt" : level, doors: level === "doors" }]));
  ask(lines.length === 1 ? "Save this change?" : "Save these changes?", [el("ul", {}, lines), data.relay && el("p", { class: "soft" }, "Your bots lose their connection for a moment while the servers start again.")], "Save", async (_form, base) => {
    const answer = await call("set_limits", { base, apps });
    return () => {
      for (const app of data.apps) if (app.name in apps) Object.assign(app, apps[app.name]);
      edits = {};
      return saved(answer);
    };
  }, { saves: true });
}

// -- dialogs -----------------------------------------------------------------

/** Count down on *button*, for as long as *here* holds. Whether it reached the end. */
async function countDown(seconds, button, here) {
  for (const end = Date.now() + seconds * 1000; Date.now() < end;) {
    button.textContent = `Again in ${Math.ceil((end - Date.now()) / 1000)} seconds…`;
    await new Promise((done) => setTimeout(done, 500));
    if (!here()) return false;
  }
  button.textContent = "One moment…";
  return true;
}

/**
 * Show a dialog with one form. *act* runs when it is sent, with the settings it was opened on, and what it throws is
 * shown there. It returns what to do next, which happens only if the person is still looking at this very question.
 * One that *saves* cannot be left while it does, because leaving would not stop it. *only* has nothing to cancel.
 */
function ask(title, content, action, act, { saves = false, kind = "main", only = false, stops = false } = {}) {
  const [mine, base] = [++asked, data.base];
  const here = () => dialog.open && mine === asked;
  const wrong = el("p", { class: "wrong", role: "alert" });
  const go = el("button", { class: `btn ${kind}` }, action);
  const cancel = button("Cancel", () => dialog.close());
  const form = el("form", {
    onsubmit: async (event) => {
      event.preventDefault();
      if (go.disabled) return;
      go.disabled = true;
      cancel.disabled = saving = typeof saves === "function" ? saves(form) : saves;
      wrong.textContent = "";
      go.textContent = saving && !stops ? "Saving…" : "One moment…";
      let next = null;
      for (let again = true; again;) {
        again = false;
        try {
          next = await act(form, base);
        } catch (problem) {
          wrong.textContent = problem instanceof Problem ? problem.message : "Something went wrong on this page. Reload it.";
          wrong.className = problem.kind === "later" ? "gap" : "wrong";
          if (problem.kind === "outdated") elsewhere = true;
          if (problem.kind === "later") {
            // Nothing is wrong with what was typed, so it is sent again without asking, unless the person leaves.
            wrong.textContent = "UniFi takes only a few sign-ins a minute, and this console just had that many. Keep this open. Your login is sent again by itself.";
            cancel.disabled = saving = false;
            again = await countDown(problem.seconds, go, here);
            if (again) wrong.textContent = "";
          }
        }
      }
      if (here()) saving = false;
      go.disabled = cancel.disabled = false;
      go.textContent = action;
      if (next && here()) await next();
      else if (here()) go.focus();
    },
  }, el("h2", { id: "dialog-title" }, title), content, wrong, el("div", { class: "acts" }, !only && cancel, go));
  dialog.replaceChildren(form);
  watching = null;
  stopFirst = stops ? form : null;
  if (!dialog.open) {
    opener = document.activeElement?.id;
    saving = false;
    dialog.showModal();
  }
  dialog.scrollTop = 0;
  const first = form.querySelector("input, select");
  const input = first?.type === "radio" ? form.querySelector("input[type=radio]:checked") ?? first : first;
  // Where there is only something to read, it starts at the top, however long it is.
  if (input) input.focus();
  else go.focus({ preventScroll: true });
}

dialog.addEventListener("cancel", (event) => {
  if (saving || stopFirst) event.preventDefault();
  if (!saving) stopFirst?.requestSubmit();
});
dialog.addEventListener("close", () => {
  if (dialog.open) return;
  // A browser lets a second Escape through whatever the page says. The save still goes on, so its dialog does too.
  if (saving || stopFirst) {
    dialog.showModal();
    if (!saving) stopFirst.requestSubmit();
    return;
  }
  // What was typed must not stay in the page behind a closed dialog.
  dialog.replaceChildren();
  saving = false;
  watching = null;
  if (!data) return;
  draw();
  // Safari lets nothing outside the dialog have the focus until it has laid the page out again.
  void main.offsetWidth;
  focusOn(opener);
});

const field = (label, props) => el("label", { class: "field" }, label, el("input", { autocomplete: "off", autocapitalize: "off", spellcheck: "false", required: true, ...props }));
const secret = (label, props) => field(label, { type: "password", autocomplete: "new-password", ...props });

const inVault = (scheme) => VAULTS[scheme]?.name ?? "a vault";

/**
 * How a login or key is given: typed in here, or chosen from what is in a vault, which once needs a token.
 * What is not chosen is turned off, so the form neither asks for it nor sends it. A home that cannot show what is
 * in a vault says nothing of one, and gets only the typed kind.
 */
function whereFrom(what, typed, before = "") {
  if (data.choose_from?.op === undefined) return typed;
  const { name, make } = VAULTS.op;
  const here = el("div", {}, typed);
  const there = el("div", {}, data.choose_from.op ? el("p", { class: "soft small gap" }, "You choose the item next.")
    : [secret("Service account token", { name: "token" }), el("p", { class: "soft small gap" }, make)]);
  const choose = (vault) => {
    for (const [part, on] of [[here, !vault], [there, vault]]) {
      part.hidden = !on;
      for (const input of part.querySelectorAll("input")) input.disabled = !on;
    }
  };
  const start = Boolean(before || data.choose_from.op);
  choose(start);
  const pick = (value, title, about) => el("label", { class: "pick" },
    el("input", { type: "radio", name: "from", value, checked: (value === "op") === start, onchange: () => choose(value === "op") }), el("span", {}, title, el("span", {}, about)));
  return [
    el("div", { class: "gap", role: "radiogroup", "aria-label": `Where the ${what} comes from` },
      pick("here", `Type the ${what} here`, "It is saved on your home device."),
      pick("op", `Choose it from ${name}`, `The ${what === "key" ? "key" : "password"} stays there. Your home reads it whenever its servers start.`)),
    here, there,
  ];
}

/** The vault the person chose there and what is in it, or nothing when they typed it themselves. */
async function lookInVault(form, base) {
  if (form.elements.from?.value !== "op") return null;
  const vault = { vault: "op", token: form.elements.token?.value ?? "" };
  return { vault, items: (await call("vault_items", { base, ...vault })).items, fields: {} };
}

const choice = (label, props, ...options) => el("label", { class: "field" }, label, el("select", props, options));
const option = (value, title, selected = false) => el("option", { value, selected }, title);
const group = (label, items, start = "") => items.length > 0 && el("optgroup", { label }, items.map((item) => option(item.id, item.name, item.id === start)));

/** The one login that is named after the console, or the only one there is. */
function likelyLogin(items, names) {
  const bare = (text) => text.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
  const logins = items.filter((item) => item.login);
  const named = logins.filter((item) => names.some((name) => name && bare(name).length > 2 && bare(item.name).includes(bare(name))));
  return (named.length === 1 ? named : logins.length === 1 ? logins : [])[0]?.id ?? "";
}

/**
 * Where an app's API key is: an item, and which of its fields. Nothing has to have a certain name; one that names
 * the app is only chosen beforehand. `none` is what it means to choose no item, where that is possible.
 */
function keyFrom({ vault, items, fields, login }, app, none = "", more = []) {
  const said = el("p", { class: "soft small gap", role: "status" });
  const which = el("select", { name: `field-${app.name}`, required: true });
  const [whichField, about] = [el("label", { class: "field" }, "Field with the key", which), el("div", {}, more)];
  const start = fields[login]?.some((field) => field.for === app.name) ? login : "";
  const item = el("select", { name: `item-${app.name}`, required: !none, onchange: () => look() }, option("", none || "Choose…"),
    group("The item with the login", items.filter(({ id }) => id === login), start), group(login ? "Other items" : `In ${VAULTS[vault.vault].name}`, items.filter(({ id }) => id !== login)));
  const look = async () => {
    const id = item.value;
    which.disabled = whichField.hidden = true;
    about.hidden = !id;
    said.textContent = id && !fields[id] ? "Looking…" : "";
    try {
      if (id) fields[id] ??= (await call("keys_in_item", { base: data.base, ...vault, item: id })).keys;
    } catch (problem) {
      if (item.value === id) said.textContent = problem instanceof Problem ? problem.message : "That did not work. Choose the item again.";
      return;
    }
    if (!id || item.value !== id) return;
    const found = fields[id];
    const likely = found.length === 1 ? found : found.filter((field) => field.for === app.name);
    said.textContent = found.length ? "" : "Nothing in that item can be an API key. Choose another one.";
    which.disabled = whichField.hidden = !found.length;
    which.replaceChildren(option("", "Choose…"), ...found.map((field) => option(field.address, field.name, likely.length === 1 && field === likely[0])));
  };
  look();
  return [el("label", { class: "field" }, none ? `${app.title} API key, if you have one` : "Item with the key", item), said, whichField, about];
}

/** The address of the field chosen there, or an empty string for no key. */
function keyChosen(form, app) {
  const [item, field] = [form.elements[`item-${app.name}`], form.elements[`field-${app.name}`]];
  if (!item?.value) return "";
  if (field.disabled || !field.value) throw new Problem("problem", `Choose the field with the ${app.title} API key, or another item.`);
  return field.value;
}

function askForConsole(known = null) {
  ask(known ? `Sign in to ${known.name} again` : "Add a console", [
    ...paragraphs([known ? "Use this if its password, address or certificate changed, or to choose other apps." : "The gateway, recorder or NAS that runs your UniFi apps."]),
    field("Its address", { name: "address", value: known?.address, placeholder: "192.168.1.1" }),
  ], "Look for it", async (form, base) => {
    const found = await call("look_at_console", { base, address: form.elements.address.value });
    return () => confirmConsole(found, known);
  });
}

function confirmConsole(found, known) {
  ask("Is this your console?", [
    el("dl", {}, el("dt", {}, "Console"), el("dd", {}, found.model && found.model !== found.label ? `${found.label} (${found.model})` : found.label),
      el("dt", {}, "Address"), el("dd", {}, found.address), el("dt", {}, "Identity"), el("dd", {}, el("code", {}, found.identity)),
      el("dt", {}, "Certificate"), el("dd", {}, el("code", {}, pretty(found.certificate)))),
    found.new_certificate && el("p", { class: "warn" }, "That is not the certificate it had before. It is expected if you updated or replaced the console. If you did not, find out why first."),
    known && found.known_as !== known.name && el("p", { class: "warn" }, found.known_as ? `This is ${found.known_as}, not ${known.name}.` : `This is not ${known.name}. Going on adds it as another console.`),
    el("p", { class: "soft" }, "From now on this container talks only to a console with this identity and certificate."),
    whereFrom("login", [field("Username", { name: "username", value: known?.username }), secret("Password", { name: "password" })], known?.vault),
    el("p", { class: "soft small gap" }, "Use a local account made just for this, not your own Ubiquiti account. If your bots will only look, give it the View Only role."),
  ], "Yes, continue", async (form, base) => {
    const source = await lookInVault(form, base);
    if (source) return () => chooseLogin(found, source);
    const { username, password } = form.elements;
    const answer = await call("sign_in_to_console", { base, draft: found.draft, username: username.value, password: password.value });
    return () => chooseApps(found, answer);
  });
}

function chooseLogin(found, source) {
  const { vault, items } = source;
  const start = likelyLogin(items, [found.label, found.known_as]);
  ask("Which item has its login?", [
    el("p", { class: "soft" }, `Your home takes the username and password for ${found.label} from it.`),
    choice(`Item in ${VAULTS[vault.vault].name}`, { name: "chosen", required: true }, option("", "Choose…"),
      group("Logins", items.filter((item) => item.login), start), group("Other items", items.filter((item) => !item.login))),
  ], "Sign in", async (form, base) => {
    const item = form.elements.chosen.value;
    const answer = await call("sign_in_with_item", { base, draft: found.draft, ...vault, item });
    return () => chooseApps(found, answer, { ...source, login: item, fields: { ...source.fields, [item]: answer.keys } });
  });
}

function chooseApps(found, answer, source = null) {
  const row = (app) => {
    const keeps = app.key && !app.loses_key;
    // Turned off with its app: what is not used is neither asked for nor sent.
    const key = source && app.adds && el("fieldset", { class: "inner", hidden: !app.use, disabled: !app.use },
      keyFrom(source, app, keeps ? "Keep the one it has" : "None", [`It adds ${app.adds.what}.`, ...app.adds.must_allow].map((text) => el("p", { class: "soft small gap" }, text))));
    const use = el("input", { type: "checkbox", name: "app", value: app.name, checked: app.use, onchange: () => { if (key) key.hidden = key.disabled = !use.checked; } });
    return [el("label", { class: "pick" }, use,
      el("span", {}, app.title, el("span", {}, sentence(app.about)),
        app.new_here && LEVELS[levelOf(app)][1] > 1 && el("span", { class: "warn" }, `You already allow ${LEVELS[levelOf(app)][0]} in ${app.title}, so bots get that here too: ${whatTheyCan(app, levelOf(app))}`),
        app.limit === "off" && el("span", {}, "Turned off under Permissions, and stays off until you change that."),
        app.key && el("span", { class: "warn" }, app.loses_key ? "Its API key has to be added again, because the console's address or certificate changed." : "Leaving this out also removes its API key."))), key];
  };
  ask("What should bots see on it?", [
    el("p", { class: "soft" }, answer.listed ? "Signed in. What you allow in an app holds on every console. Apps you did not have yet start at Look." : "Signed in, but the console did not say which apps it runs. Choose the ones it does."),
    el("div", { class: "gap" }, answer.apps.map(row)),
  ], "Save", (form, base) => {
    const apps = answer.apps.filter((app) => form.querySelector(`input[value="${app.name}"]`).checked);
    const keys = Object.fromEntries(apps.map((app) => [app.name, keyChosen(form, app)]).filter(([, address]) => address));
    return saveConsole(found.draft, apps.map((app) => app.name), keys, base);
  }, { saves: true });
}

async function saveConsole(draft, apps, keys, base, trust = "") {
  const given = { base, draft, apps };
  const answer = await (Object.keys(keys).length ? call("save_console_and_keys", { ...given, keys, trust }) : call("save_console", given));
  return answer.trust ? () => trustPort("Access", answer, () => saveConsole(draft, apps, keys, base, answer.trust)) : () => saved(answer);
}

function removeConsole(console) {
  const gone = console.apps.map((app) => (app.key?.saved ? `${app.title} and its API key` : app.title));
  ask(`Remove ${console.name}?`, [el("p", {}, `Bots no longer see ${list(gone)} there. Its login is deleted too.`)], "Remove", async (_form, base) => {
    const answer = await call("remove_console", { base, console: console.id });
    return () => saved(answer);
  }, { saves: true, kind: "risk" });
}

function askForKey(console, app) {
  ask(`${app.key.saved ? "Replace" : "Add"} the ${app.title} API key`, [
    ...paragraphs([`It adds ${app.key.adds}.`, ...app.key.where.split("\n")]), ...paragraphs(app.key.must_allow, "gap"),
    whereFrom("key", secret("API key", { name: "key" }), app.key.vault),
    el("p", { class: "soft small gap" }, "It is tried before it is saved. A View Only login does not limit a key. What you allow under Permissions does."),
  ], "Continue", async (form, base) => {
    const source = await lookInVault(form, base);
    return source ? () => chooseKey(console, app, source) : tryKey(console, app, base, { key: form.elements.key.value });
  }, { saves: (form) => form.elements.from?.value !== "op" });
}

function chooseKey(console, app, source) {
  ask(`Where is the ${app.title} API key?`, keyFrom(source, app), "Try it and save",
    (form, base) => tryKey(console, app, base, { address: keyChosen(form, app), token: source.vault.token }), { saves: true });
}

async function tryKey(console, app, base, key, trust = "") {
  const answer = await call("address" in key ? "save_key_from_vault" : "save_key", { base, console: console.id, app: app.name, ...key, trust });
  return answer.trust ? () => trustPort(app.title, answer, () => tryKey(console, app, base, key, answer.trust)) : () => saved(answer);
}

function trustPort(title, port, save) {
  ask("Trust this certificate?", [
    el("p", {}, `${title} takes its keys on a port of its own, ${port.port}, which shows this:`),
    el("p", {}, el("code", {}, pretty(port.trust))),
    port.first ? el("p", { class: "soft" }, "From now on your key is sent only to a port with this certificate.")
      : el("p", { class: "warn" }, "That is not the one it showed before. It is expected if you updated or replaced the console. If you did not, find out why first. Your key has not been sent."),
  ], "Trust it and save the key", save, { saves: true });
}

function readVaultAgain() {
  const { name } = VAULTS.op;
  ask(`Read ${name} again?`, [
    el("p", {}, `Do this after you change a password or key in ${name}. Each one is tried first. If one does not work, nothing changes and your servers go on with what they have.`),
    el("p", { class: "soft" }, "Your servers start again, which can take a minute."),
  ], "Read again", async (_form, base) => {
    const answer = await call("read_vault_again", { base });
    return () => saved(answer);
  }, { saves: true });
}

function replaceToken() {
  const { name, rotate } = VAULTS.op;
  ask(`Replace the ${name} token`, [
    el("p", { class: "soft" }, rotate), secret("New token", { name: "token" }),
    el("p", { class: "soft small gap" }, "It is saved only if it can read everything your home keeps there."),
  ], "Try it and save", async (form, base) => {
    const answer = await call("replace_vault_token", { base, vault: "op", token: form.elements.token.value });
    return () => saved(answer);
  }, { saves: true });
}

function removeKey(console, app) {
  ask(`Remove the ${app.title} API key?`, [el("p", {}, `Bots lose what it adds: ${app.key.adds}. The key still works in UniFi until you delete it there.`)], "Remove", async (_form, base) => {
    const answer = await call("remove_key", { base, console: console.id, app: app.name });
    return () => saved(answer);
  }, { saves: true, kind: "risk" });
}

function changePassword() {
  ask("Change this page's password", [
    secret("Password now", { name: "current", autocomplete: "current-password" }), secret("New password", { name: "new", minlength: "12" }), secret("New password again", { name: "again" }),
    el("p", { class: "soft small gap" }, "At least 12 characters."),
    status?.away && el("p", { class: "soft small gap" }, "Devices you added for access from away can still sign in. Look through them on this page, and remove what is not yours."),
  ], "Change it", async (form) => {
    const { current, new: fresh, again } = form.elements;
    if (fresh.value !== again.value) throw new Problem("problem", "The two new ones are not the same.");
    await post("/password", { current: current.value, new: fresh.value });
    return () => dialog.close();
  }, { saves: true });
}

// -- an open page that was updated -------------------------------------------

const EDITION_EVERY = 5 * 60 * 1000;
let editionAsked = Date.now();

/** Say so when whoever serves this page has another version by now, signed in or not. Not knowing is no reason to. */
async function lookAtEdition() {
  if (document.hidden || Date.now() - editionAsked < EDITION_EVERY) return;
  editionAsked = Date.now();
  let now = "";
  try {
    const answer = await fetch("edition.js", { credentials: "omit", redirect: "error" });
    if (answer.ok) [, now] = /"([0-9a-f]{64})"/.exec(await answer.text()) ?? [];
  } catch { /* It asks again later. */ }
  const notice = document.getElementById("renewed");
  if (!now || now === EDITION || notice.firstChild) return;
  notice.append(el("div", { class: "wrap" }, el("div", { class: "note" }, el("p", {}, "This page has been updated. If you were changing something, finish that first."),
    el("div", { class: "acts gap" }, button("Reload", () => location.reload())))));
}
setInterval(lookAtEdition, 60 * 1000);

// -- start -------------------------------------------------------------------

function start() {
  const [, code] = (AWAY && HOME && NEW_DEVICE.exec(location.hash)) || [];
  if (code) drawNewDevice(code);
  else if (AWAY && !HOME) drawWhichHome();
  else if (sessionStorage.getItem(SESSION)) open();
  else knock();
}

addEventListener("hashchange", () => {
  if (AWAY && NEW_DEVICE.test(location.hash)) return start();
  draw();
  scrollTo(0, 0);
  lookAtBots();
});
document.addEventListener("visibilitychange", () => {
  lookAtEdition();
  if (!document.hidden && data) follow();
});
start();
