"""Pure rules in the page, run in Node on small fixtures. Each block sits between markers in
india_macro_dashboard_v5.html and is extracted verbatim, so the shipped code is what is tested:

  <repo-history-rule>   repoQuarterLevels: quarter-end repo level from dated MPC decisions
  <us-release-merge>    usOfficialEvents / usMergeReleases: official releases + manual consensus
  <snapshot-accept>     acceptSnapshot: per-source "later attempt wins", and what changed

Skipped if Node.js is not installed.
"""
import json
import os
import re
import shutil
import subprocess
import unittest

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "india_macro_dashboard_v5.html")
NODE = shutil.which("node")


def block(name: str) -> str:
    with open(PAGE, encoding="utf-8") as f:
        html = f.read()
    m = re.search(rf"// <{name}>[^\n]*\n(.*?)// </{name}>", html, re.S)
    if not m:
        raise AssertionError(f"{name} markers not found in the page")
    return m.group(1)


@unittest.skipUnless(NODE, "Node.js not installed")
class PageRuleTests(unittest.TestCase):
    def run_js(self, name, expression):
        script = block(name) + f"\nprocess.stdout.write(JSON.stringify({expression}));"
        r = subprocess.run([NODE, "-"], input=script, encoding="utf-8", capture_output=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)


DECISIONS = [["2026-04-08", 5.25, 5.0, 5.5, 0, 0], ["2026-06-05", 5.25, 5.0, 5.5, 0, 0],
             ["2026-08-05", 5.25, 5.0, 5.5, 0, 0], ["2026-10-07", 5.5, 5.25, 5.75, 25, 0],
             ["2026-12-04", 6.0, 5.75, 6.25, 50, 0]]
QE = ["2026-03-31", "2026-06-30", "2026-09-30", "2026-12-31"]
FALLBACK = [5.25, None, None, None]
READINGS = [["2026-11-15", 5.5, 5.25, 5.75, 5.75], ["2026-12-10", 6.0, 5.75, 6.25, 6.25]]


class RepoHistoryTests(PageRuleTests):
    def levels(self, decisions=DECISIONS, readings=READINGS, today="2026-12-11", fallback=FALLBACK, qe=QE):
        args = ", ".join(json.dumps(x) for x in (qe, decisions, readings, fallback, today))
        return self.run_js("repo-history-rule", f"repoQuarterLevels({args})")

    def test_holds_verify_and_unfinished_quarter_stays_empty(self):
        r = self.levels()
        self.assertEqual(r["levels"], [5.25, 5.25, 5.25, None])
        self.assertEqual(r["src"][0], "manual MPC log (verified)")           # before the first decision
        self.assertEqual(r["src"][1], "MPC 2026-06-05: held at 5.25%")
        self.assertEqual(r["src"][2], "MPC 2026-08-05: held at 5.25%")       # the Oct hike came after Sep 30
        self.assertEqual(r["src"][3], "quarter has not ended")

    def test_a_change_counts_only_when_confirmed(self):
        r = self.levels(today="2027-01-05")
        self.assertEqual(r["levels"][3], 6.0)
        self.assertIn("confirmed by RBI reading 2026-12-10", r["src"][3])
        r = self.levels(today="2027-01-05", readings=[])
        self.assertIsNone(r["levels"][3])
        self.assertIn("no stated effective date", r["src"][3])
        immediate = DECISIONS[:-1] + [DECISIONS[-1][:5] + [1]]
        r = self.levels(today="2027-01-05", readings=[], decisions=immediate)
        self.assertEqual((r["levels"][3], r["src"][3]), (6.0, "MPC 2026-12-04: +50 bps to 6.00% (immediate effect)"))

    def test_contradicting_reading_and_long_gap_give_unavailable(self):
        late = READINGS + [["2026-12-20", 5.5, 5.25, 5.75, 5.75]]
        r = self.levels(today="2027-01-05", readings=late)
        self.assertIsNone(r["levels"][3])
        self.assertIn("disagrees with MPC 2026-12-04", r["src"][3])
        r = self.levels(today="2027-01-05", decisions=DECISIONS[:3], readings=[])
        self.assertEqual(r["levels"], [5.25, 5.25, 5.25, None])
        self.assertIn("no MPC decision recorded in the 80 days", r["src"][3])

    def test_without_decisions_only_the_manual_history_is_used(self):
        r = self.levels(decisions=[], readings=[])
        self.assertEqual(r["levels"], [5.25, None, None, None])
        self.assertEqual(r["src"][1], "unavailable: no verified MPC level")


MANUAL = [{"date": "2026-12-10", "ind": "CPI YoY · Nov", "actual": 2.9, "forecast": 3.0, "previous": 3.1, "unit": "%"},
          {"date": "2026-06-05", "ind": "NFP · May", "actual": 172, "forecast": 85, "previous": 179, "unit": "K"}]
UPCOMING = [{"date": "2026-12-23", "ind": "Core PCE YoY · Nov", "forecast": 2.8, "previous": 2.9, "unit": "%", "type": "infl"},
            {"date": "2026-12-10", "ind": "CPI YoY · Nov", "forecast": 3.0, "previous": 3.1, "unit": "%", "type": "infl"},
            {"date": "2026-07-03", "ind": "NFP · Jun", "forecast": 110, "previous": 172, "unit": "K", "type": "nfp"}]
LOGS = {"cpi": [["2026-12-10", 202611, 2.9]], "nfp": [["2026-12-04", 202611, 20.0]],
        "pce": [["2026-11-25", 202610, 1, None], ["2026-12-22", 202611, 0, None]]}
