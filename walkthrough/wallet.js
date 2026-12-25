"use strict";
// TEST ONLY: asks before the demo wallet signs, as a real wallet would.
(() => {
  const inner = window.ethereum.request;
  const row = (name, value) => {
    const line = document.createElement("div"), term = document.createElement("dt"), detail = document.createElement("dd");
    term.textContent = name;
    detail.textContent = String(value);
    line.append(term, detail);
    return line;
  };
  const NAMES = { KeyRequest: "Request to read", Decide: "Decision", Suspend: "Suspend", Revoke: "Revoke", Lift: "Lift suspension" };
  const SHOWN = ["purpose", "approve", "itemId", "contentHash", "policyId", "round"];

  window.ethereum.request = async (call) => {
    if (call.method !== "eth_signTypedData_v4") return inner(call);
    const { primaryType, message } = JSON.parse(call.params[1]);
    const box = document.createElement("dialog"), title = document.createElement("h2"), who = document.createElement("p");
    const list = document.createElement("dl"), yes = document.createElement("button"), no = document.createElement("button");
    box.id = "wallet";
    who.textContent = document.getElementById("demo-account").selectedOptions[0].textContent;
    title.textContent = `Sign: ${NAMES[primaryType] || primaryType}`;
    list.append(...SHOWN.filter((name) => name in message).map((name) => row(name, message[name])));
    yes.id = "wallet-sign";
    yes.textContent = "Sign";
    no.textContent = "Cancel";
    box.append(who, title, list, yes, no);
    document.body.append(box);
    box.showModal();
    const agreed = await new Promise((done) => {
      yes.addEventListener("click", () => done(true));
      no.addEventListener("click", () => done(false));
      box.addEventListener("cancel", () => done(false));
    });
    box.remove();
    if (!agreed) throw Object.assign(new Error("Cancelled"), { code: 4001 });
    return inner(call);
  };
})();
