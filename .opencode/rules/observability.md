---
globs:
  - 'app/**'
  - 'config/**'
  - 'tests/**'
  - 'Makefile'
---
# snapshot-processor Observability Rules (OpenTelemetry via pylib)

snapshot-processor gets its OpenTelemetry (OTEL) support entirely from the
`tailucas-pylib` dependency (`monitoring` extra). The application code does
**not** call `setup_otel()`, import the OTEL SDK, or construct exporters —
provider setup, the experimental logs SDK, and exporter construction all live
in `tailucas_pylib`. The exporter target comes from the standard
`OTEL_EXPORTER_OTLP_*` env vars (protocol defaults to `grpc`; `http/protobuf`
is also supported). These rules document what a fork must preserve.

## 1. General Pattern (language-agnostic)

- **Identity comes from standard env vars, not code.** `service.name` comes
  from `OTEL_SERVICE_NAME`; extra resource labels from
  `OTEL_RESOURCE_ATTRIBUTES` (e.g. `deployment.environment`);
  `service.instance.id` from `APP_NAME` (pylib passes it explicitly to
  `Resource.create`). Never hardcode `service.name` as an explicit resource
  attribute: SDK merge precedence lets an explicit (or empty) value override
  the env var and degrade to `unknown_service`. In this project
  `OTEL_SERVICE_NAME`/`OTEL_RESOURCE_ATTRIBUTES` are **optional** — if unset,
  the SDK falls back to its defaults.
- **Logs ride the trace.** pylib bridges the platform logger into OTEL at
  import time (`LoggingHandler` at level `NOTSET` on the pylib logger). Log
  records emitted inside an active span automatically carry
  `trace_id`/`span_id`, giving log↔trace correlation for free.
- **Errors are span data.** `tailucas_pylib.tracing.record_exception(exc)`
  records the exception on the current span and sets ERROR status; it is
  invoked automatically by `exception_handler` and is available for explicit
  use. Telemetry must not replace existing error handling.
- **Graceful shutdown flushes.** `tailucas_pylib.tracing.shutdown()` flushes
  and shuts down every provider, guarded so exporter errors never break app
  teardown. It is called from `die()` (pylib `threads.py`), so the app's
  normal shutdown path flushes telemetry.
- **Batching needs an exit flush.** `BatchSpanProcessor`,
  `BatchLogRecordProcessor`, and `PeriodicExportingMetricReader` all buffer;
  without the shutdown flush, short runs export nothing. The pylib `die()`
  path provides this.

## 2. Python-specific (`app/`, opentelemetry-python)

- **OTEL bootstrap lives in `tailucas_pylib`.** `app/__main__.py` does not
  call `setup_otel()` or import the SDK directly; provider setup, the
  experimental logs SDK (`opentelemetry.sdk._logs`,
  `...proto.grpc._log_exporter`), and exporter construction all live in the
  external `tailucas_pylib` dependency. The exporter interface to reference
  there is `LogRecordExporter`; `LogExporter` is a deprecated subclass and
  will fail type checks. Exporters are built with default constructors so
  endpoint/protocol come from the standard `OTEL_EXPORTER_OTLP_*` env vars.
- **`Resource.create()` precedence (SDK ≥1.44):** explicitly passed
  attributes win over `OTEL_SERVICE_NAME`. pylib passes only
  `service.instance.id`; the SDK's env detector supplies `service.name`.
- **Log bridge goes on the pylib logger** (`logging.getLogger(APP_NAME)`)
  with level `NOTSET`; the logger's own level governs. Remember
  `LOG_LEVEL` gates bridged records: with the level unset, effective
  `WARNING` silently drops `INFO` demo logs.
- **Keep mypy clean across the protocol branch:** pylib annotates the
  selected exporters with the SDK interfaces (`SpanExporter`, `MetricExporter`,
  `LogRecordExporter`) and aliases the per-protocol imports
  (`GrpcOTLPSpanExporter`/`HttpOTLPSpanExporter`).

## 3. Metrics in this project

The application creates **synchronous OTEL instruments** from the module-level
`meter = metrics.get_meter(APP_NAME)` in `app/__main__.py`. Its operational
metrics are:

- **OTEL gauges** (`meter.create_gauge`, recorded with `.set()`): `capture_time`,
  `snapshot_handoff_time`, `detect_time` (all `ms`), `detect_confidence` (`%`)
  and `detect_classes` (count). Emitted from `Snapshot` and `ObjectDetector` in
  `app/__main__.py`.
- **OTEL counter** (`meter.create_counter`): `image_source`, incremented once
  per image entering the pipeline, tagged `source=fetch|upload` and
  `device=<normalised device label>`.
- **CloudWatch counters** (`tailucas_pylib.aws.metrics.post_count_metric`):
  `Errors` and similar counters posted to the `automation` namespace.

**Rule — an attempt must be countable.** `detect_classes` is recorded once per
*completed* inference, by either engine, tagged
`device`/`image_source=fetch|upload`/`engine=local|rekognition`; its value is the
number of distinct object classes recorded, **including zero**. Zero is a real
sample — "the model ran and matched nothing" — and must be posted, because the
*absence* of a sample states something different: no attempt was made (the gate
was closed by a feature flag, no engine was available, the file was a detection
artefact relayed without inference, or the image failed to decode). That
distinction is otherwise only visible in DEBUG logs, which production does not
emit. `detect_time` proves *that* a model ran but carries no detail about what it
found, and `image_source` is incremented by `Snapshot` before the hand-off, so
neither can answer "was this snapshot analysed, and to what end".

**Rule — prefer gauges over histograms.** A histogram multiplies every
attribute set by the explicit bucket boundaries (the SDK default has 14, i.e.
15 buckets) plus count/sum/min/max series; an instrument such as
`detect_confidence` tagged with the ~80 YOLO/Rekognition class names therefore
produced thousands of series. Gauges record a **single last-value-per-attribute-
set** series. The tradeoff is deliberate: gauges do **not** carry
p50/p95/p99 or peak latency, so do not base a latency percentile dashboard on
them — reach for a histogram (with a *narrow* attribute set) if that is needed.

**Rule — device tags are normalised.** `normalize_device_name()` lowercases a
device label and replaces every run of non-alphanumerics with `_`
(`"Back Door"` → `back_door`), so all metrics share one device vocabulary and
can be joined. Tag with this value under the `device` key; do not pass the
human-readable label or the derived `device_key` (`"Back Door camera"`) as an
attribute — that doubles cardinality for no query value.

**Rule — the device label comes from local configuration, not the trigger.**
Both ingestion paths (a camera trigger, and an FTP upload) must resolve to the
same label, so `Snapshot.process_message()` prefers the `location` the camera
profile already holds (`[output_location]` in `config/app.conf`) and only falls
back to the trigger's `device_label`. A publisher's label is not trustworthy:
event-processor's `OutputConfig.getDeviceLabel()` returns its `device_key` when
no label is configured, so a triggered fetch was tagged `back_door_camera`
while the same camera's uploads were tagged `back_door`.

The pylib `monitoring` extra wires the OTEL metric readers
(`PeriodicExportingMetricReader`, 60s default interval), so a gauge's value is
the **last** sample recorded in each export window. If OTEL instruments are
introduced, follow the pylib conventions: create tracers/meters/instruments
after the providers are registered (thread constructors run after import),
and prefer a short export interval (~10s) in demo code so data appears
promptly.

## 4. Verification Pattern

- Run `ruff check .` and `mypy app/` at the project baseline.
- Verify the pylib OTEL bootstrap by setting `OTEL_EXPORTER_OTLP_ENDPOINT`
  (or the standard `OTEL_EXPORTER_OTLP_*` vars) and confirming log records
  carry nonzero `trace_id`/`span_id` at a local stub collector.
- `OTEL_SDK_DISABLED=true` suppresses export while spans still record in
  memory — assert on what leaves the process, never on `isRecording()`.

## 5. Sentry (event payload bounds)

Sentry is a **separate pipeline** from OTEL. `tailucas_pylib` calls
`sentry_sdk.init(send_default_pii=True)` at import time, and the SDK's default
`LoggingIntegration` turns every `ERROR`-level log record into an event, so
`log.error()`/`log.exception()` reach Sentry without any explicit capture.
`tailucas_pylib.tracing.record_exception()` does **not** — it writes to the
active OTEL span only. A failure can therefore appear in Loki/Tempo and be
missing from Sentry, which is what happened here.

