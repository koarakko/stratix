# Measuring regional ingress failover

Run only against a Stratix probe you operate in a controlled exercise.
The sampler sends sequential GET requests to `/`, each over a new connection.
A valid response names Tokyo or Osaka. A `200` from `/healthz` does not
identify the serving Region and is not a substitute for this measurement.

Before introducing a fault, make sure traffic from the measuring host reaches
the source Region. Start the sampler with a new marker path that does not exist:

```sh
python3 -m infra.probe.failover_sample "http://${PROBE_HOST}" \
  --source ap-northeast-1 --target ap-northeast-3 \
  --count 120 --interval 1 --timeout 2 --streak 3 \
  --fault-marker /tmp/stratix-drill-unique.marker > drill.json
```

From a separate terminal on the **same host and monotonic clock**, record the
independently observed fault instant, not the first failed HTTP request. Capture
the timestamp at observation time; if writing later, pass that captured value.
For a manual observation that can be recorded immediately:

```sh
python3 -c 'import time; print(time.monotonic_ns())' > /tmp/stratix-drill-unique.marker
```

Record what the marker means in the drill notes (for example, fault observed
rather than fault command submitted). The sampler does not induce a fault or
operate AWS APIs. Keep sampling after the marker and potential convergence.

The JSON report contains every request outcome, region counts, overall and
post-marker error fractions, and the largest gap between request starts.
A request that starts before the marker is excluded from post-marker metrics.
A switch requires a source success completed before the marker, then the
configured consecutive target successes: an error or another Region resets
the count. Times are measured from the marker to the **completion** of the first
and last responses in the first confirmed streak. A missing or invalid marker,
missing baseline, or unconfirmed streak leaves those fields null and returns
status 1 in drill mode. After confirmation the sampler still checks every
request. Any later error or response from the source Region makes the drill
return status 1, even if traffic recovers before the last sample. The first
confirmation timings remain available. `target_final_streak` counts target
successes in a row at the end of the sample window;
`post_confirmation_non_target_samples` counts all later non-target samples,
not incidents. A source HTTP 200 counts here but not as an HTTP error.
Both fields are zero when there is no valid source baseline. With no marker
the tool runs in observation mode only and does not make a pass/fail claim.

