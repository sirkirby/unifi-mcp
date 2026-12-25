// The control page. Everything a device or person named is put on the screen as text, never as markup.

const SESSION = "session";
const LEVELS = { off: ["Off", 0], look: ["Look", 1], change: ["Change", 2], disrupt: ["Disrupt", 3], doors: ["Disrupt, and doors", 3] };
const STATES = {
  connected: ["Connected", "good"], connecting: ["Connecting", ""], starting: ["Starting", ""], waiting: ["Waiting for setup", ""],
  offline: ["Relay not reached", "bad"], refused: ["Relay refuses this home", "bad"], error: ["Not working", "bad"], stopped: ["Stopped", "bad"],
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
let opener = null; // the button that opened the dialog

// -- small helpers -----------------------------------------------------------

function el(tag, props = {}, ...children) {
  const svg = ["svg", "path"].includes(tag);
  const node = svg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (typeof value === "boolean") node.toggleAttribute(name, value);
    else if (value !== undefined) node.setAttribute(name, value);
  }
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

/** *more* can name it for someone who does not see what it stands next to, and give the id that keeps its focus. */
const button = (text, onclick, kind = "", more = {}) => el("button", { type: "button", class: `btn ${kind}`, onclick, ...more }, text);
const paragraphs = (texts, kind = "soft") => texts.map((text) => el("p", { class: kind }, text));
const brand = () => el("div", { class: "brand" }, el("svg", { viewBox: "0 0 32 32", "aria-hidden": "true" }, el("path", { d: "M9 8v12c0 4.4 3.1 7 7 7s7-2.6 7-7V8" })), "UniFi MCP home");
const heading = (text) => el("h1", { tabindex: "-1" }, text);
const sentence = (words) => words.charAt(0).toUpperCase() + words.slice(1);
const list = (words) => (words.length > 1 ? `${words.slice(0, -1).join(", ")} and ${words.at(-1)}` : words.join(""));
const pretty = (fingerprint) => fingerprint.toUpperCase().match(/../g)?.join(":") ?? "";

function meter(level) {
  const [word, bars] = LEVELS[level];
  return el("span", { class: `lv l${bars}` }, el("i", { "aria-hidden": "true" }, el("b"), el("b"), el("b")), word);
}

// -- talking to the home -----------------------------------------------------

class Problem extends Error {
  constructor(kind, message) {
    super(message);
    this.kind = kind;
  }
}

async function post(path, body = {}) {
  let answer, said;
  try {
    answer = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Session": sessionStorage.getItem(SESSION) ?? "" },
      body: JSON.stringify(body),
      credentials: "omit",
      redirect: "error",
    });
    said = await answer.json();
  } catch {
    throw new Problem("unreachable", "Your home device did not answer. Check that it is on and that you are on your home network.");
  }
  if (answer.ok) return said;
  if (said.error === "signed_out") signedOut(said.message);
  throw new Problem(said.error, said.message);
}

const call = (name, input) => post(`/call/${name}`, input);

const unsaved = () => Object.keys(edits).length > 0;

/** Show these settings. Of the choices not saved yet, those that still change something stay. */
function take(settings) {
  data = settings;
  edits = Object.fromEntries(data.apps.filter((app) => app.limit && app.name in edits && edits[app.name] !== levelOf(app)).map((app) => [app.name, edits[app.name]]));
  elsewhere = false;
}

const load = async () => take(await call("settings"));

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
  }
  const settled = status && status.running === status.base && ["connected", "refused", "error", "offline"].includes(status.state);
  timer = setTimeout(follow, settled ? 15000 : 2000);
}

/** After a save: close the dialog and show what the home has now. */
async function saved(answer) {
  turn += 1;
  if (answer.base !== data.base) status = { state: "starting", detail: "your servers are starting again" };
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

function signedOut(message = "") {
  clearTimeout(timer);
  turn += 1;
  sessionStorage.removeItem(SESSION);
  [data, edits, status, elsewhere, saving] = [null, {}, null, false, false];
  if (dialog.open) dialog.close();
  drawDoor(message);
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
    el("p", { class: "gap" }, el("button", { type: "button", class: "link", onclick: () => drawDoor("", !withCode) }, withCode ? "Use the password" : "Use a one-time code"))));
  input.focus();
}

