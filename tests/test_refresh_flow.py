"""The Refresh flow, end to end in a real (headless) browser, on deterministic fixtures.

Each test opens the shipped page, lets it paint its saved snapshot, then answers the page's own
refresh requests (local /api/refresh, or the hosted re-read of data/macro_snapshot.js) with a
newer fixture and checks what is on screen afterwards: card text, quarterly-table cells, the data
and labels handed to Chart.js (recorded by a stub), the US timeline, and the status rows.
No network: every request is answered by the test (tests/browser_harness.py).

Skipped when no Chromium-based browser (Edge or Chrome) is installed.
"""
import datetime as dt
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import browser_harness as bh  # noqa: E402
import page_fixtures as pf  # noqa: E402

BROWSER = bh.find_browser()
LOCAL = "http://127.0.0.1:18999"
HOSTED = "https://dashboard.example.test"
PAGE = "/india_macro_dashboard_v5.html"
OCT_CLOCK = "2026-10-14T09:00:00Z"      # the Sep 2026 India CPI print is out by then

READ = r"""(() => {
  const $ = id => { const el = document.getElementById(id); return el ? el.textContent.replace(/\s+/g, ' ').trim() : null; };
  const ch = window.__charts && window.__charts.macroChart;
  const status = {};
  for (const r of document.querySelectorAll('#statusTable tbody tr')) {
    const a = r.cells[0].querySelector('a');
    status[(a ? a.textContent : r.cells[0].firstChild.textContent).trim()] = [...r.cells[3].childNodes].map(n => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
  }
  return {
    labels: ch ? ch.data.labels : null,
    ds: ch ? { repo: ch.data.datasets[0].data, cpi: ch.data.datasets[1].data, gdp: ch.data.datasets[2].data } : null,
    rows: [...document.querySelectorAll('#quarterRows tr')].map(r => [...r.children].map(c => c.textContent.trim())),
    repoTitles: [...document.querySelectorAll('#quarterRows tr')].map(r => r.children[1].title),
    timeline: [...document.querySelectorAll('#usTimelineBody tr')].map(r => r.textContent.replace(/\s+/g, ' ').trim()),
    repo: $('repoLatest'), repoSub: $('repoSub'), repoChange: $('repoChange'), repoDot: $('repoDot'),
    cpi: $('cpiLatest'), cpiSub: $('cpiSub'), cpiDot: $('cpiDot'),
    usCpi: $('usCpiVal'), usCpiUpd: $('usCpiUpd'), usNfp: $('usNfpVal'), usNfpPrev: $('usNfpPrev'),
    chips: [...document.querySelectorAll('#usScoreGold .us-comp-chip')].map(c => c.textContent),
    surpriseNote: $('usSurpriseNote'), impactNote: $('usImpactNote'),
    summary: document.getElementById('refreshSummary').hidden ? null : $('refreshSummary'),
    notice: document.getElementById('modeNotice').hidden ? null : $('modeNotice'),
    status, gen: window.MACRO_SNAPSHOT && window.MACRO_SNAPSHOT.generated_at,
    chartNotice: !!document.querySelector('#macroChart').parentElement.querySelector('.chart-unavailable'),
  };
})()"""


def results(snap, action="checked", **over):
    out = []
    for sid, e in snap["sources"].items():
        r = {"id": sid, "action": action, "new_obs": 0, "revised": 0, "last_obs": e["last_obs"], "reason": "fixture"}
        r.update(over.get(sid, {}))
        out.append(r)
    return out


def run_response(snap, res=None):
    return bh.Response(json.dumps({"snapshot": snap, "run": {"at": snap["generated_at"], "forced": True, "duration_ms": 7,
                                                             "results": res if res is not None else results(snap),
                                                             "problems": []}}), ctype="application/json")


