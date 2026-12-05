"use server"

import { revalidatePath } from "next/cache"
import { auth } from "@/src/auth"
import { contentModelChoices, isContentModel, startDemoBuild } from "@/src/lib/demo-site"
import { REVIEW_ROLES, UUID_RE } from "@/src/lib/intake-data"

// "Generate demo site" on an intake: starts the local agent run. The page shows progress from the row.
// The form's contentModel picks the model behind the Content Agent (local or Claude).
export async function generateDemoSite(submissionId: string, formData: FormData) {
  const session = await auth()
  if (!session?.user || !REVIEW_ROLES.includes(session.user.role)) throw new Error("Reviewer access required")
  if (!UUID_RE.test(submissionId)) throw new Error("Invalid submission ID")
  const contentModel = formData.get("contentModel")
  if (!isContentModel(contentModel)) throw new Error("Unknown content model")
  if (!contentModelChoices().find((c) => c.value === contentModel)?.available) throw new Error(`${contentModel} is not configured on this machine`)
  await startDemoBuild(submissionId, contentModel) // "busy" (already running) needs no message: the page shows the running build
  revalidatePath(`/intakes/${submissionId}`)
}
