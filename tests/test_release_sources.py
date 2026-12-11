"""Fixture tests for the release and policy-decision sources (no network):
RBI MPC decisions, BLS release copies on dol.gov, the BEA schedule, and as-released actuals.

The HTML fixtures copy the structure of the real pages (read 2026-12-11), with shortened text.
"""
import datetime as dt
import os
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import refresh_data as rd  # noqa: E402

TODAY = dt.date(2026, 12, 11)
NOW = dt.datetime(2026, 12, 11, 9, 0, tzinfo=dt.timezone.utc)


# ─── RBI: Monetary Policy Statements page and MPC resolutions ─────────────────
def rbi_block(date, meeting, prid):
    return (f'<tr><td class="tableheader"><b>{date}</b></td></tr><tr><td class="tableheader"><b>Bi-monthly '
            f'Monetary Policy Statement, 2026-2027</b></td></tr><tr><td><table><TR vAlign=\'top\'>  <TD colSpan=\'2\'>'
            f'<a href="https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid={prid + 1}" class=\'link2\'>'
            f'Governor’s Statement</a></TD></TR><TR vAlign=\'top\'>  <TD colSpan=\'2\'>Resolution of the Monetary '
            f'Policy Committee (MPC) {meeting}<BR>    <DIR>      <li><a href="https://www.rbi.org.in/scripts/'
            f'BS_PressReleaseDisplay.aspx?prid={prid}" target="_blank" class=\'link2\'>Full Document</a></li>    '
            f'</DIR></TD>  </TR><TD colSpan=\'2\'>Statement on Developmental and Regulatory Policies<BR>'
            f'<DIR><li><a href="https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid={prid + 2}">'
            f'Full Document</a></li></DIR></TD></table></td></tr>')


LISTING = ("<html><table>" + rbi_block("Dec 04, 2026", "December 2 to 4, 2026", 64116)
           + rbi_block("Oct 07, 2026", "October 5 to 7, 2026", 63742)
           + rbi_block("Aug 05, 2026", "August 3 to 5, 2026", 63287) + "</table></html>")
URL = "https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid={}".format


def resolution(decision, sdf, msf):
    return ("<html><head><title>RBI</title></head><body><p class='head'>Monetary Policy Statement, 2026-27 "
            "Resolution of the Monetary Policy Committee (MPC) December 2 to 4, 2026</p>"
            "<p>1. The Monetary Policy Committee (MPC) held its meeting.</p>"
            f"<p>2. After a detailed assessment of the outlook, the MPC voted {decision} per cent. Consequently, "
            f"the standing deposit facility (SDF) rate stands adjusted at {sdf} per cent and the marginal "
            f"standing facility (MSF) rate and the Bank Rate at {msf} per cent. The MPC also decided to "
            "retain the stance.</p></body></html>")


HIKE_50 = resolution("to increase the policy repo rate under the liquidity adjustment facility (LAF) by 50 bps to 6.00",
                     "5.75", "6.25")
HIKE_25 = resolution("to increase the policy repo rate under the liquidity adjustment facility (LAF) by 25 bps to 5.50",
                     "5.25", "5.75")
HOLD = resolution("unanimously to keep the policy repo rate under the liquidity adjustment facility (LAF) "
                  "unchanged at 5.25", "5.00", "5.50")
CUT = resolution("to reduce the policy repo rate under the liquidity adjustment facility (LAF) by 25 basis points to 5.25",
                 "5.00", "5.50")


