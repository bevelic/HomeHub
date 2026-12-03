# Homehub release engineering

## Scope and development contract

Work on a branch. Update VERSION and CHANGELOG, run the checks, review the diff and commit. The authorized delivery target is the existing origin/main and NAS stack. Keep live data, .env files, credentials, screenshots and backups out of Git. The NAS normal deployment rejects lower versions and requires a new version for a different commit.

```sh
python3 scripts/check.py
git diff --check
# Commit the reviewed changes, then set these for the deployment environment:
export HOMEHUB_SSH_HOST=nas
export HOMEHUB_PUBLIC_URL=https://portal.example.test:8443
python3 scripts/release.py ship
```

Set the URL to the actual formal HTTPS origin. `ship` checks and packages the clean commit, verifies its SHA256, pushes the exact commit to origin/main without force, confirms the remote ref, and deploys that artifact. Add `--dry-run` to check the package without pushing or connecting to the NAS. Python 3.12+ and Node.js are required for checks.

For manual troubleshooting, `package --output <outside-repo>` creates a reproducible archive and manifest. `deploy --manifest <file> --dry-run` verifies the artifact without connecting; omit `--dry-run` to deploy the checked commit. `deploy`, `rollback`, and `ship` accept `--host` and `--public-url` instead of the environment variables.

The collector reads optional `data/collector/paused-probes.json` on the NAS. Its `keys` array lists paused probe keys. Keep this file in runtime data; releases do not package it. Paused targets keep their history and are skipped in new probe rounds and current availability summaries.

Normal releases omit `--publish-existing`. The catalog only adds missing entries from the site overlay, respects existing URLs and visibility, and does not revive deleted entries. The publication flag for a direct deploy needs separate owner approval.

### NAS prerequisites (verify before first deployment)

- Authorized SSH access, known_hosts enrolled from a trusted source; existing identity/agent available. Client always uses BatchMode, StrictHostKeyChecking=yes, ConnectTimeout=10. Never auto-accept changed keys, send passwords or expose a public SSH port.
- NAS `python3` with stdlib `sqlite3`, `fcntl`, TLS CA certificates; Docker CLI and Compose v2 supporting `--pull never`. Executor runs on the NAS host, not inside an unrelated app.
- Existing `/vol1/1000/docker/homehub` is the actual Compose root, existing container `homehub`, existing `data/homehub.db`; script intentionally refuses first-install/bootstrap. Root and scoped paths must not be symlinks. Adequate space for build context, retained image and private backups. Existing data ownership 1000:1000 stays unchanged.
- NAS-only Compose `.env` sets `HOMEHUB_ORIGIN` to the same formal HTTPS origin used by the deployment health checks, plus an instance-specific `HOMEHUB_COLLECTOR_TOKEN` generated as described in the README. Do not put this file in Git or download it.
- NAS can build the digest-pinned Python base image (cached or registry reachable). No registry image publishing is required; release images remain local.
- No concurrent manual changes to this service during deployment. Script locks serialize scripted deploys/rollbacks, not manual 1Panel operations or arbitrary shell commands. Existing tools must continue using this same project root.

## Deployment transaction and isolation

1. Verify archive SHA256 locally, stream only artifact+manifest over strict SSH. A small bootstrap stores immutable content under `/vol1/1000/docker/homehub/releases/<fullcommit>/`; executor is loaded from that checked archive. Nothing is downloaded from NAS.
2. Acquire nonblocking flock at the fixed project's `.release.lock`. Validate all runtime paths and archive regular-file types. Never extract arbitrary tar paths. Validate the staged Compose configuration without printing it, then build the allowlisted source **before replacing live files** into `homehub-portal:<version>-<fullcommit>`. Existing immutable tags must have matching revision labels; they are not rebuilt.
3. Make a private `backups/<UTCtimestamp>-<random8>/`: online SQLite backup (including WAL state via SQLite API), media copy, allowlisted old source and filtered runtime metadata (image ID/tag only). Current image IDs are retained under dedicated tags. If the portal and collector use different images, rollback pins each service to its own previous image. Backups contain sensitive data; stay on NAS with restrictive permissions, never uploaded as Actions artifacts. Initial-password and `.env` are neither read nor copied. The online database backup and media copy are not a single cross-file snapshot; avoid concurrent music uploads while deploying.
4. Briefly stop the HomeHub portal, replace individual allowlisted runtime files with atomic renames, and set installed Compose's fallback image to the immutable release. `HOMEHUB_IMAGE` can override this at invocation. The default in the deployed Compose file is pinned so normal 1Panel/Compose restarts do not revert to a mutable old image. Existing `.env` must not define an unintended `HOMEHUB_IMAGE` override; no script reads or rewrites it. Root/data/project stay in place.
5. `docker compose --project-directory <fixed-root> -f <fixed-compose> up -d --no-deps --no-build --pull never homehub collector`. No OpenResty/router/reverse-proxy/other-container modification, no moving the stack or data, no Compose down, no image prune.
6. Check backend `/api/health` plus public `/api/health`, `/`, `/nav`; the release's health version must match VERSION. Verify authenticated collector readiness from the portal. Execute `python /app/app.py sync-catalog` (optional one-time flag), then recheck. Record `releases/current.json` only on success.
7. Any replacement/start/health/catalog failure attempts automatic **code/image-only** rollback from the freshly retained source+actual image. Failure exits nonzero even if rollback succeeds. If rollback itself fails, retain all backups/artifacts and inspect the service locally; scripts never broaden scope or delete data to "repair" it.

