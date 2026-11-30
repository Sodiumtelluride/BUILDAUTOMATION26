import { NextRequest, NextResponse } from "next/server"
import { REFERENCE_NO_RE, normalizeReferenceNo } from "@/src/lib/intake/job-status"
import { demoVariants, designOptionsFromDemo, findDesignChoice, saveDesignChoice, type DesignChoiceFields } from "@/src/lib/demo-site"

export const runtime = "nodejs"

// Public like the status route: records the submitter's design choice, once.
// 409 returns the choice already saved (another tab, a double click).

const NO_STORE = { "Cache-Control": "no-store" }

interface RouteContext {
  params: Promise<{ referenceNo: string }>
}

function badRequest(error: string) {
  return NextResponse.json({ success: false, error }, { status: 400, headers: NO_STORE })
}

function alreadyChosen(referenceNo: string, row: DesignChoiceFields) {
  return NextResponse.json({ success: false, data: designOptionsFromDemo(referenceNo, row, demoVariants(row)) }, { status: 409, headers: NO_STORE })
}

export async function POST(req: NextRequest, ctx: RouteContext) {
  const referenceNo = normalizeReferenceNo((await ctx.params).referenceNo)
  if (!REFERENCE_NO_RE.test(referenceNo)) return badRequest("That doesn't look like a BUILD reference number.")

  const body: unknown = await req.json().catch(() => null)
  const optionId = body && typeof body === "object" && "optionId" in body && typeof body.optionId === "string" ? body.optionId : null
  if (!optionId) return badRequest("Choose one of the designs.")

  try {
    const row = await findDesignChoice(referenceNo)
    if (!row) {
      return NextResponse.json({ success: false, error: "We couldn't find a project with that reference number." }, { status: 404, headers: NO_STORE })
    }
    if (row.designChoice) return alreadyChosen(referenceNo, row)
    if (row.demoStatus !== "succeeded") return badRequest("Your designs aren't ready yet.")
    const variants = demoVariants(row)
    if (!variants.some((v) => v.family === optionId)) return badRequest("That design isn't one of the options.")

    if (!(await saveDesignChoice(row.id, optionId))) {
      // Another request saved a choice (or a rebuild started) since the read above.
      const current = await findDesignChoice(referenceNo)
      return current?.designChoice ? alreadyChosen(referenceNo, current) : badRequest("Your designs aren't ready yet.")
    }
    return NextResponse.json(
      { success: true, data: designOptionsFromDemo(referenceNo, { ...row, designChoice: optionId }, variants) },
      { headers: NO_STORE }
    )
  } catch (err) {
    console.error(`[POST /api/intake/designs/${referenceNo}/selection] Database error:`, err)
    return NextResponse.json({ success: false, error: "We couldn't save your choice. Please try again." }, { status: 503, headers: NO_STORE })
  }
}
