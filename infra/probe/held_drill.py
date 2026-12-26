"""Observe one held HTTP session, separate fresh-flow evidence and explicit recovery.

Requests are sequential, not concurrent; use only a controlled Stratix probe.
This is not a failover actuator, a hard end-to-end deadline or an order test.
"""

import argparse
from dataclasses import asdict, replace
from http.client import HTTPException
import json
import math
from pathlib import Path
from time import monotonic_ns, sleep
from urllib.parse import urlsplit

from infra.probe.failover_sample import REGIONS, read_probe
from infra.probe.held_probe import HeldProbe, HeldSample, summarize_recovery


def _connect_error(started, error):
    outcome = "timeout" if isinstance(error, TimeoutError) else "transport"
    reason = "connect_timeout" if outcome == "timeout" else "connect_failed"
    return HeldSample(started, monotonic_ns(), outcome, None, None, reason)


def _attempt(origin, timeout):
    """One explicit new socket, including failed connection establishment."""
    started = monotonic_ns()
    try:
        with HeldProbe(origin, timeout) as new:
            return replace(new.sample(), started_ns=started)
    except (OSError, HTTPException) as error:
        return _connect_error(started, error)


def _collect_reconnects(origin, target, deadline_ns, attempts, timeout, interval):
    samples = []
    for index in range(attempts):
        remaining = (deadline_ns - monotonic_ns()) / 1e9
        if remaining <= 0:
            break
        if index and interval:
            sleep(min(interval, remaining))
            remaining = (deadline_ns - monotonic_ns()) / 1e9
            if remaining <= 0:
                break
        sample = _attempt(origin, min(timeout, remaining))
        samples.append(sample)
        if sample.finished_ns > deadline_ns:
            break
        if sample.outcome == "ok" and sample.region == target:
            break
    return samples


def _validate(origin, source, target, held_count, retry_count, interval, timeout, recovery_window):
    origin.port
    if (
        origin.scheme not in ("http", "https")
        or not origin.hostname
        or origin.username is not None
        or origin.path not in ("", "/")
        or origin.query or origin.fragment
    ):
        raise ValueError("origin must be a bare HTTP(S) origin")
    if source not in REGIONS or target not in REGIONS or source == target:
        raise ValueError("require distinct known Regions")
    if type(held_count) is not int or not 2 <= held_count <= 100000:
        raise ValueError("held count must be between 2 and 100000")
    if type(retry_count) is not int or not 1 <= retry_count <= 100000:
        raise ValueError("retry count must be between 1 and 100000")
    if not math.isfinite(interval) or not 0 <= interval <= 86400:
        raise ValueError("interval must be finite and between 0 and 86400")
    if not math.isfinite(timeout) or not 0 < timeout <= 86400:
        raise ValueError("timeout must be finite and between 0 (exclusive) and 86400")
    if not math.isfinite(recovery_window) or not 1e-9 <= recovery_window <= 86400:
        raise ValueError("recovery window must be finite and between 1 ns and 86400 seconds")


