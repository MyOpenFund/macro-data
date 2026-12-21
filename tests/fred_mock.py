"""Test helper: FRED's ``series/vintagedates`` answer for a mocked ``series/observations`` one."""

import json

import httpx


def is_vintagedates(req: httpx.Request) -> bool:
    return req.url.path.endswith("/series/vintagedates")


def vintagedates(observations: dict | bytes | str) -> httpx.Response:
    """The vintage dates of an observations document: its distinct ``realtime_start`` values."""
    doc = json.loads(observations) if isinstance(observations, (bytes, str)) else observations
    days = sorted({o["realtime_start"] for o in doc.get("observations", [])})
    return httpx.Response(200, json={"count": len(days), "vintage_dates": days})
