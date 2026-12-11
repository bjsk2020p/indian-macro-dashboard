"""Deterministic snapshot fixtures for the page tests (dates around December 2026)."""
from __future__ import annotations

import copy
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import refresh_data as rd  # noqa: E402

NOW = "2026-12-11T09:00:00Z"


def iso(t: dt.datetime) -> str:
    return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def ago(minutes: float, now: str = NOW) -> str:
    return iso(dt.datetime.fromisoformat(now.replace("Z", "+00:00")) - dt.timedelta(minutes=minutes))


def entry(sid: str, obs: list[list], *, status: str = "ok", checked: str | None = None, error: str | None = None,
          new_obs_at: str | None = None) -> dict:
    """A snapshot entry shaped like refresh_data.refresh_source() output."""
    spec = rd.SOURCES[sid]
    checked = checked or ago(10)
    e = {k: spec[k] for k in rd.PUBLIC_KEYS}
    e.update({"id": sid, "status": status, "observations": copy.deepcopy(obs), "count": len(obs),
              "first_obs": obs[0][0] if obs else None, "last_obs": obs[-1][0] if obs else None,
              "last_attempt_at": checked, "last_success_at": checked if status == "ok" else ago(600),
              "retrieved_at": checked, "last_new_obs_at": new_obs_at or checked, "missing_skipped": 0,
              "last_error": {"kind": "http", "detail": error or "http: HTTP 503"} if status != "ok" else None,
              "last_change": {"new_obs": 0, "revised": 0, "at": checked}})
    return e


def snapshot(entries: list[dict], generated_at: str | None = None) -> dict:
    return {"schema_version": rd.SCHEMA_VERSION, "generated_at": generated_at or ago(5),
            "generator": "fixture", "sources": {e["id"]: e for e in entries}}


def months(start: str, n: int) -> list[str]:
    y, m = int(start[:4]), int(start[5:7])
    out = []
    for _ in range(n):
        out.append(f"{y}-{m:02d}-01")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


# India CPI base 2024: monthly YoY as published, Jan 2025 onwards.
def cpi2024_rows(last: str, overrides: dict | None = None) -> list[list]:
    rows = []
    for i, d in enumerate(months("2025-01-01", 30)):
        if d > last:
            break
        yoy = round(3.0 + (i % 6) * 0.25, 2)
        rows.append([d, (overrides or {}).get(d, yoy), round(100 + i * 0.4, 2)])
    return rows


# US CPI-U NSA index, Oct 2024 onwards (index rises 0.25 a month).
def cpiaucns_rows(last: str) -> list[list]:
    return [[d, round(320 + i * 0.25, 3)] for i, d in enumerate(months("2024-10-01", 30)) if d <= last]


def payems_rows(last: str) -> list[list]:
    return [[d, 159000.0 + i * 50] for i, d in enumerate(months("2026-02-01", 20)) if d <= last]


def pcepilfe_rows(last: str) -> list[list]:
    return [[d, round(125 + i * 0.25, 3)] for i, d in enumerate(months("2024-10-01", 30)) if d <= last]


def rbi_rows(readings: list[tuple[str, float]]) -> list[list]:
    return [[d, r, r - 0.25, r + 0.25, r + 0.25] for d, r in readings]
