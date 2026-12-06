// Local demo builds: how a "running" row is finished from the job folder, and how a run is claimed and started.
import assert from "node:assert/strict";
import { chmod, mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
import { register } from "node:module";
import { tmpdir } from "node:os";
import path from "node:path";
import { beforeEach, test } from "node:test";

register("./helpers/typescript-loader.mjs", import.meta.url, { data: { mocks: {
  "@/src/db": `data:text/javascript,${encodeURIComponent("export function getDb() { return globalThis.__fakeDb; }")}`,
} } });

const {
  START_GRACE_MS,
  contentModelChoices,
  defaultContentModel,
  demoJobRow,
  demoVariants,
  designOptionsFromDemo,
  readDemoReport,
  settlement,
  settleDemo,
  startDemoBuild,
  variantsOf,
} = await import("../src/lib/demo-site.ts");

const ID = "3f2b8c1e-7a4d-4e5f-9b6a-1c2d3e4f5a6b";
const NOTES = JSON.stringify({ version: 1, answers: { organizationName: "Org" }, attachments: [], organizationId: "o", jobId: "j" });

/** Records every update's values; `returning` resolves to `rows`. */
function fakeDb(rows = []) {
  const updates = [];
  const chain = {
    update: () => chain,
    set: (values) => { updates.push(values); return chain; },
    where: () => chain,
    returning: () => Promise.resolve(rows),
    then: (resolve, reject) => Promise.resolve([]).then(resolve, reject),
  };
  return { db: chain, updates };
}

let root;
beforeEach(async () => {
  root = await mkdtemp(path.join(tmpdir(), "demo-sites-"));
  process.env.DEMO_SITES_DIR = root;
});

const started = new Date("2026-11-13T12:00:00Z");
const later = new Date(started.getTime() + START_GRACE_MS + 1);

test("a result written after the run started finishes the row", () => {
  const ok = { status: "succeeded", url: "http://localhost:5000", finished_at: later.toISOString() };
  assert.deepEqual(settlement(started, ok, false, later), { demoStatus: "succeeded", demoUrl: "http://localhost:5000", demoError: null });
  const bad = { status: "failed", error: "no valid design spec", finished_at: later.toISOString() };
  assert.deepEqual(settlement(started, bad, true, later), { demoStatus: "failed", demoUrl: null, demoError: "no valid design spec" });
});

test("a result from an earlier run is ignored", () => {
  const stale = { status: "succeeded", url: "http://localhost:1", finished_at: "2026-11-01T00:00:00Z" };
  assert.equal(settlement(started, stale, true, later), null);
});

test("a young run is never declared dead, an old one is once its process is gone", () => {
  assert.equal(settlement(started, null, false, new Date(started.getTime() + 5_000)), null);
  assert.equal(settlement(started, null, true, later), null);
  assert.equal(settlement(started, null, false, later).demoStatus, "failed");
});

test("settleDemo writes the outcome of a finished run and leaves other rows alone", async () => {
  const { db, updates } = fakeDb();
  globalThis.__fakeDb = db;
  const dir = path.join(root, ID);
  await mkdir(dir);
  await writeFile(path.join(dir, "result.json"), JSON.stringify({ status: "succeeded", url: "http://localhost:7", finished_at: new Date().toISOString() }));
  const row = { id: ID, demoStatus: "running", demoUrl: null, demoError: null, demoStartedAt: new Date(Date.now() - 1000) };
  assert.equal((await settleDemo(row)).demoUrl, "http://localhost:7");
  assert.equal(updates.length, 1);
  const done = { ...row, demoStatus: "succeeded" };
  assert.equal(await settleDemo(done), done);
  assert.equal(updates.length, 1);
});

test("the finished run's variants are read from the job folder, only while they match the row", async () => {
  const variants = [{ family: "classic", url: "http://localhost:8" }, { family: "bold", url: "http://localhost:9" }];
  assert.deepEqual(variantsOf({ status: "succeeded", variants: [...variants, { family: 3 }, null] }), variants);
  assert.deepEqual(variantsOf({ status: "succeeded" }), []);
  const dir = path.join(root, ID);
  await mkdir(dir);
  await writeFile(path.join(dir, "result.json"), JSON.stringify({ status: "succeeded", url: "http://localhost:9", variants, finished_at: new Date().toISOString() }));
  const row = { id: ID, demoStatus: "succeeded", demoUrl: "http://localhost:9", demoError: null, demoStartedAt: new Date() };
  assert.deepEqual(demoVariants(row), variants);
  assert.deepEqual(demoVariants({ ...row, demoUrl: "http://localhost:1" }), []); // an older row than the folder
  assert.deepEqual(demoVariants({ ...row, demoStatus: "running" }), []);
  delete process.env.DEMO_SITES_DIR;
  assert.deepEqual(demoVariants(row), []);
});

test("a second click while a build is running is refused", async () => {
  globalThis.__fakeDb = fakeDb([]).db; // the conditional claim matched no row
  assert.equal(await startDemoBuild(ID), "busy");
});

test("without DEMO_SITES_DIR the button does nothing", async () => {
  delete process.env.DEMO_SITES_DIR;
  assert.equal(await startDemoBuild(ID), "unavailable");
});

test("a claimed run starts detached, reads intake.json, and never sees the console's secrets (only the model key)", async () => {
  const { db } = fakeDb([{ notes: NOTES }]);
  globalThis.__fakeDb = db;
  const seen = path.join(root, "seen.txt");
  const fake = path.join(root, "fake-python.sh");
  await writeFile(fake, `#!/bin/sh\n{ cat; echo; echo "DB=\${DATABASE_URL:-unset} OLLAMA=\${OLLAMA_HOST:-unset} KEY=\${ANTHROPIC_API_KEY:-unset}"; } > ${seen}\n`);
  await chmod(fake, 0o755);
  process.env.AGENT_PYTHON = fake;
  process.env.DATABASE_URL = "postgresql://platform-db";
  process.env.OLLAMA_HOST = "http://localhost:11434";
  process.env.ANTHROPIC_API_KEY = "test-key";
  try {
    assert.equal(await startDemoBuild(ID), "started");
  } finally {
    delete process.env.AGENT_PYTHON;
    delete process.env.DATABASE_URL;
    delete process.env.OLLAMA_HOST;
    delete process.env.ANTHROPIC_API_KEY;
  }
  assert.match(await readFile(path.join(root, ID, "run.pid"), "utf8"), /^\d+\n$/);
  let output = "";
  for (let i = 0; i < 200 && !output.includes("DB="); i++) { // up to 10s: the detached child may start slowly on a busy machine
    await new Promise((r) => setTimeout(r, 50));
    output = await readFile(seen, "utf8").catch(() => "");
  }
  assert.ok(output.startsWith(NOTES));
  assert.match(output, /DB=unset OLLAMA=http:\/\/localhost:11434 KEY=test-key/);
});

test("an intake without saved answers fails instead of starting", async () => {
  const { db, updates } = fakeDb([{ notes: "plain text notes" }]);
  globalThis.__fakeDb = db;
  assert.equal(await startDemoBuild(ID), "failed");
  assert.equal(updates.at(-1).demoStatus, "failed");
});

test("the chosen content model is passed to the run", async () => {
  globalThis.__fakeDb = fakeDb([{ notes: NOTES }]).db;
  const seen = path.join(root, "args.txt");
  const fake = path.join(root, "fake-python-args.sh");
  await writeFile(fake, `#!/bin/sh\necho "$@" > ${seen}\n`);
  await chmod(fake, 0o755);
  process.env.AGENT_PYTHON = fake;
  try {
    assert.equal(await startDemoBuild(ID, "anthropic"), "started");
  } finally {
    delete process.env.AGENT_PYTHON;
  }
  let output = "";
  for (let i = 0; i < 200 && !output; i++) {
    await new Promise((r) => setTimeout(r, 50));
    output = await readFile(seen, "utf8").catch(() => "");
  }
  assert.match(output, /--content-provider anthropic\n$/);
});

test("Claude is offered only with an API key; the default falls back to the local model", () => {
  const saved = { key: process.env.ANTHROPIC_API_KEY, provider: process.env.AGENT_CONTENT_PROVIDER };
  try {
    delete process.env.ANTHROPIC_API_KEY;
    process.env.AGENT_CONTENT_PROVIDER = "anthropic";
    assert.equal(contentModelChoices().find((c) => c.value === "anthropic").available, false);
    assert.equal(defaultContentModel(), "ollama");
    process.env.ANTHROPIC_API_KEY = "test-key";
    assert.equal(defaultContentModel(), "anthropic");
    process.env.AGENT_CONTENT_PROVIDER = "gpt";
    assert.equal(defaultContentModel(), "ollama");
  } finally {
    for (const [name, value] of [["ANTHROPIC_API_KEY", saved.key], ["AGENT_CONTENT_PROVIDER", saved.provider]]) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
  }
});

test("with no content model configured, the default follows AGENT_PROVIDER (what an intake submission runs on)", () => {
  const names = ["ANTHROPIC_API_KEY", "AGENT_CONTENT_PROVIDER", "AGENT_PROVIDER"];
  const saved = names.map((name) => process.env[name]);
  try {
    delete process.env.AGENT_CONTENT_PROVIDER;
    process.env.ANTHROPIC_API_KEY = "test-key";
    process.env.AGENT_PROVIDER = "anthropic";
    assert.equal(defaultContentModel(), "anthropic");
    process.env.AGENT_PROVIDER = "mock"; // a design-only provider: the content agent stays on the local model
    assert.equal(defaultContentModel(), "ollama");
  } finally {
    names.forEach((name, i) => {
      if (saved[i] === undefined) delete process.env[name];
      else process.env[name] = saved[i];
    });
  }
});

test("the report shows a succeeded run's content model and flags, and nothing for a failed one", async () => {
  const dir = path.join(root, ID);
  await mkdir(dir);
  const flags = [{ code: "sample_content", detail: "stats-1/stats.stat_1" }, { code: 7 }, "junk"];
  await writeFile(path.join(dir, "result.json"), JSON.stringify({ status: "succeeded", url: "http://localhost:7", flags, content_model: "ollama:qwen2.5:32b-instruct" }));
  assert.deepEqual(readDemoReport(ID), { contentModel: "ollama:qwen2.5:32b-instruct", flags: [{ code: "sample_content", detail: "stats-1/stats.stat_1" }] });
  await writeFile(path.join(dir, "result.json"), JSON.stringify({ status: "failed", error: "x" }));
  assert.equal(readDemoReport(ID), null);
});

// ---------- the submitter's side ----------

const queuedJob = { status: "queued", currentStage: "intake_received", liveUrl: null, updatedAt: started };

test("a queued job takes its progress from the demo build", () => {
  const row = (demoStatus, designChoice = null) => demoJobRow(queuedJob, { demoStatus, designChoice });
  assert.equal(row(null), queuedJob);
  assert.deepEqual(row("running"), { ...queuedJob, status: "in_progress", currentStage: "CODE_GENERATION" });
  assert.deepEqual(row("failed"), { ...queuedJob, status: "failed", currentStage: "CODE_GENERATION" });
  assert.equal(row("succeeded").status, "awaiting_selection");
  assert.equal(row("succeeded", "civic").status, "awaiting_review");
});

test("a job the pipeline has moved on is never overridden by the demo build", () => {
  const reviewing = { ...queuedJob, status: "awaiting_review" };
  assert.equal(demoJobRow(reviewing, { demoStatus: "running", designChoice: null }), reviewing);
});

test("the design picker sees one option per family, the agent's pick recommended", () => {
  const variants = [{ family: "classic", url: "http://localhost:5001" }, { family: "civic", url: "http://localhost:5002" }];
  const demo = { demoStatus: "succeeded", demoUrl: "http://localhost:5002", designChoice: null };
  assert.deepEqual(designOptionsFromDemo("INT-20261130-ABC123", demo, variants), {
    referenceNo: "INT-20261130-ABC123",
    status: "ready",
    options: [
      { id: "classic", family: "classic", previewUrl: "http://localhost:5001", recommended: false },
      { id: "civic", family: "civic", previewUrl: "http://localhost:5002", recommended: true },
    ],
    selectedOptionId: null,
  });
  assert.equal(designOptionsFromDemo("R", { ...demo, demoStatus: "running" }, []).status, "generating");
  assert.equal(designOptionsFromDemo("R", { ...demo, demoStatus: null }, []).status, "generating");
  assert.equal(designOptionsFromDemo("R", { ...demo, demoStatus: "failed" }, []).status, "failed");
  const chosen = designOptionsFromDemo("R", { ...demo, designChoice: "classic" }, variants);
  assert.equal(chosen.status, "submitted");
  assert.equal(chosen.selectedOptionId, "classic");
});
