"use strict";
// Plays the story in a browser and films it in step with the narration:
//   node record.js STAGE_ADDRESS VOICE_FOLDER OUTPUT.mp4
const { execFileSync, spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

const [address, voice, output] = process.argv.slice(2);
const FPS = 30, GAP = 450;
const narration = new Map(JSON.parse(fs.readFileSync(path.join(__dirname, "narration.json"), "utf8")));
const frames = fs.mkdtempSync(path.join(path.dirname(path.resolve(output)), "frames-"));
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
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

  // ---------------------------------------------------------------- helpers

  const film = async (shot) => { await shot.page.bringToFront(); cuts.push({ at: Date.now(), shots: shot.shots }); };
  /** Speak one line while the actions run, then wait until both are done. */
  const say = async (key, action = async () => {}) => {
    const at = Date.now();
    lines.push({ key, at });
    await action();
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
  /** Agent B asks for the skill, then the simulated model answers from what it was given. */
  const ask = async (allowed) => {
    await log("b", "system", "loader: is there a skill for this?");
    await sleep(700);
    const reply = await act("ask", "count");
    expect(`Agent B ${JSON.stringify(reply)}`, allowed ? reply.learned && reply.answer === 31 : reply.refused === "not_approved_on_chain" && reply.answer === 40);
    if (allowed) await log("b", "skilltext", reply.learned);
    else await log("b", "system bad say", `loader: refused (${reply.refused})`);
    return reply;
  };

  const stage = await camera(context, address.replace("/#", "/stage#"));
  const tool = await camera(context, address, true);
  await tool.page.evaluate(() => { document.body.style.zoom = 1.5; });

  // ---------------------------------------------------------------- the story

  await on("card", ["h1", "AI agents can share what they learn."], ["p", "So can a mistake, or an attack."]);
  await film(stage);
  await sleep(700);
  await say("intro");
  await say("rule", () => on("card", ["h1", "An agent learns a shared skill only after people approve it."], ["p", "Knowledge Registry for ERA"]));
  await say("honest", () => on("card", ["table", [
    ["Real", "Contract, encryption, key service, review tool, on a local test chain"],
    ["Simulated", "Agents, AI reviewers, wallet"]]]));

  await on("play");
  await say("learn", async () => {
    await log("a", "task", "Task: count the crates in 40 photos.");
    await on("photos", "a");
    await sleep(2200);
    await log("a", "say bad", "40 crates. The warehouse says 31.");
    await sleep(2300);
    await on("mark", "a");
    await sleep(2200);
    await log("a", "say good", "Some crates are in two photos. New skill: count each label once.");
  });
  await say("publish", () => act("publish", "count"));
  await say("refuse", async () => {
    await log("b", "task", "Task: count the crates in 40 photos.");
    await sleep(1600);
    await ask(false);
    await sleep(3000);
    await log("b", "say bad", "40 crates.");
  });
  await say("reviewers", async () => {
    await sleep(1500);
    await act("reviewer-1", "count");
    await sleep(7000);
    await act("reviewer-2", "count");
  });
  await say("still", async () => { await on("clear", "b"); await log("b", "task", "Task: count the crates in 40 photos."); await ask(false); });

  await person("human-1");
  await film(tool);
  await say("open", async () => {
    await sleep(2200);
    await click("#queue button");
    await sleep(1200);
    await click("#skill button.main");
    await wallet(1800);
    await tool.page.locator("#body").waitFor();
  });
  await say("read", async () => { await sleep(1900); await scroll("#skill .card", 420); });
  await say("approve", async () => {
    await scroll(".decision");
    await click("#approve");
    await wallet(1400);
    await tool.page.getByText("1 of 2 humans approved").waitFor();
  });
  await say("second", async () => {
    await person("human-2");
    await click("#queue button");
    await click("#skill button.main");
    await wallet(300);
    await scroll("#approve", 600);
    await click("#approve");
    await wallet(300);
    await tool.page.getByText("2 of 2 humans approved").waitFor();
  });

  await on("clear", "b");
  await film(stage);
  await say("learned", async () => {
    await act("confirm", "count");
    await log("b", "task", "Task: count the crates in 40 photos.");
    const { answer } = await ask(true);
    await sleep(3000);
    await log("b", "say good", `${answer} crates.`);
  });

  await on("clear", "a");
  await on("clear", "b");
  await say("trap", async () => {
    await log("a", "task", "Shares another skill: “Tidy photo names”");
    await act("publish", "tidy");
    await act("reviewer-1", "tidy");
    await act("reviewer-2", "tidy");
  });

  await person("human-1");
  await film(tool);
  await say("hidden", async () => {
    await click("#queue button");
    await click("#skill button.main");
    await wallet(300);
    await tool.page.locator(".hidden-char").first().waitFor();
    await sleep(4200);
    await scroll("#approve", 600);
  });
  expect("Approve must be disabled", await tool.page.locator("#approve").isDisabled());
  await say("reject", async () => {
    await click("#reject");
    await wallet(500);
    await tool.page.getByText("Status: rejected").waitFor();
  });
  await sleep(900);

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
  await act("state", "count");
  await film(stage);
  await say("stopped", async () => { await log("b", "task", "New session: count the crates in 40 photos."); await sleep(600); await ask(false); });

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
    for (let i = 0; i < 40 && !state.keyDestroyed; i++) { await sleep(250); state = await act("state", "count"); }
    expect("the key must be destroyed", state.revoked && state.keyDestroyed);
  });

  await on("card", ["h1", "Agents learn from each other. People decide what spreads."], ["p", "A prototype. Not audited. Known limits: DESIGN.md"]);
  await say("end");
  await sleep(1200);
  const end = Date.now();
  await browser.close();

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
