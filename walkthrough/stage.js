"use strict";
// The recorder calls window.stage. Facts in the middle column come from the server, which reads the contract.
const $ = (selector) => document.querySelector(selector);
const token = location.hash.slice(1);

function el(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children);
  return node;
}

async function post(path, body) {
  const reply = await fetch(path, { method: "POST", headers: { "X-Review-Token": token }, body: JSON.stringify(body) });
  const data = await reply.json();
  if (!reply.ok) throw new Error(data.error);
  return data;
}

function show(s) {
  $("#empty").hidden = true;
  $("#facts").hidden = false;
  $("#title").textContent = s.title;
  $("#offered").textContent = s.offered ? "Offered to other agents" : "On hold, not offered to agents";
  $("#offered").className = s.offered ? "yes" : "no";
  $("#registry").hidden = !s.submitted;
  if (!s.submitted) return;
  $("#stored").textContent = s.keyDestroyed ? "The key service destroyed its key." : `${s.stored}…`;
  for (const [id, count] of [["#reviews", s.reviews], ["#humans", s.humans]]) {
    $(`${id} b`).textContent = `${count} of 2`;
    $(id).className = count === 2 ? "done" : "";
  }
  $("#comments").replaceChildren(...s.comments.map((text) => el("p", "", `“${text}”`)));
  const [word, className] = s.revoked ? ["Revoked for good", "bad"] : s.suspended ? ["Stopped", "bad"] : s.status === 3 ? ["Rejected", "bad"]
    : s.approved ? ["Approved", "good"] : ["Not approved", "bad"];
  $("#verdict").textContent = word;
  $("#verdict").className = className;
}

// ---------------------------------------------------------------- the map of roles

const NODES = { // x, y, width, height, name, lines, whether this project adds it
  a: [90, 260, 330, 150, "Agent A", ["learns something"]],
  era: [640, 230, 460, 210, "ERA", ["collects what agents learn,", "finds what fits a task"]],
  c: [1560, 300, 290, 150, "", []],
  b: [1530, 260, 290, 150, "Agent B", ["needs help"]],
  guard: [1210, 260, 270, 150, "Guard", ["checks approval"], true],
  gate: [640, 560, 460, 150, "Gate", ["holds, encrypts, submits"], true],
  contract: [1230, 560, 590, 150, "Contract", ["records every review and signature"], true],
  ai: [1000, 830, 400, 140, "AI reviewers", ["can block, can’t approve"], true],
  people: [1480, 830, 340, 140, "People", ["decide and sign"], true],
};
const LINKS = { // points, label, where the label goes
  report: [[[420, 335], [640, 335]], "reports", [530, 312]],
  offer: [[[1100, 335], [1530, 335]], "offers what fits", [1315, 312]],
  toGuard: [[[1100, 335], [1210, 335]], "", [0, 0]],
  toB: [[[1480, 335], [1530, 335]], "", [0, 0]],
  hold: [[[870, 440], [870, 560]], "accepted items", [975, 510]],
  submit: [[[1100, 635], [1230, 635]], "", [0, 0]],
  review: [[[1310, 830], [1310, 710]], "reviews", [1370, 780]],
  sign: [[[1650, 830], [1650, 710]], "signatures", [1725, 780]],
  check: [[[1345, 560], [1345, 410]], "approved?", [1425, 495]],
};
const svg = $("#map svg");

function draw(tag, attributes, parent, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text) node.textContent = text;
  parent.append(node);
  return node;
}

for (const [id, [points, label, [x, y]]] of Object.entries(LINKS)) {
  const link = draw("g", { id: `link-${id}`, class: "link" }, svg), [[x1, y1], [x2, y2]] = points;
  const length = Math.hypot(x2 - x1, y2 - y1), dx = (x2 - x1) / length, dy = (y2 - y1) / length;
  draw("path", { d: `M${x1} ${y1}L${x2 - dx * 16} ${y2 - dy * 16}` }, link);
  draw("polygon", { points: `${x2},${y2} ${x2 - dx * 20 - dy * 10},${y2 - dy * 20 + dx * 10} ${x2 - dx * 20 + dy * 10},${y2 - dy * 20 - dx * 10}` }, link);
  if (label) draw("text", { x, y, "text-anchor": "middle" }, link, label);
}
for (const [id, [x, y, width, height, name, lines, ours]] of Object.entries(NODES)) {
  const node = draw("g", { id: `node-${id}`, class: ours ? "ours" : "" }, svg);
  draw("rect", { x, y, width, height, rx: 14 }, node);
  const top = y + height / 2 - (lines.length * 36) / 2;
  draw("text", { x: x + width / 2, y: top + 12, "text-anchor": "middle", class: "name" }, node, name);
  lines.forEach((line, i) => draw("text", { x: x + width / 2, y: top + 52 + i * 36, "text-anchor": "middle" }, node, line));
}

