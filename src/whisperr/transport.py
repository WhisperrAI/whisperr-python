from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List

from ._version import __version__

# Sent on every request. Cloudflare in front of api.whisperr.net refuses
# urllib's default "Python-urllib/3.x" with 403 (error 1010), which the SDK
# would report as a rejected API key.
USER_AGENT = f"whisperr-python/{__version__}"

# Delivery outcome of one request, mirroring the @whisperr/node SDK:
#   "ok"    — delivered
#   "retry" — transient (429, 5xx, network/timeout)
#   "auth"  — key rejected (401/403); stop and surface
#   "drop"  — other 4xx (malformed); discard to avoid an infinite retry loop
SendResult = str


class Transport:
    """HTTP transport for the Whisperr ingestion API (stdlib urllib, zero deps)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout: float,
        warn: Callable[[str], None],
    ) -> None:
        self._base = base_url.rstrip("/")
        self._key = api_key
        self._timeout = timeout
        self._warn = warn

    def send_batch(self, events: List[Dict[str, Any]]) -> SendResult:
        payload = {
            "events": [
                {
                    "external_user_id": e["external_user_id"],
                    "event_type": e["event_type"],
                    "occurred_at": e["occurred_at"],
                    "properties": e.get("properties") or {},
                    # $message_id is an idempotency key for backend dedup, nested
                    # in the free-form context so the strict ingestion accepts it.
                    "context": {**(e.get("context") or {}), "$message_id": e["message_id"]},
                }
                for e in events
            ]
        }
        if not payload["events"]:
            return "ok"
        return self._post("/v1/events/batch", payload)

    def send_identify(self, op: Dict[str, Any]) -> SendResult:
        body: Dict[str, Any] = {"external_user_id": op["external_user_id"]}
        if op.get("traits"):
            body["traits"] = op["traits"]
        if op.get("preferred_channel"):
            body["preferred_channel"] = op["preferred_channel"]
        channels = op.get("channels")
        if channels:
            body["channels"] = [_wire_channel(c) for c in channels]
        return self._post("/v1/identify", body)

    def _post(self, path: str, body: Any) -> SendResult:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            self._base + path,
            data=data,
            method="POST",
            headers={"Content-Type": "application/json", "X-API-Key": self._key, "User-Agent": USER_AGENT},
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout):
                return "ok"  # urlopen raises on >= 400, so reaching here is 2xx/3xx
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                self._warn(f"auth rejected ({e.code}) — check your Whisperr API key")
                return "auth"
            if e.code == 429 or e.code >= 500:
                return "retry"
            self._warn(f"request to {path} dropped ({e.code})")
            return "drop"
        except Exception:
            # Network error / timeout — retry later.
            return "retry"


def _wire_channel(c: Dict[str, Any]) -> Dict[str, Any]:
    channel = c.get("type") or c["channel"]
    wire = {"channel": channel, "address": c["address"]}
    # SMS consent must be explicit. When opted_in is omitted, the server keeps a
    # new number pending and keeps the stored consent of a known number.
    # The server ignores case and spaces in channel names, so match that here.
    if channel.strip().lower() != "sms":
        wire["opted_in"] = c.get("opted_in", True)
    elif c.get("opted_in") is not None:
        wire["opted_in"] = c["opted_in"]
    if "verified" in c:
        wire["verified"] = c["verified"]
    return wire
