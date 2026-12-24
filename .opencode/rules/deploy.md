---
globs:
  - 'Makefile'
  - 'Dockerfile'
  - 'docker-compose.yml'
  - 'config/**'
  - 'app/**'
  - 'app_entrypoint.sh'
  - 'backup_auth_token.sh'
keywords:
  - deploy
  - rollback
  - acer
  - snapshot_processor_creds
---
# Deployment — building and shipping `snapshot-processor` with GitHub Actions

**Status: GitHub Actions CI and deploy workflows are committed and active on
the `master` branch.** The repo compose deliberately does not use compose
`secrets:`; runtime 1Password credentials come from the host `.env` (mode
`0600`). Verify the live stack with §6 before changing it.

Reference implementation: `tailucas/simple-app` (`.opencode/rules/github-actions.md`).
Runner facts: home-lab `.opencode/rules/github-runner.md`, `docs/ci-deploy.md`.
This file covers only what is different for **this** app.

## 1. What this application is

The camera **ingest and object-detection** service:

* a **pyftpdlib FTP server** — cameras upload snapshots to it;
* an **Ultralytics/torch CPU** object-detection pipeline that decides whether a
  frame contains anything interesting;
* **pydrive2** upload to Google Drive, plus a RabbitMQ notification;
* two cron jobs: `backup_auth_token` and `cleanup_snapshots`.

It is the heaviest and the most state-bearing of the three, and it is the only
one that holds a credential **file** you cannot regenerate.

## 2. Runtime contract

| Requirement | Detail |
|---|---|
| **Google OAuth token** | `data/snapshot_processor_creds` — see §3. **Irreplaceable.** |
| **1Password Connect** | Runtime dependency: `app/ftp_server.py` uses `Creds()`. The repo compose deliberately does not declare `secrets:`; the host `.env` (mode `0600`) supplies `OP_CONNECT_HOST=http://host.docker.internal:8082`, `OP_CONNECT_TOKEN` and `OP_VAULT`. |
| **FTP data ports** | `21` plus the published passive range `30000-30009`. These must stay in step with `FTP_PASV_MIN_PORT`/`FTP_PASV_MAX_PORT` in `.env`; drifting one without the other gives a server that authenticates and then hangs on `LIST`. |
| **`settings.yaml`** | Copied into the image; contains the `[gdrive]` section whose `creds_file` points at the token above. |
| **`config/` + `config/cron/`** | `backup_auth_token` and `cleanup_snapshots` jobs are registered at build time via `app_setup.sh`. |
| **Locale** | `LANG`/`LANGUAGE`/`LC_ALL` in `.env`. |

The build needs **no** secret. But note §5.3: it is **not reproducible from
`uv.lock` alone**.

## 3. `./data/` — what it is, and the rules

`/home/tai/snapshot-processor/data` (bind-mounted at `/data`, **1.1 GB** on
2026-11-27):

| Path | What it is | Replaceable? |
|---|---|---|
| `snapshot_processor_creds` | **Google Drive OAuth token.** Written by `gauth_configure.py` after an interactive authorisation. | **No.** Without it the container attempts interactive OAuth at start-up, which cannot succeed headless — the app then serves nothing. |
| `ftp/uploads/` | Camera uploads awaiting detection/upload. The bulk of the 1.1 GB. | Yes — but see below. |
| `detect/` | Detection outputs. | Yes. |
| `fetch_*.jpg` | Frames fetched for inspection. | Yes. |
| `cron-std{out,err}---supervisor-*.log`, `ftp-stderr---supervisor-*.log` | supervisord-captured output. | Yes. |

Rules:

* **Never recreate or clear `data/`.** Losing `snapshot_processor_creds` is the
  one failure here that no rebuild fixes.
* **Back up the token file separately** from the bulk — it is a credential and it
  must not travel to a CI runner. `.dockerignore` excludes `data/` wholesale.
* The 1.1 GB is **why `.dockerignore` matters most in this repo**: without it
  every CI build uploads the whole tree as build context.