class RbiDecisionTests(unittest.TestCase):
    def test_listing_dates_and_links_oldest_first(self):
        self.assertEqual(rd.parse_rbi_policy_listing(LISTING), [
            ("2026-08-05", URL(63287)), ("2026-10-07", URL(63742)), ("2026-12-04", URL(64116))])

    def test_listing_rejects_meeting_that_does_not_end_on_its_date(self):
        bad = rbi_block("Dec 05, 2026", "December 2 to 4, 2026", 64116)
        with self.assertRaisesRegex(ValueError, "does not end on its listing date"):
            rd.parse_rbi_policy_listing(bad)

    def test_listing_rejects_foreign_link_and_empty_page(self):
        with self.assertRaisesRegex(ValueError, "unexpected resolution link"):
            rd.parse_rbi_policy_listing(rbi_block("Dec 04, 2026", "December 2 to 4, 2026", 64116)
                                        .replace("https://www.rbi.org.in/scripts/", "https://example.com/"))
        with self.assertRaisesRegex(ValueError, "no MPC resolutions"):
            rd.parse_rbi_policy_listing("<html>maintenance</html>")

    def test_listing_meeting_across_months(self):
        got = rd.parse_rbi_policy_listing(rbi_block("Oct 01, 2026", "September 29 to October 1, 2026", 1))
        self.assertEqual(got[0][0], "2026-10-01")

    def test_resolution_wordings(self):
        self.assertEqual(rd.parse_rbi_resolution(HIKE_50),
                         {"repo": 6.0, "sdf": 5.75, "msf": 6.25, "change_bps": 50, "immediate": 0})
        self.assertEqual(rd.parse_rbi_resolution(HOLD)["change_bps"], 0)
        self.assertEqual(rd.parse_rbi_resolution(CUT)["change_bps"], -25)
        self.assertEqual(rd.parse_rbi_resolution(HIKE_50.replace("6.00 per cent.", "6.00 per cent with immediate effect."))
                         ["immediate"], 1)

    def test_resolution_rejects(self):
        cases = {"not an MPC resolution": "<html>Press release</html>",
                 "decision not found": HIKE_50.replace("voted to increase", "discussed"),
                 "corridor inconsistent": resolution("to increase the policy repo rate by 25 bps to 6.00", "6.25", "6.50"),
                 "SDF / MSF levels not found": HIKE_50.replace("standing deposit facility (SDF) rate", "deposit rate")}
        for why, page in cases.items():
            with self.subTest(why), self.assertRaisesRegex(ValueError, why.split()[0]):
                rd.parse_rbi_resolution(page)

    def pages(self, **over):
        p = {rd.RBI_POLICY_URL: LISTING, URL(63287): HOLD, URL(63742): HIKE_25, URL(64116): HIKE_50}
        p.update(over)
        self.requested = []

        def get(url, binary=False):
            self.requested.append(url)
            return p[url]
        return get

    def test_fetcher_reads_only_new_resolutions_and_keeps_history(self):
        prev = {"observations": [["2026-06-05", 5.25, 5.0, 5.5, 0, 0], ["2026-08-05", 5.25, 5.0, 5.5, 0, 0],
                                 ["2026-10-07", 5.5, 5.25, 5.75, 25, 0]]}
        entry, res = rd.refresh_source("RBI:MPC_DECISIONS", rd.SOURCES["RBI:MPC_DECISIONS"], prev, NOW, self.pages())
        self.assertEqual(self.requested, [rd.RBI_POLICY_URL, URL(64116)])         # 2 known resolutions not re-read
        self.assertEqual([r[0] for r in entry["observations"]],
                         ["2026-06-05", "2026-08-05", "2026-10-07", "2026-12-04"])  # Jun kept although no longer listed
        self.assertEqual(entry["observations"][-1], ["2026-12-04", 6.0, 5.75, 6.25, 50, 0])
        self.assertEqual((res["new_obs"], res["revised"]), (1, 0))

    def test_fetcher_rejects_a_gap_in_the_chain_of_decisions(self):
        # Oct decision says +25 to 5.75, so it started from 5.50, but Aug set 5.25: a decision is missing
        oct_ = resolution("to increase the policy repo rate under the liquidity adjustment facility (LAF) by 25 bps "
                          "to 5.75", "5.50", "6.00")
        get = self.pages(**{URL(63742): oct_})
        entry, res = rd.refresh_source("RBI:MPC_DECISIONS", rd.SOURCES["RBI:MPC_DECISIONS"], None, NOW, get)
        self.assertEqual(res["action"], "failed")
        self.assertIn("a decision is missing", res["error"]["detail"])


# ─── BLS release copies on dol.gov ─────────────────────────────────────────────
DOL_PAGE = ('<p>BLS posts its releases here.</p><ul><li><a href="/newsroom/economicdata/empsit_12042026.pdf">'
            'Employment Situation</a></li><li><a href="/newsroom/economicdata/ppi_11132026.pdf">Producer Price '
            'Index</a></li><li><a href="/newsroom/economicdata/cpi_12102026.pdf">Consumer Price Index</a></li>'
            '<li><a href="/newsroom/economicdata/cpi_11132026.pdf">Consumer Price Index (previous)</a></li></ul>')