- **The SDK defaults are unbounded.** `include_local_variables=True` and
  `max_value_length=None`, so every frame local is serialised in full. In this
  application the frame locals of `ObjectDetector.process_message` hold the raw
  snapshot bytes *and* the publisher payload holds a second copy, which made a
  single detection error a multi-megabyte event.
- **Sentry discards oversized events silently.** Anything over 1 MB is rejected
  server-side as `invalid: too_large:event`; the client gets no error, the log
  line looks fine, and the issue never appears. Use
  `find_dropped_events(dataset="errors")` to confirm — an empty accepted set
  with `too_large:event` drops is the signature.
- **`main()` re-initialises the SDK with a bound.** `configure_sentry()` sets
  `max_value_length=SENTRY_MAX_VALUE_LENGTH` (1 KiB per string, so locals stay
  useful) and installs `sentry_before_send`, which measures the serialised
  payload, sheds `frame_variables`/`extra`/`breadcrumbs` when an event is still
  too big, and logs `Dropping oversized Sentry event` rather than losing it
  without a trace. Re-initialising is safe: it inherits the DSN from
  `SENTRY_DSN`, keeps the pylib's `ignore_logger()` list, and does not double
  capture events.
- **Rule:** never log a raw camera artefact. Report the failure with scalars
  (`image_size_bytes`, `file_path`, the exception text) and let the log-derived
  event stay small enough to ingest.

## 6. Trace continuity across a file drop (detection sidecars)

An FTP upload is the one hand-off with **no message to carry an OpenTelemetry
context**: the producer writes a file, this process is woken by a file system
event minutes later, and `extract_context(None)` yields an empty context — so
without help every uploaded detection starts its own trace, and "the dog in the
pool" is two unrelated traces in two services.

`camera-checker` solves that by naming its trace in the still's JSON sidecar
(`camera-checker/.opencode/rules/ftp.md` §2):

```json
{"schema":"camera-checker/detection/v1","detected_class":"dog",
 "trace_id":"4bf92f3577b34da6a3ce929d0e0e4736","span_id":"00f067aa0ba902b7", "…":"…"}
```

`trace_id`/`span_id` are the ids of the producer's `zone.event` span — the
decision that produced the file. The pair is **present-only**: with telemetry off
the producer writes no trace at all, and a made-up id would be worse than none.

Rules for consuming it:

- **`file_trace_context(carrier, snapshot_path)` is the only place a parent is
  chosen.** A carrier wins (it is the live path); the sidecar is the durable
  fallback, so a file reprocessed after a restart still joins its producer's
  trace. The function returns the source so the span can state it —
  `trace_source` is `carrier`, `detection_metadata` or `root`.
- **Only a detection artefact may choose a trace.** The reserved `detect_`
  namespace is what makes a sidecar authoritative; a stray JSON beside a camera
  upload must never be able to pick a parent.
- **Validate through the propagator, then prove it.** The pair becomes a W3C
  `traceparent` and goes through `propagate.extract`, so all-zero or malformed
  ids are rejected by the standard parser; the extracted trace id must then equal
  the one the sidecar named, or an ignored carrier would silently hand back the
  ambient context. An unusable pair is reported (`Ignoring unusable detection
  trace metadata`) and dropped — a root span is a better outcome than a wrong
  parent.
- **The parent is remote** (`is_remote=True`) and sampled, so this process's
  spans, the device event it publishes (`inject_context()` in the payload) and
  everything downstream of that stay in the producer's trace.
- **The span says where the trace came from** (`trace_source`), and a continued
  trace logs one DEBUG record (`Continuing producer trace from detection
  metadata`) — otherwise "did it pick this up?" is unanswerable from the log.

The corresponding producer-side contract lives in `camera-checker`:
`.opencode/rules/ftp.md` §2 (what the sidecar carries) and
`.opencode/rules/observability.md` §6c (why the context travels in the queue entry,
never on `Alert`).