Runtime allowlist is explicit: application/catalog modules, seed, ambient audio, VERSION, Dockerfile, Compose, dockerignore, static assets, README/CHANGELOG and Markdown maintenance docs. Updates cannot replace data, initial password, `.env`, sibling apps or arbitrary host paths. No broad deletion/cleanup is performed. Old unused static files may remain on the host after rollback; the retained image, not host source mounts, defines the actual running code. Image/container recreation retains the same data mount, port `127.0.0.1:48080`, read-only root, UID/GID 1000, resource limits and security options.

The transaction spans source files and a Docker recreation; it is not a filesystem-wide atomic swap. Individual files are atomically renamed while homehub is stopped, and failures restore previous source/image. A host power loss can interrupt this; retained images/backups provide manual recovery. Docker build/exec/Compose output is withheld to avoid accidental secret diagnostics; the client prints phase/backup/result metadata, never credentials. Diagnose unexpected tool failures in an authorized NAS terminal without copying full environment/inspect output into logs.

## Code rollback (data retained)

Use the exact backup basename printed by deploy:

```sh
python3 scripts/release.py rollback --backup 20260101T010101Z-12345678 --dry-run
python3 scripts/release.py rollback --backup 20260101T010101Z-12345678
```

Manual rollback first saves the current state to a new NAS-only backup. It verifies retained image ID, restores allowlisted source and Compose image selection, recreates the HomeHub services and checks backend/public health. Works for original v1.0.0 even though that source has no VERSION/catalog module/release manifest. **It never restores SQLite or media**, so administrator hashes, sessions, settings, custom links and post-deploy data remain intact. Do not prune retained images/backups until the rollback window ends.

**Data rollback is a separate destructive operation and is intentionally not automated.** It loses newer changes/sessions and can regress passwords; require explicit authorization, take a new backup, stop only this service and plan DB+WAL/media consistency. Ordinary code failure is not permission to restore an old database. Forward schema migrations must be reviewed for compatibility with the intended rollback image.

## Optional GitHub Actions deployment

Local `ship` is the normal delivery path. Leave the NAS runner workflow disabled unless configured separately:

- Prefer a trusted private repository. Review members, branch protection and CI; protect `main` and require Checks. CI push/PR checks run on independent `ubuntu-latest` runners without NAS credentials.
- Manually register a dedicated self-hosted runner labelled **homehub-deploy**, on the trusted private network/VPN with NAS access, Python 3.12+ and Node. Do not expose NAS SSH to the Internet. Do not register this privileged runner for untrusted repositories or run untrusted PR code on it. A persistent privileged runner is a trust boundary, not a sandbox.
- Create protected GitHub environment **homehub-production**, restrict deployment branches to main and require authorized reviewer approval. Ensure your GitHub plan actually supports the required environment protection; otherwise leave deployment disabled.
- Provision known_hosts from trusted host identity and the narrowest available NAS deployment SSH identity through the runner administrator, not through repository files. Docker access is effectively root; a genuinely restricted account needs a separately reviewed forced-command/privilege boundary. Do not call an unrestricted root key "least privilege". No credentials are stored in workflow YAML, artifacts or logs.
- Optional repo variable `HOMEHUB_SSH_HOST`; explicitly set repo variable **HOMEHUB_DEPLOY_ENABLED=true** only after prerequisites and authorization. Until then the manual job is skipped. Workflow dispatch on main + protected environment + runner label is required; there is no push/PR deployment trigger. Enable the one-time catalog option only when separately approved.
- Audit third-party Actions and consider pinning full reviewed action SHAs before enabling remote automation. Checkout credentials are not persisted; token permission is contents:read. No SSH action/plugin or registry credential is needed.

The manual workflow checks/packages the clean checked-out commit outside the checkout and invokes the same client. GitHub concurrency and the NAS lock prevent overlapping scripted deployments. No separate deployment server or public NAS ingress is needed.

## Music settings and older code rollback

1.1.1 adds musicAutoplay and content-versioned upload URLs. A normal release preserves existing music settings; the owner-approved initial enablement is a separate settings change, not a repeated deployment default. Default music is managed in the admin UI, not by overwriting production data from seed.

Manual code rollback to 1.1.0 retains all audio/data but that older player does not recognize a relative music URL with `?v=...`. If needed, remove only the query suffix from the music address in its admin settings; do not restore an old database merely to recover playback. Later 1.1.1-compatible code understands both legacy and versioned URLs.

## Test coverage and boundaries

`python3 -m unittest discover -s scripts -v` exercises clean temporary Git archive reproducibility, SHA256 corruption rejection, path/symlink exclusions, image pinning, original-image rollback retaining live data and auto rollback on mocked health failure. Temporary fixture repositories commit only generated test data; production/repository commits are not performed. `python3 scripts/check.py` also runs application tests and JavaScript syntax checks.

These local tests do **not** assert a real NAS Docker/Compose/SSH deployment succeeded. First authorized NAS deployment must verify prerequisites and observe real backend/public health. Keep the printed rollback backup until the release is accepted.
