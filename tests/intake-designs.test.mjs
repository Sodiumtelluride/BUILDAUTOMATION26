// After submitting: the demo build starts, the status page follows it, and the
// submitter picks one of the built designs (/intake/designs/[referenceNo]).
import assert from "node:assert/strict";
import { mkdir, mkdtemp, writeFile } from "node:fs/promises";
import { register } from "node:module";
import { tmpdir } from "node:os";
import path from "node:path";
import { after, before, beforeEach, test } from "node:test";
import { fileURLToPath } from "node:url";
import { PGlite } from "@electric-sql/pglite";
import { drizzle } from "drizzle-orm/pglite";
import { migrate } from "drizzle-orm/pglite/migrator";
import { intakeAnswers } from "./helpers/intake-fixture.mjs";

function moduleUrl(source) { return `data:text/javascript,${encodeURIComponent(source)}`; }

register("./helpers/typescript-loader.mjs", import.meta.url, { data: { mocks: {
  "@/src/db": moduleUrl("export function getDb() { if (globalThis.__designsDbError) throw globalThis.__designsDbError; return globalThis.__designsDb; }"),
  "@/src/auth": moduleUrl("export async function auth() { return null; }"),
  "@/src/lib/intake/uploads": moduleUrl(`
    export const MAX_INTAKE_REQUEST_BYTES = 61 * 1024 * 1024;
    export class UploadStorageError extends Error {}
    export class UploadValidationError extends Error {}
    export async function uploadIntakeFiles() { return []; }
    export async function rollbackIntakeUploads() {}
  `),
  "@/src/lib/email/schedule": moduleUrl("export function scheduleIntakeConfirmation() {}"),
  "@/src/lib/demo-schedule": moduleUrl(`
    export function scheduleDemoBuild(id) {
      if (globalThis.__demoScheduleError) throw globalThis.__demoScheduleError;
      globalThis.__demoBuilds.push(id);
    }
  `),
} } });

const { POST: submitIntake } = await import("../app/api/intake/route.ts");
const { GET: getStatus } = await import("../app/api/intake/status/[referenceNo]/route.ts");
const { GET: getDesigns } = await import("../app/api/intake/designs/[referenceNo]/route.ts");
const { POST: postSelection } = await import("../app/api/intake/designs/[referenceNo]/selection/route.ts");
const { createHttpDesignSource } = await import("../src/components/intake/design-source.ts");
const { isPublicRequest } = await import("../src/lib/auth/access.ts");
const { START_GRACE_MS } = await import("../src/lib/demo-site.ts");

const FAMILIES = ["bold", "classic", "civic", "collage", "transit"];
const VARIANTS = FAMILIES.map((family, i) => ({ family, url: `http://localhost:${5001 + i}` }));
const AGENT_PICK = VARIANTS[2].url; // civic

const database = new PGlite();
const db = drizzle(database);
let root;

before(async () => {
  await migrate(db, { migrationsFolder: fileURLToPath(new URL("../src/db/migrations/", import.meta.url)) });
});
after(async () => { await database.close(); });
beforeEach(async () => {
  await database.exec("TRUNCATE deployments, job_stages, assets, intake_jobs, intake_submissions, organizations CASCADE");
  globalThis.__designsDb = db;
  globalThis.__designsDbError = null;
  globalThis.__demoBuilds = [];
  globalThis.__demoScheduleError = null;
  root = await mkdtemp(path.join(tmpdir(), "demo-sites-"));
  process.env.DEMO_SITES_DIR = root;
});

async function submit() {
  const response = await submitIntake(new Request("http://localhost/api/intake", {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(intakeAnswers()),
  }));
  assert.equal(response.status, 201);
  const { data } = await response.json();
  return { id: data.submission.id, referenceNo: data.submission.referenceNo };
}