* `cleanup_snapshots` prunes uploads, so the size is self-managing — but it also
  means "the directory looks smaller after a deploy" is expected, not a bug.
* Ownership must stay uid 999 (`app`); a root-owned token file makes Drive upload
  fail with a permission error that reads like an auth error.

## 4. Current deployment (verified 2026-11-27, read-only)

| Fact | Value |
|---|---|
| Host / dir | `acer`, `/home/tai/snapshot-processor` |
| Container | `snapshot-processor-app-1`, image `tailucas/snapshot-processor`, up, `restarts=0` |
| Ports | 21 (FTP), 30000-30009 (passive), 8080, 8090 |
| Image ref | `tailucas/snapshot-processor:latest` (`lab_image_snapshot_processor`) |
| Catalog | `ansible/vars/container_catalog.yml` → `snapshot-processor` |
| Secrets live | Host `.env` (mode `0600`) carries `OP_CONNECT_HOST=http://host.docker.internal:8082`, `OP_CONNECT_TOKEN` and `OP_VAULT`; compose `secrets:` is not used |
| `data/` | 1.1 GB, dominated by `ftp/uploads/` |
| Repo | `tailucas/snapshot-processor`, branch **`master`** |

## 5. What is specific to this project

1. **Branch is `master`, not `main`.**
2. **`hostname:` was a copy-paste bug**: `hostname: ${DEVICE_NAME:-base-app}`.
   Fixed to `snapshot-processor`. It only shows in `docker inspect`/syslog, so it
   never caused a visible failure — which is why it survived.
3. **The build is heavy and only partly reproducible.**
   `python_setup.sh` installs from `uv.lock`, but the Dockerfile then runs
   `uv pip install ultralytics opencv-python-headless torch torchvision numpy
   matplotlib polars pyyaml pillow psutil requests scipy ultralytics-thop`
   **outside the lock file**. Expect:
   * a slow, multi-GB CI build (torch CPU wheel), and
   * dependency drift that `uv.lock` does not pin.
   Pinning those is a separate, deliberate change; do not "fix" it in a CI commit.
4. **`uv sync --reinstall-package app` is load-bearing.** Both this project and
   `tailucas_pylib` ship a `config_interpol` console script; whichever installs
   last wins. The reinstall keeps this project's wrapper, which stops pylib's
   import-time log records from landing in the stdout that
   `base_entrypoint.sh` redirects into `app.conf`. Removing it breaks config
   interpolation in a way that looks like a missing environment variable.
5. **`ruff` and `mypy` are both clean** on `app/` (5 source files), so CI gates on
   both — cheap compared with the image build.
6. **No Java**, so no Maven-`PATH` concern. `.python-version` is already `3.14`.

## 6. Verifying a deploy

The job asserts on **container state**, not on log text, and it distinguishes a
recreate from a no-op:

```bash
# Recreate the stack step
docker compose ps -q app > "${RUNNER_TEMP}/app-container-before"
docker compose up -d --remove-orphans

# Verify step
cid=$(docker compose ps -q app)
if [ "${cid}" = "${before}" ]; then
  # image digest unchanged, so compose left the container alone:
  # there is no startup to observe, only state to assert
  test "$(docker inspect -f '{{.State.Running}}' "${cid}")" = true
  docker inspect -f '{{.State.Health.Status}}' "${cid}"   # healthy, from the base image
else
  # fresh container: wait for supervisord, let an early crash surface
  docker logs "${cid}" 2>&1 | grep "success: app entered RUNNING state"
  sleep 45                 # the ML stack is slow to initialise
  test "$(docker inspect -f '{{.State.Running}}' "${cid}")" = true
  ! docker logs "${cid}" 2>&1 | grep "exited: app"        # log belongs to this deploy
  test "$(docker inspect -f '{{.RestartCount}}' "${cid}")" = 0
  test "$(docker inspect -f '{{.State.Health.Status}}' "${cid}")" = healthy
fi
test -s /home/tai/snapshot-processor/data/snapshot_processor_creds   # token intact
```

