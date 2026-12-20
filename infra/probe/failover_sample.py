"""Measure where new probe connections are served during a controlled drill."""

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import math
from pathlib import Path
import time
from urllib.parse import urlsplit

REGIONS = ("ap-northeast-1", "ap-northeast-3")
MAX_BODY = 4096


@dataclass(frozen=True)
class Sample:
    started_ns: int
    finished_ns: int
    outcome: str
    region: str | None = None
    status: int | None = None


def read_probe(origin, timeout):
    kind = HTTPSConnection if origin.scheme == "https" else HTTPConnection
    started = time.monotonic_ns()
    status = None
    region = None
    outcome = "transport"
    with_connection = kind(origin.hostname, origin.port, timeout=timeout)
    try:
        with_connection.request("GET", "/", headers={"Connection": "close"})
        response = with_connection.getresponse()
        status = response.status
        if status != 200:
            outcome = "http_error"
        else:
            try:
                body = response.read(MAX_BODY + 1)
                payload = (
                    json.loads(body)
                    if len(body) <= MAX_BODY and response.length in (None, 0)
                    else None
                )
            except (ValueError, RecursionError):
                payload = None
            name = payload.get("region") if isinstance(payload, dict) else None
            if name in REGIONS:
                outcome, region = "ok", name
            else:
                outcome = "invalid_body"
    except TimeoutError:
        outcome = "timeout"
    except (OSError, HTTPException):
        outcome = "transport"
    finally:
        with_connection.close()
    return Sample(started, time.monotonic_ns(), outcome, region, status)


def counts(samples):
    failures = sum(s.outcome != "ok" for s in samples)
    return {
        "requests": len(samples),
        "errors": failures,
        "error_fraction": failures / len(samples) if samples else None,
        "outcomes": dict(Counter(s.outcome for s in samples)),
        "regions": dict(Counter(s.region for s in samples if s.outcome == "ok")),
    }


def summarize(samples, source, target, fault_ns, required):
    post = [s for s in samples if fault_ns is not None and s.started_ns >= fault_ns]
    baseline = fault_ns is not None and any(
        s.finished_ns < fault_ns and s.outcome == "ok" and s.region == source
        for s in samples
    )
    first = confirmed = None
    streak = regressions = 0
    streak_first_ns = None
    if baseline:
        for sample in post:
            if sample.outcome == "ok" and sample.region == target:
                if streak == 0:
                    streak_first_ns = sample.finished_ns
                streak += 1
                if confirmed is None and streak == required:
                    first = (streak_first_ns - fault_ns) / 1e9
                    confirmed = (sample.finished_ns - fault_ns) / 1e9
            else:
                if confirmed is not None:
                    regressions += 1
                streak = 0
    return {
        "source_region": source,
        "target_region": target,
        "fault_ns": fault_ns,
        "required_target_streak": required,
        "source_baseline_observed": baseline,
        "overall": counts(samples),
        "post_fault": counts(post) if fault_ns is not None else None,
        "max_start_gap_seconds": max(
            ((b.started_ns - a.started_ns) / 1e9 for a, b in zip(samples, samples[1:])),
            default=None,
        ),
        "target_streak_first_response_seconds": first,
        "target_streak_confirmed_seconds": confirmed,
        "target_final_streak": streak,
        "post_confirmation_non_target_samples": regressions,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="http(s) origin, without a path or credentials")
    parser.add_argument("--source", choices=REGIONS, required=True)
    parser.add_argument("--target", choices=REGIONS, required=True)
    parser.add_argument("--count", type=int, default=60)
    parser.add_argument("--interval", type=float, default=1, help="minimum seconds between starts")
    parser.add_argument("--timeout", type=float, default=2, help="socket timeout in seconds")
    parser.add_argument("--streak", type=int, default=3)
    parser.add_argument("--fault-marker", type=Path, help="file containing a same-host monotonic_ns observation")
    args = parser.parse_args(argv)
    try:
        origin = urlsplit(args.origin)
        origin.port
        if (
            origin.scheme not in ("http", "https")
            or not origin.hostname
            or origin.username is not None
            or origin.path not in ("", "/")
            or origin.query or origin.fragment
        ):
            raise ValueError("origin must be a bare HTTP(S) origin")
        if args.source == args.target or args.count < 1 or args.streak < 1:
            raise ValueError("require distinct Regions and positive count/streak")
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        if not math.isfinite(args.interval) or args.interval < 0:
            raise ValueError("interval must be finite and nonnegative")
    except ValueError as error:
        parser.error(str(error))

    started = time.monotonic_ns()
    samples = []
    for i in range(args.count):
        sample = read_probe(origin, args.timeout)
        samples.append(sample)
        if i < args.count - 1:
            delay = args.interval - (time.monotonic_ns() - sample.started_ns) / 1e9
            if delay > 0:
                time.sleep(delay)
    finished = time.monotonic_ns()
    fault = None
    marker_error = None
    if args.fault_marker:
        try:
            fault = int(args.fault_marker.read_text(encoding="ascii"))
            if not started <= fault <= finished:
                raise ValueError("fault observation is outside this run")
        except (OSError, ValueError) as error:
            marker_error = str(error)
            fault = None
    report = summarize(samples, args.source, args.target, fault, args.streak)
    report.update(
        started_ns=started,
        finished_ns=finished,
        fault_marker_error=marker_error,
        samples=[asdict(sample) for sample in samples],
    )
    print(json.dumps(report, indent=2, allow_nan=False))
    if args.fault_marker and (
        report["target_streak_confirmed_seconds"] is None
        or report["post_confirmation_non_target_samples"] > 0
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