These are observations for new connections from one client, not exact RTO, RPO,
a load test, or evidence of continued order writes. Test existing connections
and both-endpoints-unhealthy behavior separately. In particular,
[Global Accelerator can route to unhealthy endpoints when no healthy ones are available](https://docs.aws.amazon.com/global-accelerator/latest/dg/about-endpoints-endpoint-weights.unhealthy-endpoints.html).
Do not use HTTP health or ingress convergence to grant application write authority.

Local regression checks (no AWS resources):

```sh
python3 -m unittest discover -s tests -p '*probe*.py'
python3 -m unittest discover -s tests -p 'test_failover_sample.py'
```

## Existing client connections (local regression)

`infra.probe.held_probe.HeldProbe` opens a single client-facing HTTP(S)
socket explicitly. Repeated `sample()` calls use that socket only; the
client cannot silently open another connection. A new instance is required
for reconnection. Every sample records a monotonic start and completion
time, HTTP outcome, Region and session end reason. A declared HTTP close,
EOF/reset and timeout are separate outcomes. A timeout discards the
session but does not establish that TCP was disconnected.

The local HTTP/1.1 fixture fixes the Region and a unique identity for each
accepted connection. Switching its route affects only new connections.
The regression demonstrates:

1. A held connection starts in Tokyo.
2. A fresh connection reaches Osaka while the *same* old connection
   still returns Tokyo.
3. The fixture closes that old connection without a response; the client
   observes EOF and cannot silently reconnect.
4. Only an explicitly created new connection reaches Osaka.

It also checks HTTP/1.0 server closure, explicit HTTP/1.1 close, timeout
and bounded unsuccessful recovery. The `summarize_recovery` helper reports the last successful response
on the old socket, session end, observed disconnect and first validated
target response separately; an unobserved event is null. These are
client observations, not the exact time of a network failure. In
production Global Accelerator can terminate client TCP at its edge;
the client socket identity alone does not identify the backend socket.
See [Global Accelerator idle timeout and established flows](https://docs.aws.amazon.com/global-accelerator/latest/dg/introduction-how-it-works.html#about-idle-timeout).
The existing new-connection sampler and deployed probe are unchanged.
The probe defaults to HTTP/1.0, which cannot supply a persistent-session
baseline. Its opt-in loopback HTTP/1.1 mode is described below. This local fixture makes no claim about
AWS behavior, live failover timing, or order continuity.

```sh
python3 -m unittest discover -s tests -p 'test_held_probe.py' -v
```

## Bounded held-session drill

For a controlled endpoint that supports persistent HTTP/1.1, use the
separate runner. It first establishes a source-Region session, then
alternates a fresh-connection request and a request on the same held
socket. It does not reconnect that socket implicitly. The default deployed probe uses HTTP/1.0; using it directly will not establish
the persistent baseline. This runner does not modify or provision AWS.

```sh
python3 -m infra.probe.held_drill "http://${PROBE_HOST}" \
  --source ap-northeast-1 --target ap-northeast-3 \
  --held-count 60 --retry-count 30 --interval 1 --timeout 2 \
  --recovery-window 30 --fault-marker /tmp/stratix-held-unique.marker > held.json
```

Use the same independent, same-host monotonic fault-marker procedure
described above. The marker is optional for observation-only runs.

The JSON separates three request sequences: `fresh_samples`,
`held_samples` and `reconnect_samples`. Each reconnect attempt creates
a new socket and includes connection establishment in the timing;
a failed connect or non-200 response stays in the evidence.
A fresh Osaka response while the held socket still returns Tokyo
is not recovery of that held session.

After the held session ends, new connections are attempted until the
first valid target response, the retry limit or the recovery window.
The deadline is measured from session-end **observation**. The deadline is checked before each retry, and a
response completing after it is retained but not counted as in-window
success. The socket timeout is per operation;
DNS, multiple operations and OS scheduling can make an in-flight
attempt outlast the window. This is not a hard wall-clock limit.

The report keeps the last old-socket success, end reason, observed TCP
EOF/reset, and first validated target response as distinct timestamps.
An unobserved event is null. HTTP close or timeout may end a usable
session without evidence of TCP EOF/reset. With a valid marker, the
post-fault fields are relative to the independently observed fault,
provided the source baseline preceded it and the session end was
observed at or after it. Exit status 0 means a target response was
observed after the held session ended within the configured window
(and relative to the marker when provided), not uninterrupted
connections, sustained target traffic, or transaction RTO/RPO.

Local-only verification, including failed reconnect before target,
deadline expiry, and no silent reconnect:

```sh
python3 -m unittest discover -s tests -p 'test_held_drill.py' -v
```

## Actual probe: local HTTP/1.1 baseline

The same handler used by the container has an opt-in loopback mode for
checking real response framing and client persistence without deploying
infrastructure. Run from the repository root:

```sh
STRATIX_REGION=ap-northeast-1 python3 -m infra.probe.server \
  --http11 --port 8081 --idle-timeout 5
```

In another terminal:

```sh
python3 -m infra.probe.held_drill http://127.0.0.1:8081 \
  --source ap-northeast-1 --target ap-northeast-3 \
  --held-count 3 --retry-count 2 --interval 0 --timeout 2
```

Expect three successful held Tokyo responses and two fresh Tokyo
responses, with `source_persistent_baseline_observed: true`,
`recovery_state: "old_session_end_not_observed"` and exit status 1.
There is no injected fault, so this is a successful baseline check,
**not** a recovery measurement. The socket inactivity timeout is five
seconds by default in this mode (configurable up to 60 seconds). It is
not an absolute connection lifetime or request deadline.

The tests cover response framing for /, /healthz, and 404 on the same
client socket, explicit close, idle EOF, and rejection of unsupported
request-body framing. The container entry point and Terraform defaults
remain HTTP/1.0, without any deployment changes.

```sh
python3 -m unittest discover -s tests -p 'test_persistent_regional_probe.py' -v
```

## Local bidirectional TCP cutover test

The two actual HTTP/1.1 probe handlers run on separate loopback ports.
A test-only TCP relay selects one backend per accepted socket and
forwards bytes unchanged. The test changes the relay's selection
after receiving the source baseline, then verifies in both directions
(Tokyo to Osaka and Osaka to Tokyo):

1. A fresh connection returns the target Region while the held
   connection still returns the source.
2. Explicit shutdown of the original relay socket produces an observed
   TCP EOF/reset, distinct from an HTTP close or timeout.
3. Only an explicit reconnect returning the target counts as recovery.

Negative cases cover disconnect without switching the backend, and
switching without disconnecting the held socket. Neither qualifies as
target recovery. The test uses completed requests as synchronization,
not sleeps to guess when a backend is ready. These are loopback results;
they do not measure Global Accelerator, AWS failover timing or order
continuity.

```sh
python3 -m unittest discover -s tests -p 'test_real_regional_cutover.py' -v
```

## Local write fencing across ingress cutover

The ingress can remain reachable even when no writer is authorized.
The local write-fencing integration test reuses the TCP relay above.
Its test-only HTTP/1.1 handlers serve the real probe's read endpoints
and send fixture commands through one shared in-process `FencingGate`
to a temporary `CommandJournal`. Each backend has a fixed leadership
token; the client cannot supply one.

In both directions, the source first appends sequence 1, then revokes
leadership. The held source connection and a new target connection
still receive HTTP 200 for reads and health checks, but HTTP 503 for a
write. The protected append callback is not invoked and the journal
bytes are unchanged. After installing the new epoch, the held source
connection continues to reject writes. A fresh target connection can
retry the identical sequence/payload without an append (HTTP 200),
reject a conflicting retry (409), and append sequence 2 (201).
Reopening the journal verifies exactly the two accepted commands.

```sh
python3 -m unittest discover -s tests -p 'test_regional_write_fencing.py' -v
```

The relay selects a reachable backend deliberately; it does not
implement AWS health checks or predict Global Accelerator/ALB
fail-open behavior. The fixture has neither a distributed epoch
authority nor a replicated journal. It checks local fencing and
sequence/payload retry behavior, not API request-ID idempotency,
distributed durability or production order continuity.