def pdf(title=None, hex_title=None, xmp=None):
    """A small PDF whose info dictionary sits in a Flate-compressed object stream, like the BLS files."""
    info = b"<</Producer(Acrobat)"
    if title is not None:
        info += b"/Title(" + title.encode("latin-1").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"
    if hex_title is not None:
        info += b"/Title<FEFF" + hex_title.encode("utf-16-be").hex().upper().encode() + b">"
    info += b">>"
    body = zlib.compress(b"2 0 " + info)
    out = (b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<</Type/ObjStm/N 1/First 4/Filter/FlateDecode/Length "
           + str(len(body)).encode() + b">>\nstream\n" + body + b"\nendstream\nendobj\n")
    if xmp is not None:
        meta = ('<x:xmpmeta><rdf:RDF><rdf:Description><dc:title><rdf:Alt><rdf:li xml:lang="x-default">'
                f'{xmp}</rdf:li></rdf:Alt></dc:title></rdf:Description></rdf:RDF></x:xmpmeta>').encode()
        out += b"3 0 obj\n<</Type/Metadata/Subtype/XML/Length " + str(len(meta)).encode() + b">>\nstream\n" + meta + b"\nendstream\nendobj\n"
    return out + b"%%EOF\n"


class DolReleaseTests(unittest.TestCase):
    def test_links_newest_copy_per_kind(self):
        self.assertEqual(rd.parse_dol_links(DOL_PAGE), {
            "empsit": ("2026-12-04", "https://www.dol.gov/newsroom/economicdata/empsit_12042026.pdf"),
            "cpi": ("2026-12-10", "https://www.dol.gov/newsroom/economicdata/cpi_12102026.pdf")})

    def test_titles_from_compressed_info_hex_and_xmp(self):
        self.assertIn("Consumer Price Index - November 2026", rd.pdf_titles(pdf("Consumer Price Index - November 2026")))
        self.assertIn("The Employment Situation – November 2026",
                      rd.pdf_titles(pdf(hex_title="The Employment Situation – November 2026")))
        self.assertIn("The Employment Situation - November 2026",
                      rd.pdf_titles(pdf(xmp="The Employment Situation - November 2026")))
        with self.assertRaisesRegex(ValueError, "not a PDF"):
            rd.pdf_titles(b"<html>Access denied</html>")

    def test_reference_month_rules(self):
        t = ["Consumer Price Index - November 2026", "cpi.tables"]
        self.assertEqual(rd.release_ref_month(t, "Consumer Price Index", "2026-12-10"), 202611)
        with self.assertRaisesRegex(ValueError, "cannot have been released"):
            rd.release_ref_month(t, "Consumer Price Index", "2026-11-28")      # before the month ended
        with self.assertRaisesRegex(ValueError, "cannot have been released"):
            rd.release_ref_month(t, "Consumer Price Index", "2027-04-15")      # implausibly late
        with self.assertRaisesRegex(ValueError, "naming one"):
            rd.release_ref_month(["Consumer Price Index - October 2026"] + t, "Consumer Price Index", "2026-12-10")
        with self.assertRaisesRegex(ValueError, "naming one"):
            rd.release_ref_month(["Producer Price Index - November 2026"], "Consumer Price Index", "2026-12-10")

    def getter(self, docs):
        self.requested = []

        def get(url, binary=False):
            self.requested.append((url, binary))
            return DOL_PAGE if url == rd.DOL_URL else docs[url]
        return get

    def test_fetcher_downloads_pdf_once_and_keeps_earlier_releases(self):
        url = "https://www.dol.gov/newsroom/economicdata/cpi_12102026.pdf"
        get = self.getter({url: pdf("Consumer Price Index - November 2026")})
        spec = rd.SOURCES["DOL:CPI_RELEASE"]
        entry, _ = rd.refresh_source("DOL:CPI_RELEASE", spec, {"observations": [["2026-11-13", 202610, 3.1]]}, NOW, get)
        self.assertEqual(entry["observations"], [["2026-11-13", 202610, 3.1], ["2026-12-10", 202611, None]])
        self.assertEqual(self.requested, [(rd.DOL_URL, False), (url, True)])
        again, res = rd.refresh_source("DOL:CPI_RELEASE", spec, {**entry, "observations": [
            ["2026-11-13", 202610, 3.1], ["2026-12-10", 202611, 2.9]]}, NOW, get)
        self.assertEqual(self.requested[-1], (rd.DOL_URL, False))               # PDF not fetched again
        self.assertEqual(again["observations"][-1], ["2026-12-10", 202611, 2.9])  # recorded actual kept
        self.assertEqual((res["new_obs"], res["revised"]), (0, 0))

    def test_fetcher_rejects_future_date_and_wrong_document(self):
        spec = rd.SOURCES["DOL:EMPSIT_RELEASE"]
        url = "https://www.dol.gov/newsroom/economicdata/empsit_12042026.pdf"
        _, res = rd.refresh_source("DOL:EMPSIT_RELEASE", spec, None, NOW,
                                   self.getter({url: pdf("Consumer Price Index - November 2026")}))
        self.assertEqual(res["action"], "failed")
        early = dt.datetime(2026, 12, 3, tzinfo=dt.timezone.utc)
        _, res = rd.refresh_source("DOL:EMPSIT_RELEASE", spec, None, early,
                                   self.getter({url: pdf("The Employment Situation - November 2026")}))
        self.assertIn("in the future", res["error"]["detail"])


