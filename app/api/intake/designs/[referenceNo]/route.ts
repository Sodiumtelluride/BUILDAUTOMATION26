import { NextRequest, NextResponse } from "next/server"
import { REFERENCE_NO_RE, normalizeReferenceNo } from "@/src/lib/intake/job-status"
import { demoVariants, designOptionsFromDemo, findDesignChoice } from "@/src/lib/demo-site"

export const runtime = "nodejs"

// Public like the status route: the submitter has no account, so the reference
// number is the key. Returns the designs their demo build produced, in the shape
// of src/lib/intake/design-options.ts, and nothing personal.

const NO_STORE = { "Cache-Control": "no-store" }

interface RouteContext {
  params: Promise<{ referenceNo: string }>
}

export async function GET(_req: NextRequest, ctx: RouteContext) {
  const referenceNo = normalizeReferenceNo((await ctx.params).referenceNo)
  if (!REFERENCE_NO_RE.test(referenceNo)) {
    return NextResponse.json({ success: false, error: "That doesn't look like a BUILD reference number." }, { status: 400, headers: NO_STORE })
  }

  try {
    const row = await findDesignChoice(referenceNo)
    if (!row) {
      return NextResponse.json({ success: false, error: "We couldn't find a project with that reference number." }, { status: 404, headers: NO_STORE })
    }
    return NextResponse.json({ success: true, data: designOptionsFromDemo(referenceNo, row, demoVariants(row)) }, { headers: NO_STORE })
  } catch (err) {
    console.error(`[GET /api/intake/designs/${referenceNo}] Database error:`, err)
    return NextResponse.json({ success: false, error: "Designs are temporarily unavailable." }, { status: 503, headers: NO_STORE })
  }
}
