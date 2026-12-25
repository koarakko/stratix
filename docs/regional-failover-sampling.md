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
The current probe handler uses HTTP/1.0 and is not a persistent-session
measurement endpoint by itself. This local fixture makes no claim about
AWS behavior, live failover timing, or order continuity.

```sh
python3 -m unittest discover -s tests -p 'test_held_probe.py' -v
```