# ─── BEA release schedule ──────────────────────────────────────────────────────
def bea_row(date, title, view=None):
    link = f'<a class="btn btn-primary btn-xs" href="/news/2026/{view}">View</a>' if view else ""
    return (f'<tr class="scheduled-releases-type-press">\n  <td class="scheduled-date no-wrap"><div class="release-date">'
            f'{date}</div>\n<small class="text-muted">8:30 AM</small>  </td>\n  <td class="views-field"><div '
            f'class="icon-letter"><span class="caps">N</span><span class="tail">ews</span></div></td>\n  <td '
            f'class="release-title views-field">{title}   </td>\n  <td class="views-field-url">{link}  </td>\n</tr>\n')


BEA_PAGE = ('<table class="table"><thead><tr><th id="col" aria-sort="ascending" scope="col">Year 2026</th>'
            '<th>Type</th><th>Release</th></tr></thead><tbody>'
            + bea_row("January 22", "Personal Income and Outlays, October and November 2025", "pio-oct-nov-2025")
            + bea_row("January 29", "GDP (Advance Estimate), 4th Quarter 2025", "gdp-q4")
            + bea_row("November 25", "Personal Income and Outlays, October 2026", "pio-oct-2026")
            + bea_row("December 23", "Personal Income and Outlays, November 2026")
            + "</tbody></table>")


class BeaScheduleTests(unittest.TestCase):
    def test_rows(self):
        self.assertEqual(rd.parse_bea_pio(BEA_PAGE), [["2026-01-22", 202511, 1, None], ["2026-11-25", 202610, 1, None],
                                                      ["2026-12-23", 202611, 0, None]])

    def test_rejects(self):
        cases = {"year header": BEA_PAGE.replace("Year 2026", "Upcoming"),
                 "no Personal Income": BEA_PAGE.replace("Personal Income and Outlays", "Personal Income by State"),
                 "cannot be released": BEA_PAGE.replace("November 25", "October 25"),
                 "release date": BEA_PAGE.replace('<div class="release-date">December 23</div>', "")}
        for why, page in cases.items():
            with self.subTest(why), self.assertRaisesRegex(ValueError, why):
                rd.parse_bea_pio(page)

    def test_published_before_its_date_is_rejected(self):
        early = dt.datetime(2026, 11, 20, tzinfo=dt.timezone.utc)
        _, res = rd.refresh_source("BEA:PCE_RELEASES", rd.SOURCES["BEA:PCE_RELEASES"], None, early,
                                   lambda u, binary=False: BEA_PAGE)
        self.assertIn("published before its date", res["error"]["detail"])

    def test_unconfirmed_rows_are_dropped_and_published_actuals_kept(self):
        prev = {"observations": [["2025-12-19", 202510, 1, 2.8],       # published, no longer listed: kept
                                 ["2026-11-25", 202610, 1, 2.9],       # actual recorded earlier: kept
                                 ["2026-12-18", 202611, 0, None]]}     # old upcoming date, moved: dropped
        entry, _ = rd.refresh_source("BEA:PCE_RELEASES", rd.SOURCES["BEA:PCE_RELEASES"], prev, NOW,
                                     lambda u, binary=False: BEA_PAGE)
        self.assertEqual(entry["observations"], [["2025-12-19", 202510, 1, 2.8], ["2026-01-22", 202511, 1, None],
                                                 ["2026-11-25", 202610, 1, 2.9], ["2026-12-23", 202611, 0, None]])


# ─── As-released actuals ───────────────────────────────────────────────────────
def months(first_year, first_month, values):
    out, y, m = [], first_year, first_month
    for v in values:
        out.append([f"{y}-{m:02d}-01", v])
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