class Site:
    """The fixture web server: page + snapshot (+ /api for local origins); CDN = Chart.js stub."""

    def __init__(self, origin, snap, chart=True):
        self.origin, self.snap, self.chart = origin, snap, chart

    def __call__(self, req):
        u = req["url"]
        if u.startswith(self.origin):
            path = urllib.parse.urlparse(u).path
            if path == PAGE:
                return bh.Response(bh.page_bytes(), ctype="text/html; charset=utf-8")
            if path == "/data/macro_snapshot.js":
                return bh.Response(bh.snapshot_js(self.snap), ctype="text/javascript")
            if self.origin == LOCAL and path == "/api/health":
                return bh.Response(json.dumps({"app": "indian-macro-dashboard"}), ctype="application/json")
            if self.origin == LOCAL and path == "/api/refresh":
                return bh.HOLD
            return None
        if "cdn.jsdelivr.net" in u and self.chart:
            return bh.Response(bh.CHART_STUB if "chart.js@" in u else b"", ctype="text/javascript")
        return None                                   # fonts, Frankfurter, anything else: refused


@unittest.skipUnless(BROWSER, "no Chromium-based browser (Edge or Chrome) installed")
class FlowBase(unittest.TestCase):
    def open(self, site, now=pf.NOW, path=PAGE):
        self.site = site
        self.b = bh.Browser(site, now)
        self.addCleanup(self.b.close)
        self.b.goto(site.origin + path)

    def answer(self, snap, res=None):
        self.b.wait_held("POST /api/refresh")
        self.b.release("POST /api/refresh", run_response(snap, res))
        self.idle()

    def idle(self):
        self.b.wait_for("!document.getElementById('refreshBtn').disabled", what="refresh to finish")

    def click_refresh(self):
        self.b.evaluate("document.getElementById('refreshBtn').click()")

    def read(self):
        return self.b.evaluate(READ)

    def month(self, iso):
        """The page's own month label (en-IN: 'Sept 2026')."""
        return self.b.evaluate(f"fmtMonth('{iso}')")

    def no_page_errors(self):
        errors = [c for c in self.b.console if c.startswith("EXCEPTION") or "render step failed" in c]
        self.assertEqual(errors, [])


def cpi_snapshot(last, step, clock=OCT_CLOCK, overrides=None, extra=()):
    """India CPI through `last`; `step` orders the checks (a later step = a later check)."""
    checked = pf.ago(120 - step, clock)
    return pf.snapshot([pf.entry("MOSPI:CPI_2024", pf.cpi2024_rows(last, overrides), checked=checked), *extra],
                       generated_at=checked)


def yoy(month, overrides=None):
    return dict((r[0], r[1]) for r in pf.cpi2024_rows("2027-12-01", overrides))[month]


