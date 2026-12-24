---
globs:
  - "app/**"
  - "pyproject.toml"
---

# snapshot-processor Messaging Patterns (ZeroMQ, RabbitMQ)

snapshot-processor uses two messaging technologies for two different jobs.
They are **not interchangeable** and are documented in separate sections
below. The guiding rule is to match the transport to the boundary it crosses:

- **ZeroMQ** moves data between threads *and* between our own processes, with no
  broker: `inproc://` inside a process, `ipc://` between the two programs in the
  container (see §1.4).
- **RabbitMQ** moves data *between* processes/services, through a broker.

The Python implementations live in `app/__main__.py` and the shared
`tailucas_pylib` dependency (`zmq.py`, `app.py`, `rabbit.py`). The `mq` extra
in `pyproject.toml` (via `tailucas-pylib[mq]`) pulls `pika` (RabbitMQ) and
`pyzmq` (ZeroMQ).

---

Generic `tailucas_pylib` messaging usage lives in
`agent-toolkit/rules/15-tailucas-pylib-messaging.md`. This file records
snapshot-processor's own wiring.

## 1. ZeroMQ specifics

The in-process pipeline in `app/__main__.py` is:

```
Snapshot (PUSH) ──► ObjectDetector (PULL→PUSH) ──► RabbitMQRelay (PULL)
UploadEventHandler (PUSH) ──► GoogleDriveUploader (PULL)
```

Use `ZmqRelay`, `ZmqWorker` and `exception_handler` from `tailucas_pylib` per the
global rule. The FTP completion path is project-specific:

### 1.4 The cross-process completion channel (`ipc://`)

The FTP server is a **separate program** (`uv run ftp`, its own supervised
entry) from the pipeline (`uv run app`), so a ZeroMQ `inproc://` socket cannot
reach it. When two of *our own* processes need to talk, they use the same
PUSH/PULL pattern over the `ipc://` transport — a unix domain socket, no
broker, no network:

```
FTP server (PUSH, connects) ──ipc──► FtpUploadListener in the app (PULL, binds)
```

- **One purpose:** the FTP server reports that a transfer completed
  (`on_file_received`), with the path, size, mtime, user and client address. On
  the file system a finished upload and one still being written are
  indistinguishable, and only the process doing the transfer knows the
  difference — this is that knowledge crossing a process boundary.
- **The consumer binds, the producer connects**, matching the pylib convention
  (`exception_handler`/`Closable` bind `PULL`/`PUB`/`REP` and connect
  `PUSH`/`REQ`). `send(..., NOBLOCK)` with `LINGER=0` means a notification can
  never block a transfer or a shutdown.
- **The queue is deliberately shallow and never straddles a reconnect.** The
  producer sets `ZMQ_IMMEDIATE=1` and a small `SNDHWM` (64), so a hint is queued
  only onto a completed connection, and never behind more than a handful of
  others. A hint that arrives an hour late has no value — the file has settled and
  the watcher has usually handled it — so failing fast is better than a deep
  buffer: when the receiver is restarting or behind, the notification is dropped
  and the file system event carries the upload. Start order still does not matter
  for correctness, only for whether a given hint is delivered.
- **Congestion is reported once, not per upload.** A dropped hint is a tolerated
  condition, so `FtpUploadNotifier` logs the first failure of an episode at
  WARNING and the rest at DEBUG (both carrying `dropped_notifications`), then one
  INFO recovery record with the count when the channel takes a hint again. A
  saturated channel must not read like a broken one, and the recovery record is
  what makes the loss countable.
- **Payloads are MessagePack** (`umsgpack`), never pickle: `recv_pyobj` would
  accept arbitrary pickles from anything that can reach the socket.
- **Notifications are advisory.** The receiver still treats a message as "look
  at this path now": it validates the path is inside the snapshot root and maps
  to a configured camera, compares the reported size with what is on disk, and
  the consumer still reads, size-checks and decodes the file. The watchdog
  triggers stay in place, so a missing or broken channel degrades the pipeline
  to exactly its previous behaviour rather than losing uploads. The listener
  therefore runs with `shutdown_on_error=False`: it is an optimisation, never a
  hard dependency (`FTP_NOTIFY_URL=""` disables it on both sides).
- **Duplicates are expected.** The same upload can arrive twice (notification
  and `IN_CLOSE_WRITE`), so `UploadEventHandler.on_fs_event()` serialises on a
  lock and its path cache makes the second report a no-op.

**Rule:** cross-process ZeroMQ is for *our own* programs in one container and
for advisory signals. Anything that must not be lost, or that crosses to
another service, goes over RabbitMQ (below).

---

## 2. RabbitMQ specifics

`app/__main__.py` uses `tailucas_pylib.rabbit` classes per the global rule:

- `ZMQListener` is the control listener: exchange `<mq_exchange>_control`, topic
  `event.trigger.<device_topic>` → `URL_WORKER_APP`.
- `RabbitMQRelay` publishes image events and heartbeats on
  `event.notify.<device_topic>` / `event.heartbeat.<device_topic>`.

Project-specific exchange, topic and routing-key values come from
`config/app.conf` and the deployment environment.

## 3. MQTT

MQTT is **not used** in snapshot-processor: there is no `paho-mqtt`,
`mosquitto` or MQTT configuration in the project, and the `mq` extra does not
install an MQTT client. See the global messaging rule if a future integration
needs it.