/** Puts a submission's demo build in a state; a finished build also gets the job folder's result.json. */
async function setDemo(id, demoStatus, { designChoice = null, startedAt = new Date() } = {}) {
  const demoUrl = demoStatus === "succeeded" ? AGENT_PICK : null;
  await database.query(
    "UPDATE intake_submissions SET demo_status = $2, demo_url = $3, demo_started_at = $4, design_choice = $5 WHERE id = $1",
    [id, demoStatus, demoUrl, startedAt, designChoice],
  );
  if (demoStatus === "succeeded") await writeResult(id, new Date());
}

async function writeResult(id, finishedAt) {
  await mkdir(path.join(root, id), { recursive: true });
  await writeFile(path.join(root, id, "result.json"), JSON.stringify({
    status: "succeeded", url: AGENT_PICK, variants: VARIANTS, finished_at: finishedAt.toISOString(),
  }));
}

const params = (referenceNo) => ({ params: Promise.resolve({ referenceNo }) });

async function status(referenceNo) {
  const response = await getStatus(new Request(`http://localhost/api/intake/status/${referenceNo}`), params(referenceNo));
  return (await response.json()).data;
}

async function designs(referenceNo) {
  const response = await getDesigns(new Request(`http://localhost/api/intake/designs/${referenceNo}`), params(referenceNo));
  return { code: response.status, body: await response.json() };
}

async function choose(referenceNo, body) {
  const response = await postSelection(new Request(`http://localhost/api/intake/designs/${referenceNo}/selection`, {
    method: "POST", headers: { "content-type": "application/json" }, body: typeof body === "string" ? body : JSON.stringify(body),
  }), params(referenceNo));
  return { code: response.status, body: await response.json() };
}

const active = (s) => s.steps.find((step) => step.state === "active" || step.state === "failed")?.key ?? null;

// ---------- starting the build ----------

test("a new submission schedules its demo build", async () => {
  const { id } = await submit();
  assert.deepEqual(globalThis.__demoBuilds, [id]);
});

test("a demo build that cannot be scheduled never fails the submission", async () => {
  globalThis.__demoScheduleError = new Error("spawn failed");
  await submit();
  assert.equal((await database.query("SELECT count(*)::int AS n FROM intake_submissions")).rows[0].n, 1);
});

// ---------- status page ----------

test("the status page follows the demo build, then waits on the submitter, then BUILD review", async () => {
  const { id, referenceNo } = await submit();
  assert.equal((await status(referenceNo)).phase, "queued");

  await setDemo(id, "running");
  let s = await status(referenceNo);
  assert.equal(s.phase, "generating");
  assert.equal(active(s), "CODE_GENERATION");

  await setDemo(id, "succeeded");
  s = await status(referenceNo);
  assert.equal(s.phase, "choosing_design");
  assert.equal(active(s), "DESIGN_SELECTION");

  await setDemo(id, "succeeded", { designChoice: "civic" });
  s = await status(referenceNo);
  assert.equal(s.phase, "in_review");
  assert.equal(s.liveUrl, null);
});

test("a failed demo build shows the build step as failed", async () => {
  const { id, referenceNo } = await submit();
  await setDemo(id, "failed");
  const s = await status(referenceNo);
  assert.equal(s.phase, "failed");
  assert.equal(active(s), "CODE_GENERATION");
});

test("a status poll finishes a build that has written its result", async () => {
  const { id, referenceNo } = await submit();
  const startedAt = new Date(Date.now() - START_GRACE_MS - 1_000);
  await setDemo(id, "running", { startedAt });
  await writeResult(id, new Date());
  assert.equal((await status(referenceNo)).phase, "choosing_design");
  const { rows } = await database.query("SELECT demo_status, demo_url FROM intake_submissions WHERE id = $1", [id]);
  assert.deepEqual(rows[0], { demo_status: "succeeded", demo_url: AGENT_PICK });
});

// ---------- design picker ----------

