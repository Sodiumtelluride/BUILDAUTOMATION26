// Starts the local demo build for a new intake after the HTTP response has been sent.
// Kept in its own module so route tests can replace it (after() needs a live
// Next.js request and throws when called outside one).

import { after } from "next/server"
import { demoSitesDir, startDemoBuild } from "./demo-site"

/** No-op unless DEMO_SITES_DIR is set: demo builds run only on the machine that hosts them. */
export function scheduleDemoBuild(submissionId: string) {
  if (!demoSitesDir()) return
  after(async () => {
    try {
      await startDemoBuild(submissionId)
    } catch (error) {
      console.error(`[demo] Could not start the demo build for ${submissionId}:`, error)
    }
  })
}
