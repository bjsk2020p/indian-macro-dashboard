"""Run the dashboard's monthly comparison logic on small, dated fixtures."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


PAGE = Path(__file__).resolve().parents[1] / "india_macro_dashboard_v5.html"
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js not installed")
class MonthlyComparisonTests(unittest.TestCase):
    def run_page(self, expression):
        # Load the shipped functions without starting the browser refresh workflow.
        script = PAGE.read_text(encoding="utf-8").rsplit("<script>", 1)[1].split("\ninitMacroGuide();")[0]
        result = subprocess.run(
            [NODE, "-"], input=script + "\nconsole.log(JSON.stringify(" + expression + "));",
            encoding="utf-8", capture_output=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_index_tooltips_have_a_shared_calendar_month_including_gaps(self):
        result = self.run_page("""(() => {
          return alignMonthlySeries(
            [{x:'2025-12-31',y:90}, {x:'2026-02-27',y:0}, {x:'2026-04-30',y:91}],
            [{x:'2026-01-01',y:100}, {x:'2026-02-01',y:105}]);
        })()""")
        months = ["2025-12", "2026-01", "2026-02", "2026-03", "2026-04"]
        def points(values):
            return [{"x": m + "-01", "y": v} for m, v in zip(months, values)]
        self.assertEqual(result, {
            "inr": points([90, None, 0, None, 91]),
            "brent": points([None, 100, 105, None, None]),
        })

    def test_rupee_change_uses_mean_fx_and_adjacent_completed_months(self):
        result = self.run_page("""(() => {
          const brent = [{x:'2025-12-01',y:10}, {x:'2026-01-01',y:12}, {x:'2026-02-01',y:50}];
          const fx = [{x:'2025-12-30',y:2}, {x:'2025-12-31',y:4}, {x:'2026-01-30',y:4},
                      {x:'2026-02-02',y:10}];
          const change = (b, f) => rupeeBrentChange(b, f, '2026-02-04');
          const setPrice = (index, price) => brent.map((p,i) => i === index ? {...p,y:price} : p);
          return [
            change(brent, fx), change(setPrice(1,0), fx), change(setPrice(0,0), fx),
            change(setPrice(1,null), fx), change(setPrice(1,NaN), fx),
            change(brent, fx.map(p => ({...p,y:0}))), change(brent, []), change([], fx),
            change(brent.slice(1), fx), change(brent, fx.slice(2))
          ];
        })()""")
        expected = {"month": "2026-01-01", "previousMonth": "2025-12-01", "percent": 60}
        self.assertEqual(result, [expected, {**expected, "percent": -100}] + [None] * 8)

    def test_fx_feed_that_stops_mid_month_cannot_supply_a_completed_month(self):
        result = self.run_page("""(() => {
          const prices = [{x:'2025-12-01',y:10}, {x:'2026-01-01',y:12}];
          const rates = [{x:'2025-12-31',y:3}, {x:'2026-01-15',y:4}];
          const change = () => rupeeBrentChange(prices, rates, '2026-02-04');
          const incomplete = change();
          rates.push({x:'2026-01-30',y:4});  // Friday before Saturday month-end
          return [incomplete, change()];
        })()""")
        self.assertEqual(result, [None, {"month": "2026-01-01", "previousMonth": "2025-12-01", "percent": 60}])