class IndiaCpiFlowTests(FlowBase):
    def test_new_monthly_prints_update_the_card_and_the_quarter_only_on_its_third_month(self):
        self.open(Site(LOCAL, cpi_snapshot("2026-06-01", 0)), now=OCT_CLOCK)
        self.answer(self.site.snap, results(self.site.snap, "reused"))
        # put the page in a non-default state that a refresh must keep
        self.b.evaluate("""(() => {
          document.querySelector('details.quarter-values').open = true;
          document.querySelectorAll('#macroGuide [role="tab"]')[2].click();
          usSetWindow(30);
        })()""")
        before = self.read()
        self.assertEqual(before["labels"][-1], "Q2 2026")
        self.assertEqual(before["rows"][0][0], "Q2 2026")

        sep = self.month("2026-09-01")
        for step, month in ((1, "2026-07-01"), (2, "2026-08-01")):
            label = self.month(month)
            self.click_refresh()
            self.answer(cpi_snapshot(month, step))
            v = self.read()
            self.assertEqual(v["cpi"], f"{yoy(month):.2f}%", label)
            self.assertIn(label, v["cpiSub"])
            self.assertIn(f"chart and quarterly table cover through Q2 2026; Q3 2026 appears with the {sep} print", v["cpiSub"])
            self.assertEqual(v["labels"], before["labels"], "quarterly axis must not move before the quarter is complete")
            self.assertEqual(v["ds"]["cpi"], before["ds"]["cpi"])
            self.assertEqual(v["rows"], before["rows"])
            self.assertIn(f"India CPI → {label}", v["summary"])
            self.assertTrue(v["status"]["MOSPI:CPI_2024"].startswith("new period added"), v["status"]["MOSPI:CPI_2024"])

        self.click_refresh()
        self.answer(cpi_snapshot("2026-09-01", 3))
        v = self.read()
        q3 = (yoy("2026-07-01") + yoy("2026-08-01") + yoy("2026-09-01")) / 3
        self.assertEqual(v["labels"][-1], "Q3 2026")
        self.assertEqual(len(v["labels"]), len(before["labels"]) + 1)
        self.assertAlmostEqual(v["ds"]["cpi"][-1], q3, places=9)
        self.assertEqual(v["rows"][0][0], "Q3 2026")
        self.assertEqual(v["rows"][0][2], f"{q3:.2f}")
        self.assertEqual(v["cpi"], f"{yoy('2026-09-01'):.2f}%")
        self.assertNotIn("appears with", v["cpiSub"])
        # the refresh kept the open table, the selected guide tab and the 30-day window
        state = self.b.evaluate("""[document.querySelector('details.quarter-values').open,
          document.querySelectorAll('#macroGuide [role="tab"]')[2].getAttribute('aria-selected'),
          document.getElementById('usTab30').classList.contains('active'), usState.windowDays]""")
        self.assertEqual(state, [True, "true", True, 30])
        self.no_page_errors()

    def test_a_revision_changes_the_point_and_cell_without_adding_a_period(self):
        self.open(Site(LOCAL, cpi_snapshot("2026-09-01", 0)), now=OCT_CLOCK)
        self.answer(self.site.snap, results(self.site.snap, "reused"))
        before = self.read()
        revised = {"2026-08-01": round(yoy("2026-08-01") + 0.3, 2)}
        self.click_refresh()
        self.answer(cpi_snapshot("2026-09-01", 1, overrides=revised),
                    results(cpi_snapshot("2026-09-01", 1), **{"MOSPI:CPI_2024": {"revised": 1}}))
        v = self.read()
        q3 = (yoy("2026-07-01") + revised["2026-08-01"] + yoy("2026-09-01")) / 3
        self.assertEqual(v["labels"], before["labels"])                       # no new period
        self.assertEqual(len(v["rows"]), len(before["rows"]))
        self.assertAlmostEqual(v["ds"]["cpi"][-1], q3, places=9)              # the point moved
        self.assertNotAlmostEqual(before["ds"]["cpi"][-1], q3, places=3)
        self.assertEqual(v["rows"][0][:3:2], ["Q3 2026", f"{q3:.2f}"])        # and its table cell
        self.assertEqual(v["ds"]["cpi"][:-1], before["ds"]["cpi"][:-1])
        self.assertEqual(v["cpi"], before["cpi"])                             # Sep print unchanged
        self.assertIn("Revised India CPI (1 point)", v["summary"])
        st = v["status"]["MOSPI:CPI_2024"]
        self.assertTrue(st.startswith("prior value revised"), st)
        self.assertIn(self.month("2026-08-01"), st)
        self.assertIn(f"newest still {self.month('2026-09-01')}", st)
        self.no_page_errors()

    def test_tables_and_cards_still_update_without_chart_js(self):
        self.open(Site(LOCAL, cpi_snapshot("2026-06-01", 0), chart=False), now=OCT_CLOCK)
        self.answer(self.site.snap, results(self.site.snap, "reused"))
        self.click_refresh()
        self.answer(cpi_snapshot("2026-09-01", 1))
        v = self.read()
        self.assertIsNone(v["labels"])
        self.assertTrue(v["chartNotice"])
        self.assertEqual(v["rows"][0][0], "Q3 2026")
        self.assertEqual(v["cpi"], f"{yoy('2026-09-01'):.2f}%")
        self.assertNotEqual(v["impactNote"], "–")                            # surprise/impact text renders too
        self.assertIn(f"India CPI → {self.month('2026-09-01')}", v["summary"])


