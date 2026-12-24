---
name: Snapshot Processor Ops
description: 'Use when operating or changing snapshot-processor (FTP camera uploads, object detection, Google Drive upload/archive and RabbitMQ events).'
---

# Snapshot Processor Ops

Read the relevant `.opencode/rules/` files: `coding.md`, `config.md`, `container.md`, `deploy.md`, `mq.md`, `logging.md`, `observability.md`.

## Verification reality

- There is **no test target and no pytest test suite**. The only local gate is `make lint` (`ruff format .`, `ruff check .`, `mypy app/`). Never claim tests passed unless you actually ran added tests.
- For end-to-end image-path verification, ask before running `automation-tests` `make test-image` / `test-image`: it writes to the live FTP server and can send a real Telegram message.
- `make shell` opens a shell in the app container.

## Safety

- Never read, print or commit `.env`; never print the Google OAuth token.
- Do not trigger live snapshots, Drive uploads/archival or FTP writes casually.
- `data/` is live state (FTP uploads plus `snapshot_processor_creds`, the only unrecoverable file). Keep uid 999 ownership; never delete it.
- Deploy is on `acer`, branch `master`; the deploy preflight requires a non-empty `/data/snapshot-processor/data/snapshot_processor_creds`.

## Project map

- `app/__main__.py` (~2,778 lines): `Snapshot`, `ObjectDetector`, `GoogleDriveUploader`, `GoogleDriveArchiver`, `UploadEventHandler`.
- `app/ftp_server.py`: `pyftpdlib` FTP server; port 21 with passive range 30000–30009, root `/data/ftp`, upload root `/data/ftp/uploads/snapshots`, camera directories from `INPUT_n_LOCATION` lower-cased without spaces.
- `app/gauth_configure.py`: interactive Google OAuth flow when `data/snapshot_processor_creds` is missing/empty; do not run headless.
- Detection supports AWS Rekognition and local Ultralytics YOLO by feature flags; live uses the local face model `yolov12m-face.pt`. Event detail preserves the model label (`1 face(s)`).

## Debugging traps

- `INPUT_9_LOCATION`/`INPUT_9_TYPE` alone are not enough: `config/app.conf` must contain the `I9` placeholders and `FTP_CREATE_DIRS` must include `snapshots/test`.
- `UploadEventHandler` acts only on `IN_CLOSE_WRITE`/rename, deduplicates the FTP ZMQ notification against the watchdog event, and queues non-image/detection artefacts for cloud archiving.
- `detect_*` and other derived snapshots already carry detection results; the app must never re-run the model over them. A sidecar with the same stem supplies classes and optionally trace context.
- FTP `530 Authentication failed` usually means explicit `FTP_USER`/`FTP_PASSWORD` or a leaked shell variable disagrees with the `FTP` item.
- Config generation uses `dot_env` from the uv tool cache (`make configure`); `config_interpol` expands `%(VAR)s` at container start.