def run(origin, source, target, *, held_count=60, retry_count=30,
        interval=1, timeout=2, recovery_window=30):
    _validate(origin, source, target, held_count, retry_count, interval, timeout, recovery_window)
    started = monotonic_ns()
    fresh_samples, held_samples, reconnect_samples = [], [], []
    baseline = False
    try:
        with HeldProbe(origin, timeout) as held:
            initial = replace(held.sample(), started_ns=started)
            held_samples.append(initial)
            baseline = initial.outcome == "ok" and initial.region == source and held.active
            if baseline:
                for _ in range(held_count - 1):
                    if interval:
                        sleep(interval)
                    # This is a different connection and can never be attributed
                    # to the held session or to explicit post-end recovery.
                    fresh_samples.append(read_probe(origin, timeout))
                    sample = held.sample()
                    held_samples.append(sample)
                    if not held.active:
                        break
    except (OSError, HTTPException) as error:
        # HeldProbe.sample handles network errors itself; an initial connect
        # failure has no established held session.
        if held_samples:
            raise
        held_samples.append(_connect_error(started, error))

    end = held_samples[-1] if baseline and held_samples[-1].end_reason is not None else None
    deadline = None
    if end is not None:
        deadline = end.finished_ns + int(recovery_window * 1e9)
        reconnect_samples = _collect_reconnects(
            origin, target, deadline, retry_count, timeout, interval,
        )
    # Preserve late attempts in the evidence, but do not count a response
    # finishing after the allowed window as an in-window recovery.
    in_window = [s for s in reconnect_samples if s.finished_ns <= deadline] if deadline is not None else []
    observation = summarize_recovery(held_samples if baseline else [], in_window, target)
    recovery_ns = observation["first_validated_target_response_ns"]
    if not baseline:
        state = "source_persistent_baseline_not_observed"
    elif end is None:
        state = "old_session_end_not_observed"
    elif recovery_ns is None:
        state = "target_not_observed_in_window"
    elif observation["disconnect_detected_ns"] is not None:
        state = "target_after_observed_disconnect"
    else:
        state = "target_after_session_end_without_observed_disconnect"
    report = {
        "started_ns": started,
        "finished_ns": monotonic_ns(),
        "source_region": source,
        "target_region": target,
        "source_persistent_baseline_observed": baseline,
        "recovery_state": state,
        "recovery_deadline_ns": deadline,
        "held_count_limit": held_count,
        "reconnect_attempt_limit": retry_count,
        "first_fresh_target_response_ns": next(
            (s.finished_ns for s in fresh_samples if s.outcome == "ok" and s.region == target), None
        ),
        "fresh_samples": [asdict(s) for s in fresh_samples],
        "held_samples": [asdict(s) for s in held_samples],
        "reconnect_samples": [asdict(s) for s in reconnect_samples],
        **observation,
    }
    return report


def add_fault_observation(report, marker):
    """Optional independent same-host fault observation, never inferred from HTTP."""
    fault = None
    error = None
    if marker is not None:
        try:
            fault = int(marker.read_text(encoding="ascii"))
            if not report["started_ns"] <= fault <= report["finished_ns"]:
                raise ValueError("fault observation is outside this run")
        except (OSError, ValueError) as exc:
            error, fault = str(exc), None
    before_fault = (
        fault is not None
        and report["source_persistent_baseline_observed"]
        and report["held_samples"][0]["finished_ns"] < fault
    )
    report.update(fault_ns=fault, fault_marker_error=error,
                  source_persistent_baseline_before_fault=before_fault)
    # Do not label a connection ending before the external marker as a
    # post-fault recovery simply because a later request succeeds.
    end = report["old_socket_end_observed_ns"]
    post_fault_end = before_fault and end is not None and end >= fault
    for key in ("old_socket_end_observed_ns", "disconnect_detected_ns",
                "first_validated_target_response_ns"):
        when = report[key]
        report[key.removesuffix("_ns") + "_seconds_from_fault"] = (
            (when - fault) / 1e9 if post_fault_end and when is not None and when >= fault else None
        )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin")
    parser.add_argument("--source", choices=REGIONS, required=True)
    parser.add_argument("--target", choices=REGIONS, required=True)
    parser.add_argument("--held-count", type=int, default=60)
    parser.add_argument("--retry-count", type=int, default=30)
    parser.add_argument("--interval", type=float, default=1)
    parser.add_argument("--timeout", type=float, default=2, help="per-socket operation timeout")
    parser.add_argument("--recovery-window", type=float, default=30, help="seconds from observed session end")
    parser.add_argument("--fault-marker", type=Path)
    args = parser.parse_args(argv)
    try:
        report = run(
            urlsplit(args.origin), args.source, args.target, held_count=args.held_count,
            retry_count=args.retry_count, interval=args.interval, timeout=args.timeout,
            recovery_window=args.recovery_window,
        )
    except ValueError as error:
        parser.error(str(error))
    add_fault_observation(report, args.fault_marker)
    print(json.dumps(report, indent=2, allow_nan=False))
    observed = report["first_validated_target_response_ns"] is not None
    if args.fault_marker:
        observed = observed and report["first_validated_target_response_seconds_from_fault"] is not None
    return 0 if observed else 1


if __name__ == "__main__":
    raise SystemExit(main())