# ─── US: a newly published release, revision of the trend, missing consensus ──
def us_snapshot(after: bool, step: int):
    checked = pf.ago(60 - step)
    payems = pf.payems_rows("2026-11-01" if after else "2026-10-01")
    if after:                                  # Oct revised up by 30K; Nov = +20K on the revised level
        payems = [r if r[0] < "2026-10-01" else [r[0], r[1] + 30] for r in payems]
        payems[-1][1] = payems[-2][1] + 20
    cpi = pf.cpiaucns_rows("2026-11-01" if after else "2026-10-01")
    nov_yoy = round((cpi[-1][1] / [r for r in cpi if r[0] == "2025-11-01"][0][1] - 1) * 100, 1) if after else None
    bea = [["2026-06-25", 202605, 1, None], ["2026-11-25", 202610, 1, 3.0], ["2026-12-23", 202611, 0, None]]
    empsit = [["2026-11-06", 202610, 50.0]] + ([["2026-12-04", 202611, 20.0]] if after else [])
    entries = [pf.entry("FRED:CPIAUCNS", cpi, checked=checked), pf.entry("FRED:PAYEMS", payems, checked=checked),
               pf.entry("FRED:PCEPILFE", pf.pcepilfe_rows("2026-10-01"), checked=checked),
               pf.entry("BEA:PCE_RELEASES", bea, checked=checked), pf.entry("DOL:EMPSIT_RELEASE", empsit, checked=checked)]
    if after:
        entries.append(pf.entry("DOL:CPI_RELEASE", [["2026-12-10", 202611, nov_yoy]], checked=checked))
    return pf.snapshot(entries, generated_at=checked), nov_yoy


class UsReleaseFlowTests(FlowBase):
    def test_new_release_appears_once_with_actual_and_no_consensus(self):
        snap0, _ = us_snapshot(False, 0)
        self.open(Site(LOCAL, snap0))
        self.answer(snap0, results(snap0, "reused"))
        self.b.evaluate("usSetWindow(30)")
        v0 = self.read()
        self.assertFalse(any("CPI YoY · Nov" in r for r in v0["timeline"]))

        snap1, nov = us_snapshot(True, 1)
        self.click_refresh()
        self.answer(snap1)
        v = self.read()
        rows = [r for r in v["timeline"] if "CPI YoY · Nov" in r]
        self.assertEqual(len(rows), 1, v["timeline"])
        self.assertIn(f"Act {nov:.1f}%", rows[0])
        self.assertIn("Consensus unavailable", rows[0])
        self.assertIn("Surprise unavailable", rows[0])
        self.assertIn("BLS release (dol.gov copy)", rows[0])
        self.assertTrue(v["usCpiUpd"].startswith("⟳ FRED:CPIAUCNS · obs Nov 2026"), v["usCpiUpd"])
        self.assertIn("released 10 Dec 2026", v["usCpiUpd"])
        # the surprise stays out of the scores, with the reason
        cpi_chip = [c for c in v["chips"] if c.startswith("CPI surprise")][0]
        self.assertIn("consensus unavailable", cpi_chip)
        # a revision moves the trend (Oct payrolls now +80K) but not the Oct release's as-released +50K
        self.assertEqual(v["usNfp"], "+20K")
        self.assertTrue(v["usNfpPrev"].startswith("+80K · Oct 2026"), v["usNfpPrev"])
        recorded = self.b.evaluate("""(() => { const e = usAllReleases().released.find(r => r.ind === 'NFP · Oct');
          const bar = window.__charts.usSurpriseNfp.data.datasets[0].data.find(p => String(p.x).startsWith('2026-11-06'));
          return [e.actual, e.actualBasis, bar && bar.y]; })()""")
        self.assertEqual(recorded, [50, "as released", 50])
        nfp_row = [r for r in v["timeline"] if "NFP · Nov" in r][0]
        self.assertIn("Act +20K", nfp_row)
        self.assertIn("Prev +80K", nfp_row)
        # merged with the schedule: the released May PCE replaces its manual upcoming row,
        # the Nov PCE date is listed as scheduled without consensus
        self.assertIn("scheduled, consensus unavailable: Core PCE YoY · Nov on 23 Dec 2026", v["surpriseNote"])
        self.assertIn("2 past forecasts hidden", v["surpriseNote"])
        self.assertTrue(v["status"]["DOL:CPI_RELEASE"].startswith("new period added Nov 2026 data, released 10 Dec 2026"),
                        v["status"]["DOL:CPI_RELEASE"])
        self.assertIn("US CPI release → Nov 2026 data, released 10 Dec 2026", v["summary"])

        # the same data again: still one row, and the status says nothing changed
        snap2, _ = us_snapshot(True, 2)
        self.click_refresh()
        self.answer(snap2)
        v2 = self.read()
        self.assertEqual(len([r for r in v2["timeline"] if "CPI YoY · Nov" in r]), 1)
        self.assertTrue(v2["status"]["DOL:CPI_RELEASE"].startswith("checked, no change"), v2["status"]["DOL:CPI_RELEASE"])
        self.assertIn("Checked, no change", v2["summary"])
        self.no_page_errors()


