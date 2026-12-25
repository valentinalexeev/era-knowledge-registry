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
  $("#stored").textContent = `${s.stored}…`;
  $("#hash").textContent = s.hash;
  for (const [id, count] of [["#reviews", s.reviews], ["#humans", s.humans]]) {
    $(`${id} b`).textContent = `${count} of 2`;
    $(id).className = count === 2 ? "done" : "";
  }
  $("#comments").replaceChildren(...s.comments.map((text) => el("p", "", `“${text}”`)));
  const [word, className] = s.revoked ? ["Revoked for good", "bad"] : s.suspended ? ["Stopped", "bad"] : s.status === 3 ? ["Rejected", "bad"]
    : s.approved ? ["Approved", "good"] : ["Not approved", "bad"];
  $("#verdict").textContent = word;
  $("#verdict").className = className;
  $("#key").textContent = s.keyDestroyed ? "The key service has destroyed the key." : s.approved ? "The key service gives the key to approved readers." : "The key service holds the key back.";
}

window.stage = {
  act: async (step, skill) => {
    const result = await post("/stage/act", { step, skill });
    if (step !== "ask") show(result);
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
  mark: (agent) => $(`#${agent} .photos`).classList.add("twice"),
  card: (...lines) => {
    $("#card").className = "";
    $("#card-body").replaceChildren(...lines.map(([tag, text]) => (tag === "table"
      ? el("table", "", ...text.map(([name, detail]) => el("tr", "", el("th", "", name), el("td", "", detail)))) : el(tag, "", text))));
  },
  play: () => { $("#card").className = "off"; },
};