class AsReleasedTests(unittest.TestCase):
    def sources(self, cpi_last=336.0, cpi_months=26, payems=(159000.0, 159060.0, 159109.0)):
        cpi = months(2024, 10, [320 + i * 0.5 for i in range(cpi_months - 1)] + [cpi_last])
        return {"FRED:CPIAUCNS": {"observations": cpi},
                "FRED:PAYEMS": {"observations": months(2026, 9, list(payems))},
                "FRED:PCEPILFE": {"observations": months(2025, 10, [120.0] + [121.0] * 11 + [123.6])},
                "DOL:CPI_RELEASE": {"fields": rd.SOURCES["DOL:CPI_RELEASE"]["fields"],
                                    "observations": [["2026-11-13", 202610, 3.0], ["2026-12-10", 202611, None]]},
                "DOL:EMPSIT_RELEASE": {"fields": rd.SOURCES["DOL:EMPSIT_RELEASE"]["fields"],
                                       "observations": [["2026-12-04", 202611, None]]},
                "BEA:PCE_RELEASES": {"fields": rd.SOURCES["BEA:PCE_RELEASES"]["fields"],
                                     "observations": [["2026-11-25", 202610, 1, None], ["2026-12-23", 202611, 0, None]]}}

    def test_actual_recorded_when_series_reaches_the_release_month(self):
        s = self.sources()
        rd.attach_release_actuals(s)
        # Nov 2026 CPI 336.0 vs Nov 2025 = 320 + 13 * 0.5 = 326.5 -> 2.9 %
        self.assertEqual(s["DOL:CPI_RELEASE"]["observations"][-1], ["2026-12-10", 202611, 2.9])
        self.assertEqual(s["DOL:CPI_RELEASE"]["observations"][0][2], 3.0)          # earlier release untouched
        self.assertEqual(s["DOL:EMPSIT_RELEASE"]["observations"][-1][2], 49.0)     # 159109 - 159060
        # the latest *published* BEA row (Oct 2026): 123.6 / 120.0 - 1 = 3.0 %; the upcoming row stays empty
        self.assertEqual(s["BEA:PCE_RELEASES"]["observations"], [["2026-11-25", 202610, 1, 3.0],
                                                                 ["2026-12-23", 202611, 0, None]])

    def test_not_recorded_before_the_series_has_the_month(self):
        s = self.sources(cpi_months=25)            # FRED still ends in Oct 2026
        rd.attach_release_actuals(s)
        self.assertIsNone(s["DOL:CPI_RELEASE"]["observations"][-1][2])

    def test_never_overwritten_by_a_revision(self):
        s = self.sources()
        rd.attach_release_actuals(s)
        s["FRED:PAYEMS"]["observations"] = months(2026, 9, [159000.0, 159060.0, 159150.0])   # revised to +90
        rd.attach_release_actuals(s)
        self.assertEqual(s["DOL:EMPSIT_RELEASE"]["observations"][-1][2], 49.0)

    def test_missing_base_month_leaves_actual_empty(self):
        s = self.sources()
        s["FRED:PAYEMS"]["observations"] = months(2026, 11, [159109.0])
        rd.attach_release_actuals(s)
        self.assertIsNone(s["DOL:EMPSIT_RELEASE"]["observations"][-1][2])

    def test_merge_history_keeps_recorded_values(self):
        self.assertEqual(rd.merge_history([["2026-11-25", 202610, 1, 3.0]], [["2026-11-25", 202610, 1, None]]),
                         [["2026-11-25", 202610, 1, 3.0]])


class ReleaseRefreshFlowTests(unittest.TestCase):
    """refresh() records the actual in the saved file, and keeps it when FRED later revises the month."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "data", "macro_snapshot.js")
        self._sources = rd.SOURCES
        rd.SOURCES = {k: {**self._sources[k]} for k in ("FRED:PAYEMS", "DOL:EMPSIT_RELEASE")}
        self.payems = "observation_date,PAYEMS\n2026-09-01,159000\n2026-10-01,159060\n2026-11-01,159109\n"

    def tearDown(self):
        rd.SOURCES = self._sources
        self.tmp.cleanup()

    def get(self, url, binary=False):
        if "fred" in url:
            return self.payems
        if url == rd.DOL_URL:
            return DOL_PAGE
        if url.endswith("empsit_12042026.pdf"):
            return pdf("The Employment Situation - November 2026")
        raise AssertionError(url)

    def test_flow(self):
        rd.refresh(force=True, getter=self.get, path=self.path, now=NOW)
        saved, _ = rd.read_snapshot(self.path)
        self.assertEqual(saved["DOL:EMPSIT_RELEASE"]["observations"], [["2026-12-04", 202611, 49.0]])
        self.payems = "observation_date,PAYEMS\n2026-09-01,159000\n2026-10-01,159060\n2026-11-01,159180\n"
        out = rd.refresh(force=True, getter=self.get, path=self.path, now=NOW + dt.timedelta(hours=1))
        src = out["snapshot"]["sources"]
        self.assertEqual(src["FRED:PAYEMS"]["observations"][-1], ["2026-11-01", 159180.0])   # trend revised
        self.assertEqual(src["DOL:EMPSIT_RELEASE"]["observations"], [["2026-12-04", 202611, 49.0]])  # release kept


if __name__ == "__main__":
    unittest.main()