# ─── failures, slow sources, out-of-order responses ───────────────────────────
def mixed_snapshot(step, cpi_us="2026-10-01", cpi_in="2026-09-01", rbi_failed=False, rbi=(("2026-11-15", 5.5), ("2026-11-20", 5.5))):
    checked = pf.ago(600 - step)
    rbi_e = pf.entry("RBI:POLICY_RATES", pf.rbi_rows(list(rbi)), checked=checked,
                     status="failed_kept_previous" if rbi_failed else "ok", error="http: HTTP 503")
    return pf.snapshot([rbi_e, pf.entry("FRED:CPIAUCNS", pf.cpiaucns_rows(cpi_us), checked=checked),
                        pf.entry("MOSPI:CPI_2024", pf.cpi2024_rows(cpi_in), checked=checked)], generated_at=checked)


class FailureAndOrderTests(FlowBase):
    def test_failed_and_slow_sources_keep_data_while_others_update_and_nothing_rolls_back(self):
        s0 = mixed_snapshot(0)
        self.open(Site(LOCAL, s0))
        self.answer(s0, results(s0, "reused"))
        self.assertEqual(self.read()["repo"], "5.50%")

        # RBI fails (saved data kept), India CPI is slow, US CPI has a new month
        s1 = mixed_snapshot(1, cpi_us="2026-11-01", rbi_failed=True)
        s1["sources"]["MOSPI:CPI_2024"] = s0["sources"]["MOSPI:CPI_2024"]
        self.click_refresh()
        self.answer(s1, results(s1, **{"RBI:POLICY_RATES": {"action": "failed", "kept_previous": True,
                                                            "error": {"kind": "http", "detail": "http: HTTP 503"}},
                                       "MOSPI:CPI_2024": {"action": "pending"}}))
        v = self.read()
        self.assertEqual(v["repo"], "5.50%")
        self.assertEqual(v["repoDot"], "CACHED")
        self.assertTrue(v["status"]["RBI:POLICY_RATES"].startswith("refresh failed, showing saved data"))
        self.assertTrue(v["status"]["MOSPI:CPI_2024"].startswith("still checking, showing saved data"))
        self.assertIn("obs Nov 2026", v["usCpiUpd"])                                  # other panel updated
        self.assertIn("Failed, saved data shown RBI current rates", v["summary"])
        self.assertIn("Still checking India CPI", v["summary"])
        self.assertEqual(v["cpi"], f"{yoy('2026-09-01'):.2f}%")

        # the slow source lands: the page's own poll picks it up without a reload
        s2 = mixed_snapshot(2, cpi_us="2026-11-01", cpi_in="2026-10-01", rbi_failed=True)
        s2["sources"]["RBI:POLICY_RATES"] = s1["sources"]["RBI:POLICY_RATES"]
        self.b.wait_held("POST /api/refresh", timeout=15)
        self.b.release("POST /api/refresh", run_response(s2, results(s2, "reused")))
        self.b.wait_for(f"document.getElementById('cpiLatest').textContent === '{yoy('2026-10-01'):.2f}%'", what="poll result")
        self.assertIn("India CPI → Oct 2026", self.read()["summary"])

        # out of order: a poll still in flight when the user refreshes again answers last, with old data
        s3 = mixed_snapshot(3, cpi_us="2026-11-01", cpi_in="2026-10-01")
        self.click_refresh()
        self.answer(s3, results(s3, **{"MOSPI:CPI_2024": {"action": "pending"}}))
        self.b.wait_held("POST /api/refresh", timeout=15)                              # that load's poll, held
        self.click_refresh()
        self.b.wait_held("POST /api/refresh", count=2)
        s4 = mixed_snapshot(4, cpi_us="2026-11-01", cpi_in="2026-10-01", rbi=(("2026-11-20", 5.5), ("2026-12-10", 6.0)))
        self.b.held["POST /api/refresh"].reverse()                                    # newest request first
        self.b.release("POST /api/refresh", run_response(s4))
        self.idle()
        newest = self.read()
        self.assertEqual(newest["repo"], "6.00%")
        self.b.release("POST /api/refresh", run_response(s0, results(s0, "reused")))   # the stale poll answer
        self.b.pump(1.5)
        late = self.read()
        for k in ("repo", "cpi", "usCpiUpd", "gen", "rows", "labels"):
            self.assertEqual(late[k], newest[k], k)

        # a failed refresh keeps everything as shown and says so
        self.click_refresh()
        self.b.wait_held("POST /api/refresh")
        self.b.release("POST /api/refresh", bh.Response(json.dumps({"error": "refresh failed: boom"}), status=500,
                                                        ctype="application/json"))
        self.idle()
        failed = self.read()
        for k in ("repo", "cpi", "gen", "rows"):
            self.assertEqual(failed[k], newest[k], k)
        self.assertIn("obs Nov 2026", failed["usCpiUpd"])
        self.assertIn("Data refresh failed — showing saved data", failed["notice"])
        self.assertTrue(failed["summary"].startswith("Refresh failed"))
        self.assertTrue(all(s.startswith("refresh failed, showing saved data")
                            for sid, s in failed["status"].items() if ":" in sid), failed["status"])
        self.no_page_errors()