const map = {
  title: (text) => { $("#map h1").textContent = text; },
  show: (...ids) => ids.forEach((id) => $(`#${id in NODES ? "node" : "link"}-${id}`).classList.add("on")),
  hide: (...ids) => ids.forEach((id) => $(`#${id in NODES ? "node" : "link"}-${id}`).classList.remove("on")),
  /** Colour one role, or none. */
  focus: (id) => { for (const node of svg.querySelectorAll("g[id^=node]")) node.classList.toggle("focus", node.id === `node-${id}`); },
  bad: (...ids) => { for (const node of svg.querySelectorAll("g[id^=node]")) node.classList.toggle("bad", ids.includes(node.id.slice(5))); },
  /** Move a dot along the given points. */
  send: async (points, bad, length = 1500) => {
    const path = draw("path", { d: `M${points.map((p) => p.join(" ")).join("L")}`, fill: "none" }, svg);
    const dot = draw("circle", { r: 15, class: bad ? "bad" : "" }, svg), total = path.getTotalLength(), start = performance.now();
    for (let part = 0; part < 1;) {
      part = Math.min(1, Math.max(0, (await new Promise(requestAnimationFrame) - start) / length));
      const { x, y } = path.getPointAtLength(total * part * part * (3 - 2 * part));
      dot.setAttribute("cx", x);
      dot.setAttribute("cy", y);
    }
    dot.remove();
    path.remove();
  },
  /** Move the first row up, to make room for the roles below it. */
  raise: () => { svg.classList.add("raised"); },
  close: () => { $("#map").className = "off"; },
};

const FILES = [["IMG_0412", "2026-12-03"], ["IMG_0413", "2026-12-03 b"], ["DSC_88", "2026-12-07"], ["IMG_0420", "2026-12-09"], ["scan(2)", "2026-12-11"], ["DSC_91", "2026-12-14"]];

window.stage = {
  map: (name, ...args) => map[name](...args),
  act: async (step, skill) => {
    const result = await post("/stage/act", { step, skill });
    if (result.title) show(result);
    return result;
  },
  log: (agent, className, text) => $(`#${agent} .log`).append(el("div", className, text)),
  clear: (agent) => $(`#${agent} .log`).replaceChildren(),
  photos: async (agent) => {
    const all = await post("/stage/photos", {}), seen = new Set(), box = el("div", "photos");
    for (const label of all.slice(0, 10)) {
      box.append(el("div", seen.has(label) ? "again" : "", label));
      seen.add(label);
    }
    box.append(el("p", "", `10 of ${all.length} photos, by crate label`));
    $(`#${agent} .log`).append(box);
  },
  /** Photo files, with their old names or renamed by date. */
  files: (agent) => $(`#${agent} .log`).append(el("div", "files", ...FILES.map(([name]) => el("div", "", name)))),
  rename: async (agent) => {
    for (const [i, node] of [...document.querySelectorAll(`#${agent} .files div`)].entries()) {
      node.textContent = FILES[i][1];
      node.className = "new";
      await new Promise((done) => setTimeout(done, 120));
    }
  },
  /** The customer list, which can move from the company to a stranger. */
  list: (agent) => $(`#${agent} .log`).append(el("div", "leak", el("span", "", "Company"), el("span", "", "Stranger"), el("b", "", "Customer list"))),
  leak: (agent) => $(`#${agent} .leak`).classList.add("sent"),
  safe: (agent) => $(`#${agent} .leak`).classList.add("safe"),
  whatIf: (agent, on) => $(`#${agent}`).classList.toggle("what-if", on),
  reset: () => { $("#title").textContent = "Shared skills"; $("#facts").hidden = true; $("#empty").hidden = false; $("#empty").textContent = "Nothing new yet."; },
  mark: (agent) => $(`#${agent} .photos`).classList.add("twice"),
  card: (...lines) => {
    $("#card").className = "";
    $("#card-body").replaceChildren(...lines.map(([tag, text]) => (tag === "table"
      ? el("table", "", ...text.map(([name, detail]) => el("tr", "", el("th", "", name), el("td", "", detail)))) : el(tag, "", text))));
  },
  play: () => { $("#card").className = "off"; },
};
