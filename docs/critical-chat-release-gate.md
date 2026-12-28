# Critical reader journey release gate

The reader experience is the primary release criterion. HTTP health, migration success, API tests and mocked browser tests do not satisfy this gate.

`e2e-live` opens the deployed chat UI in Chromium and drives greeting input, age selection, reading-level selection, picture preferences, visible book recommendations, feedback, optional-joke exhaustion and conversation completion. It covers young and older readers, mobile, desktop and short viewports. Candidate verification forwards the browser's actual API requests to the native Cloud Run candidate tag; it never fabricates responses. Every chat response must come from that candidate. Service workers are disabled so they cannot bypass request routing.

```sh
cd e2e-live
npm ci
npx playwright install chromium
E2E_UI_URL=https://your-chat-ui.example npm test
```

`E2E_CHAT_PATH` can select a library-specific chat link. Keep production library identifiers, session data and incident evidence outside this public repository. Runs create synthetic anonymous conversations; this is functional verification, not a load test.

## Native rollout

Infrastructure defines a Cloud Deploy pipeline with development and production stages. Each stage coordinates the public and internal Cloud Run services in a multi-target rollout. Native automatic traffic control advances through 0%, 10%, 50% and 100%. The `can` tag identifies the candidate, and `old` identifies the prior revision during canary phases. Cloud Run requires at least three tag characters and a combined service/tag name length no greater than 46.

Cloud Build builds the backend and browser-verifier images once. Development migrations precede the development rollout. A successful development rollout is required before production migrations, billing reconciliation, database-role checks and promotion. Images are resolved to digests. Release creation freezes existing runtime settings into a private artifact bundle, except the startup probe timing, which the release sets to poll every second because Cloud Run can hold a request on an instance it is still starting; Helm target parameters select the correct service definition for each child target. This preserves secrets references, resource limits, identity, Cloud SQL connections and application configuration without putting environment snapshots in the public repository.

Every phase runs the verification container on both child targets. Each verifier waits for both services to finish reconciliation with the phase's expected traffic percentage, verifies native candidate tags, revision identity and image digest, and drives the real UI against the candidate public API. It checks the paired service state again after the browser tests. Each awaited question must have its visible prompt and usable choices; picture choices must load, and a recommendation must display a returned book title. At 0%, readers still use the prior release. Production advancement waits two minutes after a successful phase. A failed deployment or browser verification triggers native repair automation, which creates a rollout of the last successful release at the stable phase. The build remains failed even when recovery succeeds.

Internal service calls use the canonical internal endpoint. During intermediate phases, calls can cross versions; releases must remain compatible with the preceding version. The final gate runs after both services reach 100% candidate traffic. Coordination is not an atomic transaction across two services.

The initial native deployment has no successful release to restore and can skip canary phases. Bootstrap with the currently healthy image, verify it, and establish a successful baseline before normal release promotion. Prove a deliberately failed UI verification and native rollback in development before production cutover.

## Recovery and boundaries

Cloud Deploy continues phase advancement and repair independently of the submitting build. Canceling a build is not a rollback request. Inspect its native rollout and automation runs. Manually retrying, canceling, ignoring or terminating a rollout job can abort repair automation; do not use those controls while expecting automatic recovery. If another rollout is pending, the configured repair refuses to overwrite it and requires reconciliation.

Traffic rollback retains the database schema and shared CMS data. Only backward-compatible migrations belong in automatically reversible releases. Use expand/contract changes; destructive migrations require a separate reviewed recovery plan. Flow configuration changes need their own validation because a code rollback cannot repair shared content.

Frontend hosting has a separate real-browser gate against the built UI and real backend before publication. Keep the reader-journey contracts aligned. Neither a skipped job nor an unavailable CI runner counts as a pass.

These are rollout gates. For continuous coverage, the infrastructure repository schedules the same verifier image as a production Cloud Run job (`huey-chat-probe`) that runs one reader journey against the live UI every 30 minutes and alerts on failure or absence. The main-branch build moves that job to each release's verifier image after production promotion, so the probe and the release gate share one journey contract. Extend the UI matrix to cover library scope, all age boundaries, exhausted preference pools, spelling branches, missing or malformed CMS content, back/reload/restart, and populated and intentionally empty recommendation outcomes. Preserve age and visibility constraints.

Native configuration lives in the infrastructure repository. See Google's documentation for [Cloud Run canaries](https://docs.cloud.google.com/deploy/docs/deployment-strategies/canary/cloud-run), [parallel deployments](https://docs.cloud.google.com/deploy/docs/parallel), [verification](https://docs.cloud.google.com/deploy/docs/verify-deployment) and [repair automation](https://docs.cloud.google.com/deploy/docs/automation-rules).

## Submission lock

Cloud Build acquires a generation-conditional object in the private deployment bucket before either environment's migrations. It holds that lease until production verification succeeds. Every backend `main` push triggers the pipeline without path filters. A build that finds the lease held waits in the acquire step, polling every 30 seconds for up to 60 minutes, so no rollout is queued in Cloud Deploy where it could suppress native recovery. Cloud Build has no cleanup step for failed builds, so a waiting build takes over a lease whose owning build finished at least five minutes ago (or no longer exists in the region recorded in the lease) once no rollout in the pipeline is pending or in progress, which lets repair automation start and finish first; a running owner is never displaced. Before each attempt, a waiting build checks for a newer build of the same trigger that is queued, running or succeeded. If one exists it fails as superseded, because `main` is linear and the newer commit already contains its change; this prevents an older commit deploying after a newer one. Supersession compares build creation times, so to redeploy, run the trigger for the tip of `main` rather than retrying an older build. Ownership checks validate both the object generation and its stored build identifier; takeover and release deletions are conditional on that generation.

A failed or canceled build leaves the lease in place until the next build takes it over. To clear it by hand, for example before running a migration outside the pipeline, inspect the owning build, both native target rollouts and repair automation, confirm no deployment or migration remains active, and remove only the observed object generation. Do not queue a manual rollout behind a failing canary while expecting automatic repair.


## Maintaining the gate

The deployment wrapper uses the Cloud SDK already present in Cloud Build. Native
Cloud Deploy owns rollout decisions and recovery; the wrapper only renders,
submits and observes releases. Python dataclasses and enums model the state we
own. Cloud Run manifests retain their provider fields instead of duplicating the
entire Google schema. Adding an orchestration framework or SDK would not remove
the need for these release-specific checks.

Offline tests exercise lost leases, waiting, takeover after a finished build, superseded builds, conditional deletion, failed rendering,
production promotion without verified development, unknown rollout state,
traffic mismatch and malformed questions. Strict type checks cover the deployment
modules and browser verifier. These tests protect guard logic; only the real
browser journeys against the deployed backend satisfy release verification.

```sh
source scripts/setup-test-env.sh
uv run pytest app/tests/unit/test_cloud_deploy*.py
uv run mypy --strict deploy
cd e2e-live
npm ci
npm run check
```

Keep operator recovery instructions here, infrastructure settings in the IaC
repository, and incident evidence and environment snapshots in private storage.
