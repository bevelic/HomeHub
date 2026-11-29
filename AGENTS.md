# Homehub development rules

## Scope and data safety

- This directory is an independent Git repository for the portal only. Parent workspace asset notes are not part of this repository.
- Never commit/download NAS data, credentials, initial passwords, cookies, full configurations or deployment backups. Tests generate credentials only in temporary directories.
- App content lives in SQLite on NAS. Code releases must preserve passwords, active sessions, settings, custom URLs/names, private flags and intentional deletions.
- Keep catalog_key immutable. The bundled seed.json holds generic settings and categories only. Keep actual service entries and production-specific addresses out of tracked configuration; maintain them in the admin UI, the NAS-only data/seed.json or the NAS-only .env as appropriate. Verify URLs and launch behavior. Sync preserves existing entries and deletions; --publish-existing needs separate owner approval.
- fnOS token-protected apps use launch_mode=fnos with desktop instructions. Never fabricate launch tickets, bypass authentication, or create clickable database/data ports.

## Development workflow

1. Work on a branch; inspect existing code before editing.
2. Add/adjust regression tests for behavior changes. Frontend is plain HTML/CSS/JS; backend and release scripts use Python stdlib. Do not add production CDN/build dependencies casually.
3. Run `python3 scripts/check.py` and `git diff --check` from this repository root.
4. Optional frontend formatting: `npx --yes prettier@3.6.2 --write static/app.js static/styles.css static/index.html`.
5. Review the diff, bump VERSION and update CHANGELOG.md, then commit. Check Git author identity before the first remote push.
6. For requested project changes, finish with a fast-forward push to origin/main, deploy that same checked commit on the Homehub NAS, and verify the result. The owner gave standing authorization for this sequence on 2026-11-30. Use `python3 scripts/release.py ship` with the configured SSH host and HTTPS origin. Package only clean committed source. Honor any explicit scope limit for the current request.

## Deployment boundaries

- Use the checked release tool, SHA256 manifest and strict SSH host-key checking for the authorized deployment above. Other targets or a new remote need explicit approval.
- Existing NAS stack/data path and loopback-only app port stay unchanged. Rebuild or restart only Homehub's portal and its collector; do not modify fnOS trim_nginx, OpenResty sites, router, DNS or other containers as incidental cleanup.
- Backups remain on NAS. Ordinary rollback restores code/image, never live DB/media. Destructive data recovery requires separate approval.
- GitHub CI can run on hosted runners. NAS deployment is opt-in/manual, trusted-main-only, self-hosted, protected-environment; never execute deployment credentials for untrusted PRs or open NAS SSH to the Internet for convenience.
- Do not create/push a remote repository without owner approval.
