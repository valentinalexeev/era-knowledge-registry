"use strict";
// Skill text and comments are hostile input. They are only ever inserted as text nodes, never as HTML.

const token = location.hash.slice(1);
const $ = (id) => document.getElementById(id);
let account = null;
let selected = null;
let turn = 0; // Drops replies that arrive after the person moved on.

function el(tag, props = {}, ...children) {
  const { className, onclick, ...attributes } = props;
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (onclick) node.addEventListener("click", onclick);
  for (const [name, value] of Object.entries(attributes)) if (value !== false) node.setAttribute(name, value);
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

const fill = (node, ...children) => node.replaceChildren(...children.filter(Boolean));

function say(text) {
  $("message").textContent = text || "";
  $("message").hidden = !text;
}

async function api(path, body) {
  let reply;
  try {
    reply = await fetch(`/api/${path}`, {
      method: "POST", headers: { "Content-Type": "application/json", "X-Review-Token": token }, body: JSON.stringify(body),
    });
  } catch {
    throw new Error("The review tool is not running.");
  }
  const data = await reply.json();
  if (!reply.ok) throw new Error(data.error);
  return data;
}

async function wallet(method, params) {
  if (!window.ethereum) throw new Error("No wallet was found in this browser.");
  try {
    return await window.ethereum.request({ method, params });
  } catch (error) {
    throw new Error(error.code === 4001 ? "You cancelled the request in your wallet." : `Your wallet reported: ${error.message}`);
  }
}

const sign = (prepared) => wallet("eth_signTypedData_v4", [account, prepared.typedData]);

/** Run one action with its button disabled, and show any failure. */
async function run(button, action) {
  say("");
  if (button) button.disabled = true;
  try {
    await action();
  } catch (error) {
    say(error.message);
  } finally {
    if (button) button.disabled = false;
  }
}

const short = (hex) => `${hex.slice(0, 8)}…${hex.slice(-4)}`;
const when = (seconds) => new Date(seconds * 1000).toLocaleString();

function text(parts) {
  return parts.map((part) => {
    if (part.hidden) return el("span", { className: "hidden-char", title: "Hidden character" }, part.text);
    return part.marks.length ? el("mark", { title: part.marks.join(", ") }, part.text) : document.createTextNode(part.text);
  });
}

// ---------------------------------------------------------------- account and queue

async function setAccount(accounts) {
  account = accounts[0] || null;
  selected = null;
  turn += 1;
  $("account").textContent = account ? short(account) : "";
  $("connect").hidden = Boolean(account);
  $("queue").replaceChildren();
  $("approved").replaceChildren();
  $("skill").replaceChildren(el("p", { className: "muted" }, account ? "Choose a skill to review." : "Connect your wallet to see the skills that wait for a decision."));
  if (account) await loadLists();
}

async function loadLists() {
  const mine = account;
  const [entries, skills] = await Promise.all([api("queue", { account }), api("skills", { account })]);
  if (mine !== account) return;
  $("approved").replaceChildren(...skills.map((skill) => el("li", {},
    el("button", { type: "button", "data-id": key(skill), "aria-current": String(key(skill) === selected), onclick: () => run(null, () => chooseApproved(skill)) },
      el("span", { className: "text" }, ...titleOf(skill)),
      el("small", { className: skill.state === "in use" ? "" : "fail" }, stateLine(skill)),
      skill.revokeVotes && skill.state !== "revoked" ? el("small", {}, `${skill.revokeVotes} signed to revoke`) : null))));
  if (!skills.length) $("approved").append(el("li", { className: "muted" }, "No skill was approved yet."));
  $("queue").replaceChildren(...entries.map((entry) => el("li", {},
    el("button", { type: "button", "data-id": entry.id, "aria-current": String(entry.id === selected), onclick: () => choose(entry) },
      `Skill ${short(entry.id)}`,
      el("small", {}, `${entry.reviewsIn} of ${entry.reviewsNeeded} required reviews`),
      el("small", {}, entry.acted ? "You have decided" : `Closes ${when(entry.closesAt)}`)))));
  if (!entries.length) $("queue").append(el("li", { className: "muted" }, "Nothing is waiting."));
}

const key = (skill) => `${skill.scope}/${skill.contentHash}`;
const titleOf = (skill) => (skill.title ? text(skill.title) : [`Skill ${short(skill.contentHash)}`]);
const STATES = { "in use": "In use", suspended: "Suspended", expired: "Approval ended", withdrawn: "Withdrawn with its policy", revoked: "Revoked for good" };
const stateLine = (skill) => (skill.state === "in use" ? `In use until ${when(skill.validUntil)}` : STATES[skill.state]);

function select(id) {
  selected = id;
  turn += 1;
  say("");
  for (const button of document.querySelectorAll("nav li button")) button.setAttribute("aria-current", String(button.dataset.id === selected));
}

function choose(entry) {
  select(entry.id);
  const open = el("button", { type: "button", className: "main", onclick: () => run(open, () => openSkill(entry.id)) }, "Open skill");
  fill($("skill"),
    el("h1", {}, `Skill ${short(entry.id)}`),
    el("p", { className: "muted" }, `Proposed by ${short(entry.author)} for "${entry.scope}"`),
    entry.tier === "none"
      ? el("p", {}, "This account has no seat on this skill, so it cannot open it.")
      : el("p", {}, "The skill is encrypted. Sign the request in your wallet to open it. This does not approve anything."),
    entry.tier === "none" ? null : open);
}

async function openSkill(item) {
  const mine = turn;
  const prepared = await api("open/prepare", { item, account });
  const view = await api("open/finish", { ticket: prepared.ticket, signature: await sign(prepared) });
  if (mine === turn) show(view);
}

// ---------------------------------------------------------------- skill

function show(view, panel) {
  const warnings = view.findings.filter((f) => f.level === "warn");
  const blocks = view.findings.filter((f) => f.level === "block");
  const section = (title, ...children) => (children.length ? [el("h2", {}, title), ...children] : []);
  const label = (f) => (f.field ? `${f.title} (in the ${f.field})` : f.title);

  $("skill").replaceChildren(
    el("h1", { className: "text" }, ...text(view.title.segments)),
    el("p", { className: "muted" }, "Type: ", ...text(view.kind.segments), ` · Proposed by ${short(view.author)} for "${view.scope}"`),
    el("p", {}, `Status: ${view.status}. ${view.reviewsIn} of ${view.reviewsNeeded} required reviews. ${view.humansApproved} of ${view.humansNeeded} humans approved.`),
    ...section("Blocks approval", ...blocks.map((f) => el("div", { className: "finding block" }, el("div", {}, el("strong", {}, label(f)), el("div", {}, f.detail))))),
    ...section("Exact text the model will read", el("pre", { className: "text", id: "body" }, ...text(view.body.segments))),
    ...section("Requirements", ...view.requirements.map((r) => el("div", { className: "text" }, ...text(r.segments)))),
    ...section("Depends on", ...view.dependencies.map((d) => el("div", {}, el("code", {}, d.hash), " ",
      el("span", { className: d.approved ? "ok" : "fail" }, d.approved ? "approved" : "not approved")))),
    ...section("Reviews", ...view.reviews.map(review)),
    ...section("Similar skills you opened before", ...view.similar.map(similar)),
    panel || decision(view, warnings, label));
  $("skill").focus();
  window.scrollTo(0, 0);
}

function review(r) {
  return el("div", { className: "card" },
    el("strong", {}, `${short(r.reviewer)} (${r.tier})`),
    r.failed.length ? el("div", { className: "fail" }, `Failed: ${r.failed.join(", ")}`) : null,
    r.passed.length ? el("div", { className: "ok" }, `Passed: ${r.passed.join(", ")}`) : null,
    r.comment ? el("div", { className: "text" }, ...text(r.comment)) : el("div", { className: "muted" }, "Written evidence not found."));
}

function similar(s) {
  const tags = { added: "ins", removed: "del", same: "span" };
  const bad = s.state === "rejected" || s.state === "revoked";
  return el("details", { className: "card", open: bad && "" },
    el("summary", {}, el("span", { className: "text" }, ...text(s.title)), ` · ${Math.round(s.score * 100)}% similar · `,
      el("span", { className: bad ? "fail" : "" }, s.state)),
    s.changes
      ? el("pre", { className: "text" }, ...s.changes.map((c) => el(tags[c.op], {}, ...text(c.segments))))
      : el("p", { className: "muted" }, "Too long to compare here."));
}

function decision(view, warnings, label) {
  const box = el("section", { className: "decision" }, el("h2", {}, "Your decision"));
  const reload = el("button", { type: "button", onclick: () => run(reload, () => openSkill(view.id)) }, "Reload skill");
  if (view.decidable) {
    box.append(el("p", {}, view.decidable));
    return box;
  }
  const boxes = warnings.map((f) => el("input", { type: "checkbox", id: `ack-${f.id}`, value: f.id }));
  if (warnings.length) box.append(el("p", {}, "To approve, check each warning and tick it."));
  warnings.forEach((f, i) => box.append(el("div", { className: "finding" }, boxes[i],
    el("label", { for: `ack-${f.id}` }, el("strong", {}, label(f)), el("div", {}, f.detail)))));

  const act = (approve) => async () => {
    const mine = turn;
    const acknowledged = approve ? boxes.filter((b) => b.checked).map((b) => b.value) : [];
    const prepared = await api("decide/prepare", { item: view.id, account, approve, acknowledged });
    const result = await api("decide/finish", { ticket: prepared.ticket, signature: await sign(prepared) });
    if (mine === turn) show(result);
    await loadLists();
  };
  const approve = el("button", { type: "button", id: "approve", className: "main", onclick: () => run(approve, act(true)).then(update) }, "Approve");
  const reject = el("button", { type: "button", id: "reject", onclick: () => run(reject, act(false)) }, "Reject");
  const update = () => { approve.disabled = view.blockers.length > 0 || boxes.some((b) => !b.checked); };
  boxes.forEach((b) => b.addEventListener("change", update));
  update();

  view.blockers.forEach((problem) => box.append(el("p", { className: "fail" }, problem)));
  box.append(
    el("p", {}, "No warning does not mean that a skill is safe. Read the text above before you sign."),
    el("p", { className: "muted" }, "Your wallet must show this item ID: ", el("code", {}, view.id)),
    el("div", { className: "actions" }, approve, reject, reload));
  return box;
}

// ---------------------------------------------------------------- stopping and resuming

async function chooseApproved(skill) {
  select(key(skill));
  await loadApproved(skill);
}

async function loadApproved(skill) {
  const mine = turn;
  const view = await api("skill", { scope: skill.scope, contentHash: skill.contentHash, account });
  if (mine === turn) showApproved(view);
}

function showApproved(view) {
  if (view.opened) {
    show(view.opened, stopping(view));
    return;
  }
  const open = el("button", { type: "button", id: "read", onclick: () => run(open, async () => {
    const prepared = await api("open/prepare", { item: view.item, account });
    await api("open/finish", { ticket: prepared.ticket, signature: await sign(prepared) });
    await loadApproved(view);
  }) }, "Read skill");
  const readable = view.state !== "revoked" && !view.problem;
  fill($("skill"),
    el("h1", { className: "text" }, ...titleOf(view)),
    el("p", { className: "muted" }, `For "${view.scope}"`),
    readable ? el("p", {}, "The text is encrypted. Sign the request in your wallet to read it. This changes nothing.") : null,
    readable ? open : null,
    stopping(view));
  $("skill").focus();
}

const ACTIONS = { suspend: "Suspend", lift: "Lift suspension", revoke: "Revoke" };

function stopping(view) {
  const box = el("section", { className: "decision" }, el("h2", {}, "Use by agents"),
    el("p", { id: "state", className: view.state === "in use" ? "ok" : "fail" }, stateLine(view)),
    el("ul", { className: "history" }, ...view.history.map((h) => el("li", {}, h.by ? `${h.what} by ${short(h.by)}` : h.what))));
  if (view.problem) box.append(el("p", {}, view.problem));
  for (const { action, effect, needsReading, findings } of view.actions) {
    const boxes = findings.map((f) => el("input", { type: "checkbox", id: `ack-${action}-${f.id}`, value: f.id }));
    const button = el("button", { type: "button", id: action, onclick: () => run(button, async () => {
      const mine = turn;
      const acknowledged = boxes.filter((b) => b.checked).map((b) => b.value);
      const prepared = await api("withdraw/prepare", { scope: view.scope, contentHash: view.contentHash, account, action, acknowledged });
      const result = await api("withdraw/finish", { ticket: prepared.ticket, signature: await sign(prepared) });
      if (mine === turn) showApproved(result);
      await loadLists();
    }).then(update) }, ACTIONS[action]);
    const update = () => { button.disabled = needsReading || boxes.some((b) => !b.checked); };
    boxes.forEach((b) => b.addEventListener("change", update));
    update();
    box.append(el("div", { className: "card" }, el("p", {}, effect),
      needsReading ? el("p", { className: "fail" }, "Read the skill first.") : null,
      ...findings.map((f, i) => el("div", { className: "finding" }, boxes[i],
        el("label", { for: `ack-${action}-${f.id}` }, el("strong", {}, f.title), el("div", {}, f.detail)))),
      button));
  }
  if (view.actions.length) box.append(el("p", { className: "muted" }, "Your wallet must show the action you chose and this content hash: ", el("code", {}, view.contentHash)));
  const reload = el("button", { type: "button", onclick: () => run(reload, () => loadApproved(view)) }, "Reload");
  box.append(reload);
  return box;
}

// ---------------------------------------------------------------- start

$("connect").addEventListener("click", () => run($("connect"), async () => setAccount(await wallet("eth_requestAccounts"))));
$("refresh").addEventListener("click", () => run($("refresh"), async () => { if (account) await loadLists(); }));
if (window.ethereum && window.ethereum.on) window.ethereum.on("accountsChanged", (accounts) => run(null, () => setAccount(accounts)));
