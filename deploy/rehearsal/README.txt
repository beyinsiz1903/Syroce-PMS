Registry rollback and isolated recovery rehearsal

The production deployment uses cached exact-SHA GHCR images. The legacy
rollback.sh performs a different git checkout/build procedure and now refuses
registry-managed hosts (including dry-run) when release history exists.

rollback-registry.py is dry-run by default. It checks verified release history,
complete cached image sets, the exact current revision and resolved Compose
images. It holds the SAME lock as deployment. Apply requires an explicit
--schema-compatible acknowledgement for the reviewed release pair. That flag
is an operator acknowledgement, not an automated schema-compatibility proof.

The helper never runs build, pull, down, database commands, image pruning or
volume deletion. Only backend/frontend/worker/beat are replaced. The existing
proxy is validated and reloaded. Image IDs, topology, volumes and unrelated
containers are checked afterwards. Public health must report BOTH healthy and
the target commit. A failed operation leaves a separate private receipt with
planned image IDs; it does not silently attempt another rollback or modify
verified release history.

Read-only example (on the managed host, from the repository checkout):
  python3 deploy/rollback-registry.py --image-prefix ghcr.io/beyinsiz1903/syroce \
    --current-sha CURRENT_40_CHAR_SHA --target-sha VERIFIED_40_CHAR_SHA \
    --report-dir /var/lib/syroce-pms/rollback-reports

Do not add --apply --schema-compatible until this specific pair's application,
schema, environment/configuration and recovery plan have been reviewed. A
successful local planner test does not authorize production service rollback.
The rehearsal's automatic apply runs ONLY on a disposable GitHub-hosted runner.

.github/workflows/recovery-rehearsal.yml uses the real deployed application
images for a fixed schema/application-identical pair. It exercises Mongo
backup, destructive loss of a synthetic DB, restore, financial hashes/indexes,
HTTP folio reads and a subsequent cached-image rollback. Mongo/Redis and the
app join ONLY an internal network. No production credentials, actual guests,
Sentry events, PSP or OTA traffic are used. Cleanup removes only labelled
rehearsal resources and the isolated Compose project on that disposable runner.

The receipt records local fixture recovery/rollback durations and the backup
boundary. One intentional post-backup synthetic event must be absent after
restore: do not call that zero RPO. These timings are NOT production RPO/RTO,
a production backup freshness check, a TLS/proxy-equivalence test, or proof
that arbitrary old/new database schemas are compatible. The fixed image pair
changes CI readiness only, so application behavior is unchanged between images.

Workflow artifacts: rehearsal-results/acceptance.json, rollback receipts and
isolated fixture logs. A run without acceptance.json status=passed is NOT an
accepted real-container rehearsal. Unit tests using fake Docker calls are
reported separately.

The isolated Docker network publishes no host ports. Rehearsal HTTP requests
run inside the proxy container. --proxy-health-only explicitly labels the
receipt as proxy-container scope; it is never public-route/TLS proof. Normal
production helper execution defaults to the real public health URL.

After successful restore/rollback, the fixture runs a 30-minute, four-client
read-only backend soak (target maximum four requests/second), checking the
folio balance/charge count/tenant on EVERY read. Errors stop the test early.
It reports measured HTTP latency and sampled Uvicorn RSS, with no invented
latency/memory SLO. This is a bounded isolated baseline, not a multi-day
production stress certification or a native-device acceptance. Separate
recovery-acceptance.json and soak-acceptance.json preserve stage evidence.

A failed candidate is not required to be in successful release history: its
exact revision/image identity is independently checked before recovery. The
target MUST remain a verified complete cached release. Mixed/ambiguous
current revisions still require manual reconciliation and are refused.
Superseded PR rehearsals may be cancelled; only the current head's complete
accepted run counts. Cancelled/incomplete receipts never count as success.