The last assertion in each branch comes from the **base image** (`base-app`
a8a9687 onward): it ships `[unix_http_server]` in `supervisord.conf` and declares
`HEALTHCHECK /opt/app/healthcheck.sh`, which fails unless every supervised program
is `RUNNING`. That is a live signal, so it is worth asserting on a container this
deploy did *not* replace; an image built before it reports `none`, and the job
prints that rather than failing.

Two traps this avoids, both of which produced **false failures** on 2026-11-28:

* **`pipefail` + `grep -q`.** `grep -q` exits at the first match, `docker logs`
  then dies of SIGPIPE (141), and `set -o pipefail` reports the *pipeline* as
  failed even though the pattern matched. The job's `log_matches` helper writes
  the log to a file first and matches that instead.
* **Stale log history.** `grep "exited: app"` over a long-lived container fails
  the deploy for a restart that happened hours ago — including the sentry-caught
  `ValueError` crash of 2026-11-28 08:00:58. The check is only meaningful for a
  container this deploy created, so it is gated on the id having changed.

Why the checks look like this:

* The app exposes no endpoint, and supervisord had **no control socket** in the
  base image until `base-app` a8a9687 (`supervisorctl status` used to fail with
  `unix:///data/supervisor.sock no such file`). That change enables the socket and
  ships `healthcheck.sh`, so the container now reports a real health status; an
  image built before it reports `none` and the job only prints that.
* The app's own log lines do not reach `docker logs`; there is no `Startup
  complete.` landmark in this project to grep for. Supervisord's "entered RUNNING
  state" is the only landmark, short of adding an endpoint.
* Port 21 is accepted by `docker-proxy` but returned **no FTP greeting** on
  2026-11-27 despite `RUN_FTP_SERVER=true`, so a TCP connect proves nothing. If
  that is investigated later, an FTP `220` banner would be the better assertion —
  but do not build a gate on today's behaviour.
* `ss -ltn` is worthless here for the same reason.
* `healthcheck.sh` proves the supervised programs are RUNNING, not that the
  pipeline is making progress: a wedged thread is invisible to it. The signal for
  that already exists (`event.heartbeat.<device>` on RabbitMQ, `capture_time`/
  `detect_time` gauges), so a readiness check would belong there rather than in a
  synthetic endpoint.

The genuinely meaningful checks are outside the deploy job: a camera upload
arriving, a detection appearing in `data/detect/`, or a Drive upload landing.

## 7. If a host still has the pre-migration secrets layout

The repo contract is: `docker-compose.yml` has no `secrets:` block, and the host
`.env` carries `OP_CONNECT_HOST=http://host.docker.internal:8082`,
`OP_CONNECT_TOKEN` and `OP_VAULT` (mode `0600`). If a host still has the old
layout, migrate it in this order before deploying:

1. Confirm `data/snapshot_processor_creds` exists and is non-empty, and take a copy
   **outside** `data/` (it is the only unrecoverable thing here).
2. Add the three `OP_*` values to the host `.env` (mode `0600`). Use the values already
   inside the running container at `/run/secrets/op_connect_token` and
   `/run/secrets/op_vault` without printing them.
3. Remove the `secrets:` block from the host compose so it mirrors the repo.
4. Prove it with `env -u OP_CONNECT_TOKEN -u OP_VAULT docker compose up -d --force-recreate`,
   then confirm the container stays up and `data/` still holds the token file.
5. Only then allow `deploy.yml` to run.

## 8. Related documents

| Document | Why |
|---|---|
| `tailucas/simple-app` → `.opencode/rules/github-actions.md` | reference implementation and environment/1Password rules |
| `tailucas/net-tool` → `.opencode/rules/deploy.md` | the supervisord-based verification pattern this file reuses |
| home-lab → `docs/ci-deploy.md` | adoption checklist and ownership boundary |
| home-lab → `.opencode/rules/github-runner.md` | runner names, groups, labels, silent-failure pitfalls |
| home-lab → `.opencode/rules/observability.md` | why "no metrics appear" is a wiring question, not a deploy failure |

