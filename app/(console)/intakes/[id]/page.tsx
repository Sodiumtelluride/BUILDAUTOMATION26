import Link from "next/link"
import { notFound, redirect } from "next/navigation"
import { auth } from "@/src/auth"
import { CARD, NoAccess, StatusPill } from "@/src/components/dashboard-panels"
import {
  contentModelChoices,
  defaultContentModel,
  demoSitesDir,
  demoVariants,
  readDemoReport,
  settleDemo,
  type DemoReport,
  type DemoVariant,
  type DesignChoiceFields,
} from "@/src/lib/demo-site"
import { answerGroups, getIntake, REVIEW_ROLES } from "@/src/lib/intake-data"
import { generateDemoSite } from "./actions"

/** A titled card of label/value rows; empty answers show as "—". */
function AnswerCard({ title, rows }: { title: string; rows: [string, string | null | undefined][] }) {
  return (
    <section className={CARD}>
      <h2 className="font-semibold">{title}</h2>
      <dl className="mt-4 grid gap-x-6 gap-y-3 text-sm sm:grid-cols-[160px_1fr]">
        {rows.map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-zinc-500">{label}</dt>
            <dd className="whitespace-pre-wrap break-words text-zinc-200">{value || "—"}</dd>
          </div>
        ))}
      </dl>
    </section>
  )
}

// One intake form: every answer grouped by form section, the attached files, and the raw saved JSON
export default async function IntakeDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const session = await auth()
  if (!session?.user) redirect("/login")
  if (!REVIEW_ROLES.includes(session.user.role)) return <NoAccess message="Only admins and reviewers can view intake forms." />

  const { id } = await params
  const found = await getIntake(id)
  if (!found) notFound()
  const intake = await settleDemo(found)

  const answers = intake.details?.answers
  const attachments = intake.details?.attachments ?? []

  return (
    <main className="space-y-6 p-6 md:p-10">
      <div>
        <Link href="/intakes" className="text-sm text-zinc-500 hover:text-zinc-300">
          ← All intakes
        </Link>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <h1 className="text-lg font-semibold">{answers?.organizationName ?? intake.projectName ?? "Untitled intake"}</h1>
          {intake.status && <StatusPill status={intake.status} />}
        </div>
        <p className="mt-1 text-sm text-zinc-400">
          <span className="font-mono">{intake.referenceNo}</span>
          {intake.createdAt && ` · Submitted ${intake.createdAt.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" })}`}
        </p>
      </div>

      {answers ? (
        <div className="grid gap-4 xl:grid-cols-2">
          {answerGroups(answers).map((group) => (
            <AnswerCard key={group.title} title={group.title} rows={group.rows} />
          ))}
        </div>
      ) : (
        // older submissions saved only these basic fields
        <AnswerCard
          title="Submission"
          rows={[
            ["Project", intake.projectName],
            ["Contact", intake.clientName],
            ["Email", intake.clientEmail],
            ["Budget", intake.budget],
            ["Features", intake.features],
            ["Team size", intake.teamSize],
            ["Start date", intake.startDate],
            ["Notes", intake.notes],
          ]}
        />
      )}

      {attachments.length > 0 && (
        <section className={CARD}>
          <h2 className="font-semibold">Attachments</h2>
          <ul className="mt-3 divide-y divide-white/5 text-sm">
            {attachments.map((file) => (
              <li key={file.path} className="flex items-center justify-between gap-4 py-2">
                <span className="truncate text-zinc-200">{file.originalName}</span>
                <span className="shrink-0 text-xs text-zinc-500">
                  {file.category} · {Math.max(1, Math.round(file.size / 1024))} KB
                </span>
              </li>
            ))}
          </ul>
          <p className="mt-3 text-xs text-zinc-500">Files are stored privately in Supabase; downloading them from here isn&apos;t built yet.</p>
        </section>
      )}

      {intake.details && (
        <details className={CARD}>
          <summary className="cursor-pointer text-sm font-semibold">Raw JSON</summary>
          <pre className="mt-4 overflow-x-auto rounded-lg bg-black/40 p-4 text-xs text-zinc-300">
            {JSON.stringify(intake.details, null, 2)}
          </pre>
        </details>
      )}
      <DemoSiteCard
        intake={intake}
        enabled={demoSitesDir() !== null}
        report={intake.demoStatus === "succeeded" ? readDemoReport(intake.id) : null}
        variants={demoVariants(intake)}
      />
    </main>
  )
}

