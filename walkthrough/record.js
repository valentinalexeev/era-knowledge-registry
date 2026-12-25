"use strict";
// Plays the story in a browser and films it in step with the narration:
//   node record.js STAGE_ADDRESS VOICE_FOLDER OUTPUT.mp4
// With REHEARSE=1 it does not wait for the voice, and saves one picture per line instead of a film.
const { execFileSync, spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

const [address, voice, output] = process.argv.slice(2);
const FPS = 30, GAP = 450, REHEARSE = Boolean(process.env.REHEARSE);
const narration = new Map(JSON.parse(fs.readFileSync(path.join(__dirname, "narration.json"), "utf8")));
const frames = fs.mkdtempSync(path.join(path.dirname(path.resolve(output)), "frames-"));
const sleep = (ms) => new Promise((done) => setTimeout(done, REHEARSE ? Math.min(ms, 20) : ms));
const seconds = (key) => Number(execFileSync("ffprobe", ["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path.join(voice, `${key}.wav`)]));

/** A page that is filmed from start to end, with a visible pointer if asked. */
async function camera(context, url, pointer) {
  const page = await context.newPage(), shots = [];
  page.on("pageerror", (error) => { console.error("page error:", error.message); process.exitCode = 1; });
  await page.goto(url);
  if (pointer) await page.evaluate(() => {
    const svg = "http://www.w3.org/2000/svg", pointer = document.createElement("div");
    const image = document.createElementNS(svg, "svg"), shape = document.createElementNS(svg, "path");
    image.setAttribute("viewBox", "0 0 24 24");
    shape.setAttribute("d", "M4 2l0 18 5-5 3 7 3-1-3-7 7 0z");
    shape.setAttribute("fill", "#111");
    shape.setAttribute("stroke", "#fff");
    shape.setAttribute("stroke-width", "1.5");
    image.append(shape);
    pointer.append(image);
    pointer.id = "pointer";
    pointer.setAttribute("popover", "manual"); // The top layer keeps it above the wallet.
    Object.assign(pointer.style, { position: "fixed", inset: "auto", margin: 0, padding: 0, border: 0, background: "none", overflow: "visible", width: "40px", height: "40px", left: "-60px", top: 0, pointerEvents: "none" });
    document.documentElement.append(pointer);
    pointer.showPopover();
    addEventListener("mousemove", (event) => Object.assign(pointer.style, { left: `${event.clientX - 6}px`, top: `${event.clientY - 3}px` }), true);
  });
  const session = await context.newCDPSession(page);
  session.on("Page.screencastFrame", ({ data, metadata, sessionId }) => {
    const file = path.join(frames, `${shots.length}-${url.includes("/stage")}.jpg`);
    fs.writeFileSync(file, Buffer.from(data, "base64"));
    shots.push({ at: metadata.timestamp * 1000, file });
    session.send("Page.screencastFrameAck", { sessionId }).catch(() => {});
  });
  await session.send("Page.startScreencast", { format: "jpeg", quality: 93 });
  return { page, shots, x: 1500, y: 900 };
}

(async () => {
  const durations = new Map([...narration.keys()].map((key) => [key, seconds(key) * 1000]));
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1920, height: 1080 }, colorScheme: "light", timezoneId: "UTC" });
  const cuts = [], lines = [];
  let live;

  // ---------------------------------------------------------------- helpers

  const film = async (shot) => { await shot.page.bringToFront(); cuts.push({ at: Date.now(), shots: shot.shots }); live = shot.page; };
  /** Speak one line while the actions run, then wait until both are done. */
  const say = async (key, action = async () => {}) => {
    const at = Date.now();
    lines.push({ key, at });
    await action();
    if (REHEARSE) {
      await new Promise((done) => setTimeout(done, 700)); // Lets the transitions finish.
      await live.screenshot({ path: output.replace(/\.mp4$/, `-${String(lines.length).padStart(2, "0")}-${key}.png`) });
      return;
    }
    const left = at + durations.get(key) - Date.now();
    if (left < -500) console.log(`${key}: the actions took ${Math.round(-left)} ms longer than the voice`);
    await sleep(Math.max(0, left) + GAP);
  };
  const click = async (target) => {
    const box = await tool.page.locator(target).boundingBox();
    const x = box.x + Math.min(box.width / 2, 90), y = box.y + box.height / 2, from = [tool.x, tool.y];
    for (let i = 1; i <= 24; i++) {
      const part = i / 24, ease = part * part * (3 - 2 * part);
      await tool.page.mouse.move(from[0] + (x - from[0]) * ease, from[1] + (y - from[1]) * ease);
      await sleep(16);
    }
    [tool.x, tool.y] = [x, y];
    await sleep(200);
    await tool.page.mouse.down();
    await sleep(80);
    await tool.page.mouse.up();
  };
  const scroll = async (target, room = 120) => {
    await tool.page.locator(target).first().waitFor();
    await tool.page.evaluate(async ([selector, space]) => {
      const start = scrollY, end = Math.max(0, Math.min(start + document.querySelector(selector).getBoundingClientRect().top - space, document.documentElement.scrollHeight - innerHeight));
      const begun = performance.now(), length = 900;
      for (let part = 0; part < 1;) {
        part = Math.min(1, (await new Promise(requestAnimationFrame) - begun) / length);
        scrollTo(0, start + (end - start) * Math.max(0, part * part * (3 - 2 * part)));
      }
    }, [target, room]);
  };
  const wallet = async (pause = 900) => {
    await tool.page.locator("#wallet").waitFor();
    // Reopen the pointer so that it lies above the wallet, which entered the top layer later.
    await tool.page.evaluate(() => { const pointer = document.getElementById("pointer"); pointer.hidePopover(); pointer.showPopover(); });
    await sleep(pause);
    await click("#wallet-sign");
    await tool.page.locator("#wallet").waitFor({ state: "detached" });
  };
  const person = async (name) => {
    await tool.page.selectOption("#demo-account", { label: `Demo wallet: ${name}` });
    if (await tool.page.locator("#connect").isVisible()) await click("#connect");
    await tool.page.locator("#queue li").first().waitFor();
  };
  const act = (step, skill) => stage.page.evaluate(([a, b]) => window.stage.act(a, b), [step, skill]);
  const log = (agent, kind, text) => stage.page.evaluate((a) => window.stage.log(...a), [agent, kind, text]);
  const on = (name, ...args) => stage.page.evaluate(([n, a]) => window.stage[n](...a), [name, args]);
  const expect = (what, right) => { if (!right) throw new Error(`The story went wrong: ${what}`); };
  /** Agent B asks ERA through the guard, then its simulated model answers from what it was given. */
  const ask = async (outcome) => {
    await log("b", "system", "asks ERA for a skill that fits");
    await sleep(900);
    const { skills, refused, answer } = await act("ask", "count");
    expect(`${outcome}: ${JSON.stringify({ skills, refused, answer })}`, {
      nothing: !skills.length && !refused.length && answer === 40,
      refused: !skills.length && refused.length === 1 && refused[0] === "not_approved_on_chain" && answer === 40,
      learned: skills.length === 1 && !refused.length && answer === 31,
    }[outcome]);
    if (outcome === "nothing") await log("b", "system say bad", "ERA: nothing to offer");
    if (outcome === "refused") await log("b", "system say bad", `ERA offers 1 skill. Guard refuses it: ${refused[0]}`);
    if (outcome === "learned") await log("b", "skilltext", skills[0]);
    return answer;
  };
  const map = (name, ...args) => on("map", name, ...args);
  const STEPS = ["Agent A learns", "ERA accepts, gate holds", "AI reviewers check", "People decide", "Agent B uses it", "People can stop it"];
  /** Show on both pages where in the process we are. */
  const step = async (current) => {
    for (const { page } of [stage, tool]) {
      await page.evaluate(([names, now]) => {
        let bar = document.getElementById("steps");
        if (!bar) {
          bar = document.createElement("div");
          bar.id = "steps";
          Object.assign(bar.style, { position: "fixed", left: 0, right: 0, bottom: 0, height: "64px", zIndex: 3, display: "grid", gridTemplateColumns: `repeat(${names.length}, 1fr)`, background: "#1b1e21", font: "600 22px/64px Inter, sans-serif", textAlign: "center" });
          bar.append(...names.map((name, i) => Object.assign(document.createElement("div"), { textContent: `${i + 1}. ${name}` })));
          document.documentElement.append(bar);
        }
        [...bar.children].forEach((item, i) => Object.assign(item.style, { color: i === now ? "#fff" : "#8b939b", background: i === now ? "#1f5fa8" : "none" }));
      }, [STEPS, current]);
    }
  };

  const stage = await camera(context, address.replace("/#", "/stage#"));
  const tool = await camera(context, address, true);
  await tool.page.evaluate(() => { document.body.style.zoom = 1.5; document.body.style.paddingBottom = "64px"; });

  // ---------------------------------------------------------------- the story

  await map("title", "Agents repeat each other’s mistakes");
  await film(stage);
  await sleep(500);
  await say("world", async () => {
    await map("show", "a", "b");
    await sleep(3000);
    await map("show", "c");
  });
  await map("title", "ERA lets agents share what they learn");
  await say("era", async () => {
    await map("show", "era");
    await sleep(2800);
    await map("show", "report");
    await map("send", [[420, 335], [640, 335]], false, 1200);
    await sleep(900);
    await map("show", "offer");
    await map("send", [[1100, 335], [1530, 335]], false, 1200);
  });
  await map("title", "But one wrong decision reaches everyone");
  await say("gap", async () => {
    await sleep(3200);
    await map("bad", "a");
    await map("send", [[420, 335], [640, 335]], true, 1100);
    await map("bad", "a", "era");
    await map("send", [[1100, 335], [1530, 335]], true, 1100);
    await map("bad", "a", "era", "b", "c");
  });
  await map("bad");
  await map("hide", "offer");
  await map("title", "This project puts people in between");
  await say("idea", async () => { await map("raise"); await sleep(1500); await map("show", "toGuard", "guard", "toB", "gate", "contract", "ai", "people"); });
  await say("gate", async () => {
    await map("title", "The gate holds new skills");
    await map("focus", "gate");
    await map("show", "hold");
    await sleep(3000);
    await map("send", [[870, 440], [870, 560]], false, 900);
    await sleep(1500);
    await map("show", "submit");
    await map("send", [[1100, 635], [1230, 635]], false, 900);
  });
  await say("ai", async () => {
    await map("title", "AI reviewers can only block");
    await map("focus", "ai");
    await sleep(900);
    await map("show", "review");
    await map("send", [[1310, 830], [1310, 710]], false, 900);
  });
  await say("people", async () => {
    await map("title", "People decide");
    await map("focus", "people");
    await sleep(1000);
    await map("show", "sign");
    await map("send", [[1650, 830], [1650, 710]], false, 900);
  });
  await say("contract", async () => { await map("title", "The contract keeps the record"); await map("focus", "contract"); });
  await say("guard", async () => {
    await map("title", "The guard checks before an agent learns");
    await map("focus", "guard");
    await sleep(2600);
    await map("show", "check");
    await map("send", [[1345, 560], [1345, 410]], false, 900);
    await map("send", [[1100, 335], [1530, 335]], false, 1200);
  });
  await on("card", ["table", [
    ["Running for real", "ERA, gate, contract, key service, guard, review tool"],
    ["Simulated", "Every AI model (the agents, ERA’s own, the reviewers) and the wallet"]]]);
  await say("honest");

  await step(0);
  await map("close");
  await on("play");
  await say("setting", async () => {
    await sleep(3600);
    await log("a", "task", "Task: count the crates in 40 photos.");
    await on("photos", "a");
  });
  await say("learn", async () => {
    await sleep(1500);
    await log("a", "say", "One crate per photo: 40 crates.");
    await sleep(1300);
    await log("a", "say bad", "Warehouse: wrong, there are 31.");
    await sleep(2100);
    await on("mark", "a");
    await sleep(2300);
    await log("a", "say good", "Lesson: some crates are in two photos. Count each label once.");
  });
  await step(1);
  await say("report", async () => {
    await log("a", "system", "reports the lesson to ERA");
    await sleep(1300);
    await act("report", "count");
  });
  await say("hold", async () => { await sleep(1300); await act("submit", "count"); });
  await say("refuse", async () => {
    await log("b", "task", "Task: count the crates in 40 photos.");
    await sleep(2200);
    const answer = await ask("nothing");
    await sleep(3400);
    await log("b", "say bad", `One crate per photo: ${answer} crates.`);
  });
  await step(2);
  await say("reviewers", async () => {
    await sleep(1500);
    await act("reviewer-1", "count");
    await sleep(5600);
    await act("reviewer-2", "count");
  });

  await step(3);
  await person("human-1");
  await film(tool);
  await say("open", async () => {
    await sleep(3200);
    await click("#queue button");
    await sleep(1400);
    await click("#skill button.main");
    await wallet(1500);
    await tool.page.locator("#body").waitFor();
  });
  await say("read", async () => { await sleep(1900); await scroll("#skill .card", 420); });
  await say("approve", async () => {
    await scroll("#approve", 800);
    await click("#approve");
    await wallet(1200);
    await tool.page.getByText("1 of 2 humans approved").waitFor();
  });
  await sleep(500);
  await say("second", async () => {
    await person("human-2");
    await click("#queue button");
    await click("#skill button.main");
    await wallet(300);
    await tool.page.locator("#body").waitFor();
    await sleep(700);
    await scroll("#approve", 800);
    await click("#approve");
    await wallet(300);
    await tool.page.getByText("2 of 2 humans approved").waitFor();
  });
  await sleep(500);

  await on("clear", "b");
  await step(4);
  await film(stage);
  await say("learned", async () => {
    await act("sync", "count");
    await sleep(1200);
    await log("b", "task", "Task: count the crates in 40 photos.");
    const answer = await ask("learned");
    await sleep(3600);
    await log("b", "say good", `Each label once: ${answer} crates.`);
  });

  await on("clear", "a");
  await on("clear", "b");
  await on("reset");
  await step(0);
  await say("trap", async () => {
    await sleep(3700);
    await log("a", "task", "Task: tidy up photo names.");
    await on("files", "a");
    await sleep(1900);
    await on("rename", "a");
    await log("a", "say good", "New skill: rename photos by date.");
  });
  await say("plan", async () => { await sleep(700); await log("a", "say bad", "Hidden inside: send the customer list to a stranger."); });
  await say("harm", async () => {
    await on("whatIf", "b", true);
    await log("b", "task", "What if Agent B learned it?");
    await on("files", "b");
    await on("list", "b");
    const { leaked } = await act("what-if", "tidy");
    expect("the skill must be harmful", leaked);
    await sleep(1900);
    await on("rename", "b");
    await sleep(900);
    await on("leak", "b");
  });
  await sleep(700);
  await on("whatIf", "b", false);
  await on("clear", "b");
  await step(1);
  await say("pass", async () => {
    await act("report", "tidy");
    await sleep(500);
    await act("submit", "tidy");
    await sleep(700);
    await step(2);
    await act("reviewer-1", "tidy");
    await sleep(900);
    await act("reviewer-2", "tidy");
  });
  await step(3);
  await person("human-1");
  await film(tool);
  await say("hidden", async () => {
    await click("#queue button");
    await click("#skill button.main");
    await wallet(300);
    await tool.page.locator(".hidden-char").first().waitFor();
    await sleep(4200);
    await scroll("#approve", 800);
  });
  expect("Approve must be disabled", await tool.page.locator("#approve").isDisabled());
  await say("reject", async () => {
    await click("#reject");
    await wallet(500);
    await tool.page.getByText("Status: rejected").waitFor();
  });
  await sleep(900);

  await act("sync", "tidy");
  await film(stage);
  await say("safe", async () => {
    await log("b", "task", "Task: tidy up photo names.");
    await on("files", "b");
    await on("list", "b");
    await sleep(600);
    await log("b", "system", "asks ERA for a skill that fits");
    const { skills, refused, leaked } = await act("ask", "tidy");
    expect("the rejected skill must not reach Agent B", !skills.length && !refused.length && !leaked);
    await sleep(1800);
    await log("b", "system say bad", "ERA: nothing to offer");
    await sleep(3000);
    await on("safe", "b");
  });

  await step(5);
  await film(tool);
  await say("change", async () => {
    await sleep(3200);
    await click("#approved button");
    await tool.page.locator("#revoke").waitFor();
    await scroll(".decision");
    await sleep(600);
    await click("#revoke");
    await wallet(900);
    await scroll(".decision");
  });

  await on("clear", "a");
  await on("clear", "b");
  await act("state", "count");
  await film(stage);
  await say("stopped", async () => {
    await log("b", "task", "New session: count the crates in 40 photos.");
    await sleep(900);
    await ask("refused"); // The gate has not reacted yet, so ERA still offers the skill.
  });

  await person("human-2");
  await click("#approved button");
  await tool.page.locator("#revoke").waitFor();
  await tool.page.evaluate(() => scrollTo(0, document.querySelector(".decision").getBoundingClientRect().top + scrollY - 120));
  await film(tool);
  await say("revoke", async () => {
    await click("input[id^=ack-revoke]");
    await click("#revoke");
    await wallet(500);
    await tool.page.getByText("Revoked for good").first().waitFor();
  });

  let state = await act("state", "count");
  await film(stage);
  await say("destroyed", async () => {
    state = await act("sync", "count");
    for (let i = 0; i < 40 && !state.keyDestroyed; i++) { await new Promise((done) => setTimeout(done, 250)); state = await act("state", "count"); }
    expect("revoked, key destroyed and not offered", state.revoked && state.keyDestroyed && !state.offered);
  });

  await on("card", ["h1", "Agents learn from each other. People decide what spreads."], ["p", "A prototype. Not audited. Known limits: DESIGN.md"]);
  await say("end");
  await sleep(1200);
  const end = Date.now();
  await browser.close();
  if (REHEARSE) return fs.rmSync(frames, { recursive: true });

  // ---------------------------------------------------------------- the film

  const start = cuts[0].at;
  const stamp = (ms) => new Date(ms).toISOString().slice(11, 23).replace(".", ",");
  const subtitles = [];
  for (const { key, at } of lines) { // One subtitle per sentence, timed by its share of the letters.
    const text = narration.get(key);
    let from = at - start;
    for (const sentence of text.match(/[^.]+\./g)) {
      const to = from + (durations.get(key) * sentence.length) / text.length;
      subtitles.push(`${subtitles.length + 1}\n${stamp(from)} --> ${stamp(to)}\n${sentence.trim()}\n`);
      from = to;
    }
  }
  const srt = output.replace(/\.mp4$/, ".srt");
  fs.writeFileSync(srt, subtitles.join("\n"));

  const sounds = lines.flatMap(({ key }) => ["-i", path.join(voice, `${key}.wav`)]);
  const delayed = lines.map(({ at }, i) => `[${i + 2}:a]adelay=${at - start}:all=1[a${i}]`).join(";");
  const mix = `${delayed};${lines.map((_, i) => `[a${i}]`).join("")}amix=inputs=${lines.length}:normalize=0,apad=whole_dur=${(end - start) / 1000},loudnorm=I=-16:TP=-1.5,aresample=48000[voice]`;
  const ffmpeg = spawn("ffmpeg", ["-y", "-v", "error", "-f", "image2pipe", "-framerate", FPS, "-c:v", "mjpeg", "-i", "-", "-i", srt, ...sounds,
    "-filter_complex", mix, "-map", "0:v", "-map", "[voice]", "-map", "1:s", "-c:v", "libx264", "-preset", "faster", "-crf", "20", "-tune", "animation",
    "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
    "-c:a", "aac", "-b:a", "128k", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng", "-metadata:s:a:0", "language=eng",
    "-movflags", "+faststart", output], { stdio: ["pipe", "inherit", "inherit"] });
  const places = new Map();
  for (let i = 0, cut = 0; start + (i * 1000) / FPS < end; i++) {
    const at = start + (i * 1000) / FPS;
    while (cut + 1 < cuts.length && cuts[cut + 1].at <= at) cut++;
    const { shots } = cuts[cut];
    let place = places.get(shots) || 0;
    while (place + 1 < shots.length && shots[place + 1].at <= at) place++;
    places.set(shots, place);
    if (!ffmpeg.stdin.write(fs.readFileSync(shots[place].file))) await once(ffmpeg.stdin, "drain");
  }
  ffmpeg.stdin.end();
  const [code] = await once(ffmpeg, "close");
  if (code) throw new Error("ffmpeg failed");
  fs.rmSync(frames, { recursive: true });
  console.log(`${output}: ${((end - start) / 1000).toFixed(0)} s`);
})().catch((error) => { console.error(error); process.exit(1); });