# ─── hosted (GitHub Pages) and file:// ────────────────────────────────────────
def hosted_snapshot(step, newer: bool):
    checked = pf.ago(400 - step * 100)
    entries = [pf.entry("MOSPI:CPI_2024", pf.cpi2024_rows("2026-10-01"), checked=checked),
               pf.entry("FRED:CPIAUCNS", pf.cpiaucns_rows("2026-11-01" if newer else "2026-10-01"), checked=checked),
               pf.entry("RBI:POLICY_RATES", pf.rbi_rows([("2026-11-20", 5.5)] + ([("2026-12-10", 6.0)] if newer else [])),
                        checked=checked)]
    if newer:
        mpc = [["2026-04-08", 5.25, 5.0, 5.5, 0, 0], ["2026-06-05", 5.25, 5.0, 5.5, 0, 0], ["2026-08-05", 5.25, 5.0, 5.5, 0, 0],
               ["2026-10-07", 5.5, 5.25, 5.75, 25, 0], ["2026-12-04", 6.0, 5.75, 6.25, 50, 0]]
        entries.append(pf.entry("RBI:MPC_DECISIONS", mpc, checked=checked))
    return pf.snapshot(entries, generated_at=checked)


class HostedAndFileTests(FlowBase):
    def test_hosted_refresh_rereads_the_published_snapshot_and_never_rolls_back(self):
        old = hosted_snapshot(0, newer=False)
        self.open(Site(HOSTED, old))
        self.idle()
        v0 = self.read()
        self.assertEqual((v0["repo"], v0["labels"][-1]), ("5.50%", "Q3 2026"))
        self.assertEqual(v0["ds"]["repo"][-2:], [None, None])               # Q2/Q3 2026 not verified yet
        self.assertEqual([r[1] for r in v0["rows"][:2]], ["Unavailable", "Unavailable"])
        self.assertIn("No change", v0["summary"])

        self.site.snap = hosted_snapshot(1, newer=True)                     # the scheduled job published
        self.click_refresh()
        self.idle()
        v = self.read()
        self.assertEqual(v["repo"], "6.00%")
        self.assertEqual(v["ds"]["repo"][-2:], [5.25, 5.25])                # verified by the MPC holds
        self.assertEqual([r[1] for r in v["rows"][:2]], ["5.25", "5.25"])
        self.assertIn("MPC 2026-08-05: held at 5.25%", v["repoTitles"][0])
        self.assertIn("+0.75 pp vs Q3 2026 qtr-end (MPC decision level)", v["repoChange"])
        self.assertIn("last MPC decision 04 Dec 2026: +50 bps to 6.00% (effective date not stated)", v["repoSub"])
        self.assertIn("obs Nov 2026", v["usCpiUpd"])
        self.assertIn("Data checked by scheduled job", v["notice"])
        self.assertIn("New period", v["summary"])

        self.site.snap = old                                                # a stale cached copy comes back
        self.click_refresh()
        self.idle()
        again = self.read()
        for k in ("repo", "usCpiUpd", "rows", "gen"):
            self.assertEqual(again[k], v[k], k)
        self.assertIn("No change", again["summary"])
        self.assertFalse([u for _, u in self.b.requests if "/api/" in u])  # hosted never calls the local API
        self.no_page_errors()

    def test_file_mode_shows_saved_data_only(self):
        def route(req):
            u = req["url"]
            if u.startswith("file:"):
                return bh.CONTINUE
            if "cdn.jsdelivr.net" in u:
                return bh.Response(bh.CHART_STUB if "chart.js@" in u else b"", ctype="text/javascript")
            return None
        self.b = bh.Browser(route, pf.NOW)
        self.addCleanup(self.b.close)
        self.b.goto("file:///" + bh.PAGE_PATH.replace("\\", "/"))
        self.idle()
        v = self.read()
        self.assertIn("Opened directly as a file", v["notice"])
        self.assertIsNone(v["summary"])                                     # browser FX check refused here
        self.assertTrue(all(s.startswith("not checked") for sid, s in v["status"].items() if sid.startswith(("FRED", "MOSPI"))))
        self.click_refresh()
        self.idle()
        self.assertFalse([u for _, u in self.b.requests if "/api/" in u])
        self.no_page_errors()