/** The local demo build: status, link or error, the reviewer notes, and the model picker and button that start a run. */
function DemoSiteCard({
  intake,
  enabled,
  report,
  variants,
}: {
  intake: DesignChoiceFields
  enabled: boolean
  report: DemoReport | null
  variants: DemoVariant[]
}) {
  if (!enabled && !intake.demoStatus) return null
  const running = intake.demoStatus === "running"
  return (
    <section className={CARD}>
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="font-semibold">Demo site</h2>
        {intake.demoStatus && <StatusPill status={intake.demoStatus} />}
      </div>
      <div className="mt-3 space-y-2 text-sm">
        {running && (
          <p className="text-zinc-400">
            Building since {intake.demoStartedAt?.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }) ?? "just now"}.
            The site is built once per theme family, so this takes several minutes; reload the page to check.
          </p>
        )}
        {intake.demoStatus === "succeeded" && intake.demoUrl && variants.length === 0 && (
          <a href={intake.demoUrl} target="_blank" rel="noreferrer" className="font-medium text-zinc-100 underline underline-offset-4">
            {intake.demoUrl}
          </a>
        )}
        {report && <DemoReportNotes report={report} />}
        {intake.demoStatus === "succeeded" && variants.length > 0 && <StyleGallery variants={variants} chosenUrl={intake.demoUrl} designChoice={intake.designChoice} />}
        {intake.demoStatus === "failed" && intake.demoError && (
          <pre className="overflow-x-auto whitespace-pre-wrap rounded-lg bg-black/40 p-3 text-xs text-zinc-300">{intake.demoError}</pre>
        )}
        {!intake.demoStatus && <p className="text-zinc-400">Build a demo of this site from the answers above. It runs on this machine.</p>}
      </div>
      {enabled ? (
        <form action={generateDemoSite.bind(null, intake.id)} className="mt-4 flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-sm text-zinc-400">
            Content agent model
            <select
              name="contentModel"
              defaultValue={defaultContentModel()}
              disabled={running}
              className="min-h-11 rounded-lg border border-zinc-800 bg-zinc-900 px-3 text-sm text-zinc-100 focus:border-violet-400/70 focus:outline-none disabled:opacity-50"
            >
              {contentModelChoices().map((choice) => (
                <option key={choice.value} value={choice.value} disabled={!choice.available}>
                  {choice.available ? choice.label : `${choice.label}: no API key`}
                </option>
              ))}
            </select>
          </label>
          <button
            type="submit"
            disabled={running}
            className="min-h-11 rounded-lg bg-zinc-100 px-4 text-sm font-medium text-zinc-900 transition-colors hover:bg-zinc-300 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {running ? "Building…" : intake.demoStatus ? "Regenerate demo site" : "Generate demo site"}
          </button>
        </form>
      ) : (
        <p className="mt-4 text-xs text-zinc-500">Demo builds run only on the machine with DEMO_SITES_DIR set.</p>
      )}
    </section>
  )
}

/** Which model wrote the copy, and every flag the run raised (design and content) for the reviewer to check. */
function DemoReportNotes({ report }: { report: DemoReport }) {
  return (
    <div className="space-y-2 pt-1">
      {report.contentModel && (
        <p className="text-zinc-400">
          Copy written by <span className="font-mono text-zinc-200">{report.contentModel}</span>
        </p>
      )}
      {report.flags.length > 0 && (
        <ul className="space-y-1.5">
          {report.flags.map((flag, i) => (
            <li key={`${flag.code}-${i}`} className="rounded-lg bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
              <span className="font-mono font-medium">{flag.code}</span>
              {flag.detail && <span className="text-amber-100/80">: {flag.detail}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

/**
 * The same site in every theme family: a scaled live preview of each, the agent's own pick and the nonprofit's choice marked.
 * The iframe is rendered four times wider than its tile and scaled to a quarter, so each preview shows a desktop layout.
 */
function StyleGallery({ variants, chosenUrl, designChoice }: { variants: DemoVariant[]; chosenUrl: string | null; designChoice: string | null }) {
  return (
    <div>
      <p className="text-zinc-400">
        {variants.length} styles of the same site. The agent picked {variants.find((v) => v.url === chosenUrl)?.family ?? "one"} for this intake.
        {designChoice && <> The nonprofit chose <span className="capitalize text-zinc-100">{designChoice}</span>.</>}
      </p>
      <ul className="mt-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
        {variants.map(({ family, url }) => (
          <li key={family} className="overflow-hidden rounded-xl border border-white/10 bg-black/30">
            <div className="flex items-center justify-between gap-3 px-3 py-2">
              <p className="flex items-center gap-2 text-sm">
                <span className="font-medium capitalize text-zinc-100">{family}</span>
                {url === chosenUrl && <span className="rounded-full border border-white/10 px-2 py-0.5 text-xs text-zinc-300">Agent&apos;s pick</span>}
                {family === designChoice && <span className="rounded-full bg-zinc-100 px-2 py-0.5 text-xs font-medium text-zinc-900">Nonprofit&apos;s choice</span>}
              </p>
              <a href={url} target="_blank" rel="noreferrer" className="text-xs text-zinc-300 underline underline-offset-4 hover:text-zinc-100">
                Open ↗
              </a>
            </div>
            <a href={url} target="_blank" rel="noreferrer" aria-label={`Open the ${family} style`} className="relative block aspect-[4/3] overflow-hidden bg-white">
              <iframe
                src={url}
                title={`${family} style preview`}
                loading="lazy"
                tabIndex={-1}
                className="pointer-events-none absolute left-0 top-0 h-[400%] w-[400%] origin-top-left scale-25 border-0"
              />
            </a>
          </li>
        ))}
      </ul>
    </div>
  )
}