test("designs are generating while the build runs, then every family with the agent's pick recommended", async () => {
  const { id, referenceNo } = await submit();
  await setDemo(id, "running");
  let { code, body } = await designs(referenceNo);
  assert.equal(code, 200);
  assert.deepEqual(body.data, { referenceNo, status: "generating", options: [], selectedOptionId: null });

  await setDemo(id, "succeeded");
  ({ body } = await designs(referenceNo));
  assert.equal(body.data.status, "ready");
  assert.deepEqual(body.data.options.map((o) => o.id), FAMILIES);
  assert.deepEqual(body.data.options.filter((o) => o.recommended).map((o) => o.family), ["civic"]);
});

test("unknown and malformed reference numbers are handled", async () => {
  assert.equal((await designs("INT-20261130-ABCDEF")).code, 404);
  assert.equal((await designs("nope")).code, 400);
  assert.equal((await choose("INT-20261130-ABCDEF", { optionId: "civic" })).code, 404);
  assert.equal((await choose("nope", { optionId: "civic" })).code, 400);
});

test("a choice is saved once; a second one gets 409 with the saved choice", async () => {
  const { id, referenceNo } = await submit();
  await setDemo(id, "succeeded");

  let { code, body } = await choose(referenceNo, { optionId: "collage" });
  assert.equal(code, 200);
  assert.equal(body.data.status, "submitted");
  assert.equal(body.data.selectedOptionId, "collage");
  const { rows } = await database.query("SELECT design_choice FROM intake_submissions WHERE id = $1", [id]);
  assert.equal(rows[0].design_choice, "collage");

  ({ code, body } = await choose(referenceNo, { optionId: "bold" }));
  assert.equal(code, 409);
  assert.equal(body.data.selectedOptionId, "collage");
  assert.equal((await designs(referenceNo)).body.data.status, "submitted");
});

test("choices outside the built families, before the build finishes, or without an option are rejected", async () => {
  const { id, referenceNo } = await submit();
  await setDemo(id, "running");
  assert.equal((await choose(referenceNo, { optionId: "civic" })).code, 400);

  await setDemo(id, "succeeded");
  assert.equal((await choose(referenceNo, { optionId: "minimal" })).code, 400);
  assert.equal((await choose(referenceNo, {})).code, 400);
  assert.equal((await choose(referenceNo, "not json")).code, 400);
  const { rows } = await database.query("SELECT design_choice FROM intake_submissions WHERE id = $1", [id]);
  assert.equal(rows[0].design_choice, null);
});

test("database outages return 503", async () => {
  globalThis.__designsDbError = new Error("connection refused");
  assert.equal((await designs("INT-20261130-ABCDEF")).code, 503);
  assert.equal((await choose("INT-20261130-ABCDEF", { optionId: "civic" })).code, 503);
});

test("the picker's HTTP client reads these routes and records a choice", async () => {
  const { id, referenceNo } = await submit();
  await setDemo(id, "succeeded");
  const source = createHttpDesignSource(async (url, init = {}) => {
    const request = new Request(new URL(String(url), "http://localhost"), init);
    return init.method === "POST" ? postSelection(request, params(referenceNo)) : getDesigns(request, params(referenceNo));
  });

  const loaded = await source.load(referenceNo);
  assert.equal(loaded.kind, "ok");
  assert.equal(loaded.data.options.length, 5);
  const saved = await source.select(referenceNo, "transit");
  assert.equal(saved.kind, "ok");
  assert.equal(saved.data.selectedOptionId, "transit");
  assert.equal((await source.select(referenceNo, "bold")).kind, "conflict");
});

// ---------- access ----------

test("the design routes are public; nothing else under them opens up", () => {
  assert.equal(isPublicRequest("/intake/designs/INT-20261130-ABC123", "GET"), true);
  assert.equal(isPublicRequest("/api/intake/designs/INT-20261130-ABC123", "GET"), true);
  assert.equal(isPublicRequest("/api/intake/designs/INT-20261130-ABC123/selection", "POST"), true);
  assert.equal(isPublicRequest("/api/intake/designs/INT-20261130-ABC123", "POST"), false);
  assert.equal(isPublicRequest("/api/intake/designs/INT-20261130-ABC123/selection", "GET"), false);
  assert.equal(isPublicRequest("/api/intake/designs/x/y/selection", "POST"), false);
});