async function open() {
  try {
    await load();
  } catch (problem) {
    if (problem.kind === "signed_out") return;
    screen.replaceChildren(el("main", { class: "wrap" }, brand(), el("p", { class: "note bad", role: "alert" }, problem.message),
      el("div", { class: "acts gap" }, button("Try again", open), button("Sign out", signOut))));
    return;
  }
  draw();
  follow();
}

async function signOut() {
  await post("/sign-out").catch(() => {});
  signedOut();
}

// -- the page ----------------------------------------------------------------

// The address names the page, so it is looked up in a Map: an object would also answer to names like "constructor".
const VIEWS = new Map([
  ["permissions", { title: "Permissions", content: drawPermissions }],
  ["consoles", { title: "Consoles", content: drawConsoles }],
  ["signin", { title: "Sign-in", content: drawSignIn }],
]);
const view = () => (VIEWS.has(location.hash.slice(1)) ? location.hash.slice(1) : "permissions");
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
  for (const link of nav) {
    if (link.id === `nav-${now}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  main.replaceChildren(...[
    elsewhere && el("div", { class: "note first bad", role: "alert" }, el("p", {}, "These settings were changed somewhere else in the meantime."),
      el("div", { class: "acts gap" }, button("Show them, and drop my changes", showThem, "", { id: "show-them" }))),
    status?.detail && kind === "bad" && el("p", { class: "note first bad" }, `${word}: ${status.detail}.`),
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
    el("div", { class: "grid" }, el("table", {}, el("thead", {}, el("tr", {}, el("th", { class: "app", scope: "col" }, "UniFi app"), el("th", { class: "home", scope: "col" }, "Your home allows"), el("th", { scope: "col" }, "What that means"))), el("tbody", {}, rows))),
    el("div", { class: "key" },
      el("div", {}, meter("look"), el("p", {}, "Sees things and changes nothing.")),
      el("div", {}, meter("change"), el("p", {}, "Also makes everyday changes that lock nobody out, like renaming a device or turning on a light.")),
      el("div", {}, meter("disrupt"), el("p", {}, "Also does things you'd be upset to find done without asking: cutting devices off, lowering protection, or deleting."))),
    el("p", { class: "note" }, el("strong", {}, "To change what one bot may do, "), "run ", el("code", {}, "npx unifi-mcp-worker@latest connect"), " on the computer where you set up your relay."),
  ];
}

function whatTheyCan(app, level) {
  if (level === "off") return "Bots don't see this app. Its login and key stay saved.";
  if (level === "look") return "Bots can only look.";
  if (level === "change") return `For example, bots can also ${app.changes}.`;
  const doors = level === "doors" ? ", and lock and unlock doors" : app.name === "access" ? ". They can't unlock doors" : "";
  return `For example, bots can also ${[app.changes, app.disrupts].filter(Boolean).join(", ")}${doors}.`;
}

function drawConsoles() {
  return [
    el("div", { class: "top" }, el("div", {}, heading("Consoles and keys"), el("p", {}, "Passwords and keys are saved on your home device. They can be replaced here, but never shown.")), button("Add a console", () => askForConsole(), "main", { id: "add-console" })),
    ...data.consoles.map((console) => el("section", { class: "box" },
      el("div", { class: "head" }, el("div", {}, el("h2", {}, console.name), el("p", { class: "soft" }, `${console.address}, for ${list(console.apps.map((app) => app.title))}`)),
        data.consoles.length > 1 && button("Remove", () => removeConsole(console), "risk", { id: `remove-${console.id}`, "aria-label": `Remove ${console.name}` })),
      el("div", { class: "rows" },
        el("div", {}, el("span", {}, "Login"), el("span", { class: "soft" }, console.username ? [el("code", {}, console.username), ", password saved"] : "No login, only a key"), button("Sign in again", () => askForConsole(console), "", { id: `sign-in-${console.id}`, "aria-label": `Sign in again to ${console.name}` })),
        console.apps.filter((app) => app.key).map((app) => el("div", {}, el("span", {}, `${app.title} API key`),
          el("span", { class: "soft" }, app.key.saved ? "Saved" : `None. It adds ${app.key.adds}.`),
          el("div", { class: "acts" }, keyButton(console, app, app.key.saved ? "Replace" : "Add", askForKey), app.key.saved && keyButton(console, app, "Remove", removeKey, "risk"))))))),
  ];
}

function keyButton(console, app, word, act, kind = "") {
  const more = { id: `${word === "Remove" ? "remove-" : ""}key-${console.id}-${app.name}`, "aria-label": `${word} the ${app.title} API key on ${console.name}` };
  return button(word, () => act(console, app), kind, more);
}

function drawSignIn() {
  return [
    el("div", { class: "top" }, el("div", {}, heading("Signing in to this page"), el("p", {}, "Bots and connected apps can't open this page, so none can raise its own permissions.")), button("Sign out", signOut)),
    el("section", { class: "box" }, el("h2", {}, "At home"),
      el("p", { class: "soft gap" }, "Anyone on your home network can reach the sign-in screen at ", el("code", {}, location.origin), "."),
      el("div", { class: "rows" },
        el("div", {}, el("span", {}, "Password"), el("span", { class: "soft" }, "Changing it signs out every other browser"), button("Change", changePassword, "", { id: "change-password", "aria-label": "Change the password" })),
        el("div", {}, el("span", {}, "Signs you out"), el("span", { class: "soft" }, "After 30 minutes without use, or 12 hours in all"), el("span")))),
    el("p", { class: "note" }, el("strong", {}, "Lost the password, or want to turn this page off? "), "Run ", el("code", {}, "docker exec -it unifi-mcp page"), " on the home device."),
    el("p", { class: "soft gap" }, `This home is linked to ${data.relay} as "${data.location}".`),
  ];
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
  ask(lines.length === 1 ? "Save this change?" : "Save these changes?", [el("ul", {}, lines), el("p", { class: "soft" }, "Your bots lose their connection for a moment while the servers start again.")], "Save", async (_form, base) => {
    const answer = await call("set_limits", { base, apps });
    return () => {
      for (const app of data.apps) if (app.name in apps) Object.assign(app, apps[app.name]);
      edits = {};
      return saved(answer);
    };
  }, { saves: true });
}

// -- dialogs -----------------------------------------------------------------

/**
 * Show a dialog with one form. *act* runs when it is sent, with the settings it was opened on, and what it throws is
 * shown there. It returns what to do next, which happens only if the person is still looking at this very question.
 * One that *saves* cannot be left while it does, because leaving would not stop it.
 */
function ask(title, content, action, act, { saves = false, kind = "main" } = {}) {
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
      cancel.disabled = saving = saves;
      wrong.textContent = "";
      go.textContent = saves ? "Saving…" : "One moment…";
      let next = null;
      try {
        next = await act(form, base);
      } catch (problem) {
        wrong.textContent = problem instanceof Problem ? problem.message : "Something went wrong on this page. Reload it.";
        if (problem.kind === "outdated") elsewhere = true;
      }
      if (here()) saving = false;
      go.disabled = cancel.disabled = false;
      go.textContent = action;
      if (next && here()) await next();
      else if (here()) go.focus();
    },
  }, el("h2", { id: "dialog-title" }, title), content, wrong, el("div", { class: "acts" }, cancel, go));
  dialog.replaceChildren(form);
  if (!dialog.open) {
    opener = document.activeElement?.id;
    saving = false;
    dialog.showModal();
  }
  (form.querySelector("input") ?? go).focus();
}

dialog.addEventListener("cancel", (event) => { if (saving) event.preventDefault(); });
dialog.addEventListener("close", () => {
  if (dialog.open) return;
  // A browser lets a second Escape through whatever the page says. The save still goes on, so its dialog does too.
  if (saving) return dialog.showModal();
  // What was typed must not stay in the page behind a closed dialog.
  dialog.replaceChildren();
  saving = false;
  if (!data) return;
  draw();
  focusOn(opener);
});

const field = (label, props) => el("label", { class: "field" }, label, el("input", { autocomplete: "off", autocapitalize: "off", spellcheck: "false", required: true, ...props }));
const secret = (label, props) => field(label, { type: "password", autocomplete: "new-password", ...props });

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
    field("Username", { name: "username", value: known?.username }), secret("Password", { name: "password" }),
    el("p", { class: "soft small gap" }, "Use a local account made just for this, not your own Ubiquiti account. If your bots will only look, give it the View Only role."),
  ], "Yes, sign in", async (form, base) => {
    const { username, password } = form.elements;
    const answer = await call("sign_in_to_console", { base, draft: found.draft, username: username.value, password: password.value });
    return () => chooseApps(found, answer);
  });
}

function chooseApps(found, answer) {
  ask("What should bots see on it?", [
    el("p", { class: "soft" }, answer.listed ? "Signed in. What you allow in an app holds on every console. Apps you did not have yet start at Look." : "Signed in, but the console did not say which apps it runs. Choose the ones it does."),
    el("div", { class: "gap" }, answer.apps.map((app) => el("label", { class: "pick" }, el("input", { type: "checkbox", name: "app", value: app.name, checked: app.use }),
      el("span", {}, app.title, el("span", {}, sentence(app.about)),
        app.new_here && LEVELS[levelOf(app)][1] > 1 && el("span", { class: "warn" }, `You already allow ${LEVELS[levelOf(app)][0]} in ${app.title}, so bots get that here too: ${whatTheyCan(app, levelOf(app))}`),
        app.limit === "off" && el("span", {}, "Turned off under Permissions, and stays off until you change that."),
        app.key && el("span", { class: "warn" }, app.loses_key ? "Its API key has to be added again, because the console's address or certificate changed." : "Leaving this out also removes its API key."))))),
  ], "Save", async (form, base) => {
    const apps = [...form.querySelectorAll("input:checked")].map((input) => input.value);
    const answer = await call("save_console", { base, draft: found.draft, apps });
    return () => saved(answer);
  }, { saves: true });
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
    secret("API key", { name: "key" }),
    el("p", { class: "soft small gap" }, "It is tried before it is saved. A View Only login does not limit a key. What you allow under Permissions does."),
  ], "Try it and save", (form, base) => tryKey(console, app, base, form.elements.key.value), { saves: true });
}

async function tryKey(console, app, base, key, trust = "") {
  const answer = await call("save_key", { base, console: console.id, app: app.name, key, trust });
  if (!answer.trust) return () => saved(answer);
  return () => ask("Trust this certificate?", [
    el("p", {}, `${app.title} takes its keys on a port of its own, ${answer.port}, which shows this:`),
    el("p", {}, el("code", {}, pretty(answer.trust))),
    answer.first ? el("p", { class: "soft" }, "From now on your key is sent only to a port with this certificate.")
      : el("p", { class: "warn" }, "That is not the one it showed before. It is expected if you updated or replaced the console. If you did not, find out why first. Your key has not been sent."),
  ], "Trust it and save the key", () => tryKey(console, app, base, key, answer.trust), { saves: true });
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
  ], "Change it", async (form) => {
    const { current, new: fresh, again } = form.elements;
    if (fresh.value !== again.value) throw new Problem("problem", "The two new ones are not the same.");
    await post("/password", { current: current.value, new: fresh.value });
    return () => dialog.close();
  }, { saves: true });
}

// -- start -------------------------------------------------------------------

addEventListener("hashchange", () => { draw(); scrollTo(0, 0); });
document.addEventListener("visibilitychange", () => { if (!document.hidden && data) follow(); });
if (sessionStorage.getItem(SESSION)) open();
else drawDoor();