# ─── the real local server and pipeline, end to end ───────────────────────────
@unittest.skipUnless(BROWSER, "no Chromium-based browser (Edge or Chrome) installed")
class RealServerTests(unittest.TestCase):
    """server.py + refresh_data.refresh() with fake providers: a provider publishes, the user clicks
    Refresh Data, and the page shows the new US release and RBI decision without a reload."""

    def setUp(self):
        import refresh_data as rd
        import server
        import test_release_sources as trs
        self.rd, self.server, self.trs = rd, server, trs
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "macro_snapshot.js")
        self.published = False
        base = dt.datetime(2026, 12, 11, 9, 0, tzinfo=dt.timezone.utc)
        t0 = time.monotonic()
        self.clock = lambda: (base + dt.timedelta(seconds=time.monotonic() - t0)).replace(microsecond=0)

        def fixed(rows):
            def fetch(getter, today):
                return {"observations": rows, "missing_skipped": 0, "request_url": "fixture"}
            return fetch
        saved = (rd.SOURCES, dict(server.STATIC), server.LOG_PATH, rd.refresh)
        self.addCleanup(self.restore, saved)
        rd.SOURCES = {sid: {**rd.SOURCES[sid]} for sid in ("FRED:CPIAUCNS", "DOL:CPI_RELEASE", "RBI:MPC_DECISIONS", "MOSPI:CPI_2024")}
        rd.SOURCES["MOSPI:CPI_2024"]["fetch"] = fixed(pf.cpi2024_rows("2026-10-01"))
        real = rd.refresh
        rd.refresh = lambda force=False, wait_seconds=None, **kw: real(force=force, wait_seconds=wait_seconds, getter=self.getter,
                                                                        path=self.path, now=kw.get("now") or self.clock())
        server.STATIC["/data/macro_snapshot.js"] = (self.path, server.STATIC["/data/macro_snapshot.js"][1])
        server.LOG_PATH = os.path.join(self.tmp.name, "server.log")
        rd.refresh(force=True, now=self.clock() - dt.timedelta(hours=1))      # yesterday's state, saved an hour ago
        self.httpd = server.Server(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.origin = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def restore(self, saved):
        self.rd.SOURCES, static, self.server.LOG_PATH, self.rd.refresh = saved
        self.server.STATIC.clear()
        self.server.STATIC.update(static)

    def getter(self, url, binary=False):
        trs = self.trs
        if "fredgraph" in url:
            return "observation_date,CPIAUCNS\n" + "".join(
                f"{d},{v}\n" for d, v in pf.cpiaucns_rows("2026-11-01" if self.published else "2026-10-01"))
        if url == self.rd.DOL_URL:
            return trs.DOL_PAGE if self.published else trs.DOL_PAGE.replace("cpi_12102026", "cpi_11132026")
        if url.endswith("cpi_12102026.pdf"):
            return trs.pdf("Consumer Price Index - November 2026")
        if url.endswith("cpi_11132026.pdf"):
            return trs.pdf("Consumer Price Index - October 2026")
        if url == self.rd.RBI_POLICY_URL:
            listing = trs.LISTING if self.published else trs.LISTING.split('<tr><td class="tableheader"><b>Dec 04')[0] + \
                trs.LISTING[trs.LISTING.index('<tr><td class="tableheader"><b>Oct 07'):]
            return listing
        return {trs.URL(63287): trs.HOLD, trs.URL(63742): trs.HIKE_25, trs.URL(64116): trs.HIKE_50}[url]

    def route(self, req):
        if req["url"].startswith(self.origin):
            return bh.CONTINUE
        if "cdn.jsdelivr.net" in req["url"]:
            return bh.Response(bh.CHART_STUB if "chart.js@" in req["url"] else b"", ctype="text/javascript")
        return None

    def test_provider_publishes_and_refresh_shows_it(self):
        b = bh.Browser(self.route, pf.NOW)
        self.addCleanup(b.close)
        b.goto(self.origin + PAGE)
        b.wait_for("!document.getElementById('refreshBtn').disabled && RUN.mode === 'server' && RUN.ok", what="first load")
        before = b.evaluate(READ)
        self.assertFalse(any("CPI YoY · Nov" in r for r in before["timeline"]))
        self.assertIn("obs Oct 2026", before["usCpiUpd"])
        self.assertIn("MPC decision 07 Oct 2026: +25 bps to 5.50%", before["repoSub"])

        self.published = True                                     # BLS and RBI publish
        b.evaluate("document.getElementById('refreshBtn').click()")
        b.wait_for("!document.getElementById('refreshBtn').disabled && document.getElementById('usCpiUpd').textContent.includes('Nov 2026')",
                   what="refresh with new data")
        v = b.evaluate(READ)
        saved, _ = self.rd.read_snapshot(self.path)
        nov = saved["DOL:CPI_RELEASE"]["observations"][-1]
        self.assertEqual(nov[:2], ["2026-12-10", 202611])
        self.assertIsNotNone(nov[2])                               # as-released actual recorded by the pipeline
        rows = [r for r in v["timeline"] if "CPI YoY · Nov" in r]
        self.assertEqual(len(rows), 1)
        self.assertIn(f"Act {nov[2]:.1f}%", rows[0])
        self.assertIn("Consensus unavailable", rows[0])
        self.assertIn("+50 bps to 6.00%", v["repoSub"])
        self.assertEqual(v["repo"], "6.00%")                       # decision newer than any current-rates reading
        self.assertIn("US CPI → Nov 2026", v["summary"])
        self.assertIn("RBI MPC decisions → decision of 04 Dec 2026", v["summary"])
        self.assertEqual([c for c in b.console if c.startswith("EXCEPTION")], [])


if __name__ == "__main__":
    unittest.main()
