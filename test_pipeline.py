"""Offline contract tests for shared fetches, evidence integrity and the review index."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import shutil
import unittest
from unittest.mock import Mock, patch

import collector
import company_capture as companies
import refresh
import review_brief


STAMP = "2026-12-30T02:01:00Z"
END = date(2027, 6, 30)
SITE = "https://organiser.example/"
SOURCE = dict(id="one", url=SITE, name="测试展", nameEn="Test Banking Expo", region="asia",
              topics=["banking"], official=True, enabled=True)
EVENT = dict(id="test", name="测试展", nameEn="Test Banking Expo", sourceUrl=SITE,
             countryEn="Singapore", country="新加坡", city="新加坡", cityEn="Singapore",
             startDate="2027-01-08", endDate="2027-01-09", region="asia", topics=["banking"])
ITEM = {"@type": "Event", "name": EVENT["nameEn"], "startDate": EVENT["startDate"],
        "endDate": EVENT["endDate"], "location": {"@type": "Place", "address":
            {"addressLocality": "Singapore", "addressCountry": "SG"}}}
RUN = dict(state="completed", sourceCount=1, lastRunAt=STAMP, completedAt="2026-12-30T02:02:00Z",
           sources=[dict(id="one", checkedAt=STAMP, status="success", url=SITE)])


def normalize(data, src=SOURCE):
    return collector.normalize_event(data, src, src["url"], STAMP)


def response(status=200, body=b"<h1>Organizer</h1>", **headers):
    r = Mock(status=status)
    r.getheaders.return_value = [("content-type", "text/html"), *headers.items()]
    r.read.return_value = body
    return r


class FetchTests(unittest.TestCase):
    def setUp(self):
        fake = patch.object(collector, "PinnedHTTPSConnection")
        self.connection = fake.start().return_value
        self.addCleanup(fake.stop)
        for target in ("time.sleep", "ssl.create_default_context"):
            mock = patch("collector." + target)
            mock.start()
            self.addCleanup(mock.stop)

    def test_same_content_shared_between_phases_but_not_runs(self):
        self.connection.getresponse.side_effect = [
            response(body=b"User-agent: *\nDisallow: /closed\nCrawl-delay: 4\n"),
            response(body=b"<title>Test Banking Expo 2027</title>"), response(body=b"Fresh")]
        f = collector.Fetcher(cache=collector.RunCache())
        status, _ = collector.collect_source(SOURCE, f, STAMP)
        self.assertEqual(status["status"], "manual_review")
        results = companies.scan_event_origin([(EVENT, (SITE, [], []), True)], {}, STAMP, 5, f)
        self.assertEqual(results[0]["state"], "checked")
        self.assertEqual(f.metrics["requestAttempts"], 2)
        self.assertEqual((f.metrics["pagesReused"], f.metrics["robotsReused"]), (1, 1))
        ok, delay, _, _ = collector.robots_permission(f, SITE+"closed")
        self.assertFalse(ok)
        self.assertEqual(delay, 4)
        self.assertEqual(collector.Fetcher(cache=collector.RunCache()).get(SITE)["body"], "Fresh")

    def test_cache_obeys_robots_and_redirect_checks(self):
        self.connection.getresponse.side_effect = [response(), response(301, location="https://other.example/")]
        f = collector.Fetcher(cache=collector.RunCache())
        f.get(SITE)
        rules = Mock()
        rules.can_fetch.return_value = False
        with self.assertRaisesRegex(ValueError, "robots"):
            f.get(SITE, robots=rules)
        with self.assertRaisesRegex(ValueError, "Cross-origin"):
            f.get(SITE+"redirect")
        self.assertEqual(self.connection.request.call_count, 2)

    def test_no_storage_of_transient_errors_and_no_store_or_over_budget(self):
        cases = [(response(503), 2000), (response(**{"Cache-Control":"private, no-store"}), 2000),
                 (response(), 1), (response(429), 2000), (response(vary="*"), 2000)]
        for first, budget in cases:
            with self.subTest(first=first):
                f = collector.Fetcher(cache=collector.RunCache(limit=budget))
                self.connection.getresponse.side_effect = [first, response(body=b"Next")]
                f.get(SITE)
                self.assertEqual(f.get(SITE)["body"], "Next")
                self.assertEqual(f.metrics["requestAttempts"], 2)

    def test_discovery_reaches_beyond_the_first_five_without_more_requests(self):
        links = [(SITE + str(i), ("sponsor",), False) for i in range(11)]
        all_urls = set()
        f = Mock()
        f.get.side_effect = lambda url, **kw: dict(url=url, status=200, body="<title>Test Banking Expo 2027</title>",
                                                   headers={"content-type":"text/html"})
        with patch.object(collector, "robots_permission", return_value=(True, 2, "ok", None)), \
             patch.object(companies, "directory_links", return_value=links):
            for day in range(1, 12):
                pages = companies.scan_event_origin([(EVENT, (SITE, [], []), True)], {}, f"2027-01-{day:02d}", 8, f)
                self.assertLessEqual(len(pages), 1 + companies.MAX_DIRECTORY_LINKS)
                self.assertIn(links[0][0], [p["url"] for p in pages])
                all_urls.update(p["url"] for p in pages)
        self.assertEqual(all_urls, {SITE, *(x[0] for x in links)})

    def test_core_directories_stay_visible_during_rotation(self):
        profiles = [(SITE + "speaker/" + str(i), ("speaker",), False) for i in range(12)]
        core = [(SITE + "exhibitors/", ("exhibitor",), False),
                (SITE + "sponsors/", ("sponsor",), False)]
        for day in range(1, 12):
            found = companies.discovery_batch(profiles + core, f"2027-01-{day:02d}")
            self.assertTrue(set(core).issubset(found))
            self.assertEqual(len(found), companies.MAX_DIRECTORY_LINKS)

    def test_safe_negative_robots_and_non_interchangeable_queries(self):
        f = collector.Fetcher(cache=collector.RunCache())
        self.connection.getresponse.side_effect = [response(404),response(body=b"one"),response(body=b"two")]
        for _ in range(2):
            self.assertTrue(collector.robots_permission(f, SITE)[0])
        self.assertEqual(f.get(SITE+"?ed=1")["body"], "one")
        self.assertEqual(f.get(SITE+"?ed=2")["body"], "two")
        self.assertEqual(f.metrics["requestAttempts"], 3)

    def test_outage_does_not_repeat_failures_during_directory_scan(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            config = path / "sources.json"
            config.write_text(json.dumps({"sources":[SOURCE]}))
            argv = ["collector.py", "--config", str(config), "--output-dir", temp]
            self.connection.request.side_effect = OSError("disconnected")
            with patch("sys.argv", argv), patch.object(companies, "scan") as scan, patch("sys.stderr"):
                self.assertEqual(collector.main(), 1)
            scan.assert_not_called()
            status = json.loads((path / "collection-status.json").read_bytes())
            self.assertEqual(status["state"], "transport_failure")
            self.assertEqual(status["network"]["requestAttempts"], 1)
            self.assertNotIn("completedAt", status)


class EvidenceTests(unittest.TestCase):
    def cycle(self, *items, sources=(SOURCE,), run=RUN):
        return refresh.reconcile([EVENT], {"sources":list(sources)}, run, list(items), date(2026,12,30), END)

    def test_structured_html_only_read_once(self):
        raw = dict(ITEM, name="Test Banking Expo &amp; Forum", sponsor={"@type":"Organization","name":"Example Chips"})
        html = ('<title>Test Banking Expo 2027</title><script type="application/ld+json">' +
                json.dumps(raw) + '</script><script type="application/ld+json">{</script>')
        expected = collector.extract_events(html)
        for parser in (companies.Directory(html), collector.CalendarLinks()):
            if isinstance(parser, collector.CalendarLinks):
                parser.feed(html)
            self.assertEqual(collector.events_from_blocks(parser.blocks), expected)
        self.assertEqual(expected[1], 1)

    def test_multiple_locations_hybrid_and_recurring_series(self):
        online = {"@type":"VirtualLocation","url":SITE}
        hybrid = normalize(dict(ITEM, location=[online, ITEM["location"]]))
        self.assertEqual(self.cycle(hybrid)[1][0]["action"], "confirmed")
        multi = normalize(dict(ITEM, location=[ITEM["location"], {"name":"Second city"}]))
        self.assertEqual(self.cycle(multi)[1][0]["reason"], "ambiguous_location")
        single = normalize(dict(ITEM, eventSchedule={"startDate":ITEM["startDate"]}))
        self.assertEqual(self.cycle(single)[1][0]["action"], "confirmed")
        for series in (normalize(dict(ITEM, recurrence=True)), normalize(dict(ITEM, eventSchedule={"repeatFrequency":"P1M"})),
                       dict(normalize(ITEM), missingFields=["recurrenceNeedsReview"])):
            self.assertEqual(self.cycle(series)[1][0]["reason"], "recurring_schedule_unresolved")

    def test_cancelled_session_and_recurrence_give_no_peer_tag(self):
        roster = companies.company_index({"companies":[{"name":"Example Chips","relationship":"peer"}]})
        for extra in ({"superEvent":"Conference"}, {"eventStatus":"https://schema.org/EventCancelled"},
                      {"eventSchedule":{"repeatFrequency":"P1M"}}):
            event = dict(ITEM, sponsor={"@type":"Organization","name":"Example Chips"}, **extra)
            html = '<script type="application/ld+json">' + json.dumps(event) + '</script>'
            found, _, _ = companies.extract_matches(html, SITE, EVENT, roster, STAMP)
            self.assertEqual(found, [])

    def test_third_party_cannot_supply_missing_corroboration_in_either_order(self):
        second = dict(SOURCE, id="two", url="https://secondary.example/")
        run = dict(RUN,sourceCount=2,sources=RUN["sources"]+[dict(RUN["sources"][0],id="two",url=second["url"])])
        changed = dict(ITEM,endDate="2027-01-10")
        own, external = normalize(changed), dict(normalize(changed,second), extractionMethod="ical")
        for items in ((own,external),(external,own)):
            result, decisions = self.cycle(*items, sources=(SOURCE,second),run=run)
            self.assertEqual(result,[EVENT])
            self.assertEqual({x["reason"] for x in decisions},{"different_publisher","date_change_needs_corroboration"})

    def test_same_source_id_different_url_and_partial_run_cannot_publish(self):
        for run in (dict(RUN, state="collecting_companies"),
                    dict(RUN, sources=[dict(RUN["sources"][0], url=SITE+"other")])):
            with self.assertRaises(ValueError):
                self.cycle(normalize(ITEM),run=run)

    def test_url_migration_requires_exact_reviewed_edition_and_successful_destination(self):
        new = "https://new.example/expo"
        src = dict(SOURCE, url=new, replacesUrl=SITE, eventId=EVENT["id"], reviewedAt="2026-12-30")
        stat = dict(RUN["sources"][0], url=new, httpStatus=200, resolvedUrl=new, status="manual_review")
        def run(s=src, result=stat):
            return self.cycle(sources=(s,), run=dict(RUN, sources=[result]))[0][0]
        self.assertEqual(run(), dict(EVENT, sourceUrl=new))
        self.assertEqual(run(result=dict(stat, httpStatus=503)), EVENT)
        self.assertEqual(run(result=dict(stat, resolvedUrl=new + "/login")), EVENT)
        self.assertEqual(run(s=dict(src, replacesUrl=SITE+"different")), EVENT)
        with self.assertRaises(ValueError):
            run(s=dict(src, nameEn="Another edition"))

    def test_no_false_refresh_on_total_outage(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            for name in ("sources.json","exhibition-source.zip"):
                shutil.copy2(refresh.ROOT/name,folder/name)
            run = dict(RUN, sources=[dict(RUN["sources"][0],status="error")])
            (folder/"collection-status.json").write_text(json.dumps(run))
            (folder/"review-queue.json").write_text(json.dumps({"updatedAt":STAMP,"candidates":[]}))
            with self.assertRaisesRegex(ValueError,"No official source"):
                refresh.build(folder,folder,date(2026,12,30))
            self.assertFalse((folder/"index.html").exists())

    def test_network_outage_counts_hosts_not_urls_or_individual_http_errors(self):
        good = RUN["sources"][0]
        bad = dict(good,status="error",failureKind="transport",url="https://down.example/")
        second = dict(bad,url="https://unreachable.example/")
        refresh.check_availability([good, bad, dict(bad,url=bad["url"]+"calendar")])
        refresh.check_availability([good, bad, dict(second,failureKind="http",httpStatus=500)])
        with self.assertRaisesRegex(ValueError,"Transport failed for 2/3"):
            refresh.check_availability([good, bad, second])

    def test_incomplete_run_and_stale_queue_are_rejected_before_writes(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            for name in ("sources.json","exhibition-source.zip","company-watchlist.json"):
                shutil.copy2(refresh.ROOT/name,folder/name)
            for run, timestamp, error in ((dict(RUN,completedAt=""),STAMP,"completion"),
                                         (RUN,"2026-01-01T00:00:00Z","different collection"),
                                         (RUN,STAMP,"Company scan")):
                (folder/"collection-status.json").write_text(json.dumps(run))
                (folder/"review-queue.json").write_text(json.dumps({"updatedAt":timestamp,"candidates":[]}))
                with self.assertRaisesRegex(ValueError,error):
                    refresh.build(folder,folder,date(2026,12,30))
                self.assertFalse((folder/"index.html").exists())
            (folder/"company-evidence.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "Company scan"):
                refresh.build(folder,folder,date(2026,12,30))


class BriefTests(unittest.TestCase):
    def test_current_conflicts_survive_incremental_filter_and_finished_items_are_last(self):
        items = [dict(normalize(ITEM),id="active"),
                 dict(normalize(ITEM),id="past",startDate="2026-06-01",endDate="2026-06-03")]
        decisions = [dict(candidateId=i["id"],action="pending",reason="conflicting_or_ambiguous_edition") for i in items]
        data = review_brief.brief(dict(RUN,eventPhaseEndedAt="2026-12-30T02:01:45Z"), {"candidates":items},
            dict(lastRunAt=STAMP,decisions=decisions,counts={"pending":2}), {}, END)
        self.assertEqual(data["elapsedSeconds"], {"calendar":45,"directories":15})
        self.assertEqual(data["priorities"], {"checkFirst":1,"outside":1})
        filtered = review_brief.slice_brief(data,12,0,{0,1})
        self.assertEqual(filtered["groups"], [])
        self.assertEqual(filtered["openUrgentRefs"], [0])

    def test_tag_changes_ignore_rechecks_and_expired_events(self):
        tag = dict(companyId="peer", name="Example", role="sponsor")
        old = [dict(id="first",companyMatches=[tag]),dict(id="closed",companyMatches=[tag])]
        current = [dict(id="first",companyMatches=[dict(tag, checkedAt=STAMP)]),
                   dict(id="new",companyMatches=[dict(tag, role="exhibitor")])]
        self.assertEqual(review_brief.role_changes(old,current), [["added","new","Example","exhibitor"]])
        self.assertEqual(review_brief.role_changes(old,[dict(id="first")]), [["removed","first","Example","sponsor"]])

    def test_full_traceability_without_copying_raw_descriptions(self):
        candidates = [dict(normalize(ITEM),id=str(i),description="PRIVATE_PAYLOAD") for i in range(5)]
        candidates[2].update(startDate="2028-01-01",endDate="2028-01-02")
        candidates[3].update(country="",startDate="",endDate="")
        candidates[4].update(city="Berlin")
        rows = [dict(candidateId=c["id"],action="pending",reason="possible_duplicate") for c in candidates]
        rows[4]["reason"] = "date_change_needs_corroboration"
        data = review_brief.brief(RUN, {"candidates": candidates},
            dict(lastRunAt=STAMP,decisions=rows,counts={"pending":5}),{},END)
        self.assertEqual([r["refs"] for r in data["groups"]], [[4],[0,1],[3],[2]])
        self.assertNotIn("PRIVATE_PAYLOAD",json.dumps(data))
        sample = review_brief.slice_brief(data,1,0,{0,1})
        self.assertEqual((sample["remaining"],sample["unchangedGroups"]), (2,1))
        self.assertEqual(review_brief.slice_brief(data,2,2)["groups"],data["groups"][2:])
        with self.assertRaises(ValueError):
            review_brief.brief(RUN,{"updatedAt":"mismatch"},dict(lastRunAt=STAMP),{},END)


if __name__ == "__main__":
    unittest.main()
