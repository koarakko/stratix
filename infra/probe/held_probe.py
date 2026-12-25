"""Sample an explicitly connected client socket without transparent reconnects."""

from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPSConnection, RemoteDisconnected
import json
import math
import time

from infra.probe.failover_sample import MAX_BODY, REGIONS


@dataclass(frozen=True)
class HeldSample:
    started_ns: int
    finished_ns: int
    outcome: str
    region: str | None
    status: int | None
    end_reason: str | None


class HeldProbe:
    """One client-facing socket. Start a new instance for an explicit reconnect.

    HTTP success is independent of session continuity. A peer-declared close
    is not a measured TCP EOF. Timeouts are inconclusive; the session is
    discarded so a later request cannot be mistaken for the original session.
    """

    def __init__(self, origin, timeout):
        if (
            origin.scheme not in ("http", "https")
            or not origin.hostname
            or origin.username is not None
            or origin.path not in ("", "/")
            or origin.query or origin.fragment
        ):
            raise ValueError("origin must be a bare HTTP(S) origin")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        kind = HTTPSConnection if origin.scheme == "https" else HTTPConnection
        self._conn = kind(origin.hostname, origin.port, timeout=timeout)
        self._socket = None
        self._opened = False

    def __enter__(self):
        if self._opened:
            raise RuntimeError("a held probe cannot be reopened")
        self._opened = True
        try:
            self._conn.connect()
            self._socket = self._conn.sock
            self._conn.auto_open = 0
        except BaseException:
            self._conn.close()
            raise
        return self

    def close(self):
        self._conn.close()
        self._socket = None

    def __exit__(self, *_):
        self.close()

    @property
    def active(self):
        return self._socket is not None and self._conn.sock is self._socket

    def sample(self):
        if not self.active:
            raise RuntimeError("held socket ended; reconnect explicitly")
        started = time.monotonic_ns()
        status = region = reason = None
        outcome = "transport"
        try:
            self._conn.request("GET", "/", headers={"Connection": "keep-alive"})
            with self._conn.getresponse() as response:
                status = response.status
                if response.will_close:
                    reason = "peer_declared_close"
                # Read the entire framed response before reusing the socket.
                # Oversize or incomplete responses invalidate the session.
                body = response.read(MAX_BODY + 1)
                if len(body) > MAX_BODY or response.length not in (None, 0):
                    outcome, reason = "invalid_body", "response_not_drained"
                elif status != 200:
                    outcome = "http_error"
                else:
                    try:
                        payload = json.loads(body)
                    except (ValueError, RecursionError):
                        payload = None
                    name = payload.get("region") if isinstance(payload, dict) else None
                    if name in REGIONS:
                        outcome, region = "ok", name
                    else:
                        outcome = "invalid_body"
        except RemoteDisconnected:
            outcome, reason = "transport", "peer_eof"
        except ConnectionResetError:
            outcome, reason = "transport", "connection_reset"
        except BrokenPipeError:
            outcome, reason = "transport", "broken_pipe"
        except TimeoutError:
            outcome, reason = "timeout", "timeout_discarded"
        except (OSError, HTTPException):
            outcome, reason = "transport", "transport_discarded"
        if reason is None and not self.active:
            # A dropped socket is not evidence of a particular network failure.
            reason = "socket_no_longer_available"
        if reason is not None:
            self.close()
        return HeldSample(started, time.monotonic_ns(), outcome, region, status, reason)


def summarize_recovery(held_samples, reconnect_samples, target):
    """Summarize a trace of one held session and later explicit reconnects.

    Callers supply samples in observation order. A peer's declared HTTP
    close or a local discard is not an observed TCP disconnect. A fresh
    target response before the held session ended is not recovery.
    """
    if target not in REGIONS:
        raise ValueError("unknown target Region")
    held, reconnected = list(held_samples), list(reconnect_samples)
    ordered = held + reconnected
    if any(s.finished_ns < s.started_ns for s in ordered) or any(
        b.started_ns < a.finished_ns for a, b in zip(ordered, ordered[1:])
    ):
        raise ValueError("samples must be in nonoverlapping observation order")
    if any(s.end_reason is not None for s in held[:-1]):
        raise ValueError("held session cannot continue after it ends")
    end = held[-1] if held and held[-1].end_reason is not None else None
    last_success = next((s for s in reversed(held) if s.outcome == "ok"), None)
    recovery = next(
        (s for s in reconnected if s.outcome == "ok" and s.region == target), None
    ) if end is not None else None
    disconnected = (
        end if end is not None and end.end_reason in ("peer_eof", "connection_reset")
        else None
    )
    return {
        "last_old_socket_success_ns": last_success.finished_ns if last_success else None,
        "old_socket_end_observed_ns": end.finished_ns if end else None,
        "old_socket_end_reason": end.end_reason if end else None,
        "disconnect_detected_ns": disconnected.finished_ns if disconnected else None,
        "first_validated_target_response_ns": recovery.finished_ns if recovery else None,
    }