SERIES = {"nfp": {"2026-10": 80, "2026-11": 35}, "pce": {"2026-09": 2.95, "2026-10": 2.87}, "cpi": {"2026-10": 3.1, "2026-11": 2.94}}


class ReleaseMergeTests(PageRuleTests):
    def merge(self, manual=MANUAL, upcoming=UPCOMING, logs=LOGS, today="2026-12-11"):
        expr = (f"(() => {{ const S = {json.dumps(SERIES)}; const val = (k, m) => (S[k] || {{}})[m] ?? null;"
                f" const off = usOfficialEvents({json.dumps(logs)}, val);"
                f" return {{ off, m: usMergeReleases({json.dumps(manual)}, {json.dumps(upcoming)}, off, {json.dumps(today)}) }}; }})()")
        return self.run_js("us-release-merge", expr)

    def test_official_release_without_consensus(self):
        r = self.merge(manual=[], upcoming=[])
        nfp = [e for e in r["m"]["released"] if e["ind"] == "NFP · Nov"][0]
        self.assertEqual((nfp["actual"], nfp["actualBasis"], nfp["forecast"], nfp["previous"]), (20.0, "as released", None, 80))
        pce = [e for e in r["m"]["released"] if e["ind"] == "Core PCE YoY · Oct"][0]
        self.assertEqual((pce["actual"], pce["actualBasis"]), (2.87, "as currently published"))   # not recorded: current value
        self.assertEqual([e["ind"] for e in r["m"]["upcoming"]], ["Core PCE YoY · Nov"])
        self.assertIsNone(r["m"]["upcoming"][0]["forecast"])

    def test_manual_consensus_merges_into_the_official_event_once(self):
        r = self.merge()
        cpi = [e for e in r["m"]["released"] if e["ind"].startswith("CPI YoY")]
        self.assertEqual(len(cpi), 1)
        self.assertEqual((cpi[0]["actual"], cpi[0]["forecast"], cpi[0]["ref"]), (2.9, 3.0, "2026-11"))
        self.assertIn("consensus: manual log", cpi[0]["src"])
        # its upcoming row is gone; the PCE upcoming row takes the manual consensus and the BEA date
        up = r["m"]["upcoming"]
        self.assertEqual([(e["ind"], e["date"], e["forecast"]) for e in up], [("Core PCE YoY · Nov", "2026-12-22", 2.8)])
        self.assertEqual(r["m"]["expired"], 1)                                # NFP · Jun passed without an actual
        self.assertEqual(len([e for e in r["m"]["released"] if e["ind"].startswith("NFP")]), 2)   # May (manual) + Nov

    def test_reference_month_crosses_the_year(self):
        r = self.run_js("us-release-merge", "usRelRefMonth({date:'2027-01-13', ind:'CPI YoY · Dec'})")
        self.assertEqual(r, "2026-12")


def entry(attempt, obs, status="ok"):
    return {"last_attempt_at": attempt, "status": status, "observations": obs}


class SnapshotAcceptTests(PageRuleTests):
    def accept(self, cur, inc):
        return self.run_js("snapshot-accept", f"acceptSnapshot({json.dumps(cur)}, {json.dumps(inc)})")

    def test_later_attempt_wins_per_source_and_changes_are_counted(self):
        cur = {"generated_at": "2026-12-11T08:00:00Z", "sources": {
            "A": entry("2026-12-11T08:00:00Z", [["2026-09-01", 1], ["2026-10-01", 2]]),
            "B": entry("2026-12-11T08:30:00Z", [["2026-11-01", 5]]),
            "C": entry("2026-12-11T08:00:00Z", [["2026-11-01", 7]])}}
        inc = {"generated_at": "2026-12-11T08:10:00Z", "sources": {
            "A": entry("2026-12-11T08:10:00Z", [["2026-09-01", 1.5], ["2026-10-01", 2], ["2026-11-01", 3]]),
            "B": entry("2026-12-11T08:10:00Z", [["2026-10-01", 4]]),        # older copy: must not roll back
            "D": entry("2026-12-11T08:10:00Z", [["2026-12-01", 9]])}}
        r = self.accept(cur, inc)
        src = r["snapshot"]["sources"]
        self.assertEqual(src["A"]["observations"][-1], ["2026-11-01", 3])
        self.assertEqual(src["B"]["observations"], [["2026-11-01", 5]])
        self.assertEqual(src["C"]["observations"], [["2026-11-01", 7]])       # absent from the response: kept
        self.assertEqual(r["kept"], ["B"])
        self.assertEqual(r["changes"]["A"], {"added": 1, "revised": 1, "newest": "2026-11-01", "revisedDates": ["2026-09-01"]})
        self.assertEqual(r["changes"]["D"]["added"], 1)                       # a source seen for the first time
        self.assertNotIn("B", r["changes"])
        self.assertEqual(r["snapshot"]["generated_at"], "2026-12-11T08:10:00Z")

    def test_identical_copy_reports_no_change_and_never_moves_generated_at_back(self):
        cur = {"generated_at": "2026-12-11T09:00:00Z", "sources": {"A": entry("2026-12-11T08:00:00Z", [["2026-11-01", 1]])}}
        r = self.accept(cur, {"generated_at": "2026-12-11T07:00:00Z", "sources": {"A": entry("2026-12-11T08:00:00Z", [["2026-11-01", 1]])}})
        self.assertEqual(r["changes"], {})
        self.assertEqual(r["snapshot"]["generated_at"], "2026-12-11T09:00:00Z")


if __name__ == "__main__":
    unittest.main()
