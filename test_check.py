"""Tests ohne Netzwerk. Die Beispiel-Listen sind dem echten Aufbau nachgebaut,
enthalten aber nur erfundene Startnummern, Namen und Kennungen."""

import copy
import datetime as dt
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import check  # noqa: E402

HEAD = (
    "<!DOCTYPE html>\r\n<html>\r\n<head>\r\n"
    '<meta http-equiv="Content-Type" content="text/html; charset=utf-8">\r\n'
    "<title>A_Startplatzbörse|B_Zu verkaufende Startplätze</title>\r\n"
    '<style type="text/css">\r\n.record { font-family: Roboto; font-size: 12pt;  }\r\n'
    ".group2 { font-family: Roboto; font-size: 12pt; font-weight: bold;  }\r\n</style>\r\n"
    "</head>\r\n<body>\r\n"
    '<table cellspacing="0" cellpadding="2">\r\n'
)
COLHEAD = (
    '<tr class="columnhead"><td class="colhead colhead1">Wettbewerb</td>'
    '<td class="colhead colhead2">Startnummer</td><td class="colhead colhead3">Vorname</td>'
    '<td class="colhead colhead4">Link</td><td class="colhead colhead5">Einstellungsdatum</td></tr>\r\n'
)
FOOT = "</table>\r\n</body>\r\n</html>\r\n"
BUY = "https://generali-koeln-marathon.de/anmeldung/?regname=Startplatzboerse%7C1_Kaufformular&URLID="


def group(name):
    return (
        '<tr><td class="group2" colspan="5" style="color:#FFFFFF;background-color:#c1230f;">'
        "%s</td></tr>\r\n" % name
    )


def record(comp, bib, name, urlid, date, odd=True, href=None):
    link = href if href is not None else BUY + urlid
    return (
        '<tr class="record %s"><td class="col1">%s</td><td class="col2">%s</td><td class="col3">%s</td>'
        '<td><a class="col4" href="%s">&gt; Kaufen</a></td><td class="col5">%s</td></tr>\r\n'
        % ("odd" if odd else "even", comp, bib, name, link, date)
    )


def urlid(number):
    return ("%032X" % (0xA1B2C3D4E5F60718293A4B5C6D7E8F90 + number))[-32:]


def marathon_rows(count=13):
    rows = ""
    for index in range(count):
        rows += record("Marathon", 1000 + index, "Person%d" % index, urlid(index), "0%d.12.2026" % (1 + index % 6), index % 2 == 0)
    return rows


def page(*parts):
    return HEAD + COLHEAD + "".join(parts) + FOOT


BASE = page(group("Generali Köln Marathon"), marathon_rows())
HM_ID = urlid(500)
WITH_HM = page(
    group("Generali Köln Marathon"),
    marathon_rows(),
    group("Generali Köln Halbmarathon"),
    record("Halbmarathon", 20123, "Person99", HM_ID, "07.12.2026"),
)


class FakeIO:
    def __init__(self, push_ok=True, issue_ok=True, configured=True):
        self.push_ok = push_ok
        self.issue_ok = issue_ok
        self.push_configured = configured
        self.owner = "tester"
        self.last_detail = "fake"
        self.pushes = []
        self.issues = []
        self.closed = []
        self.enabled = 0
        self.disabled = 0

    def push(self, title, message, priority=3, tags=None, click=None, actions=None):
        self.pushes.append({"title": title, "message": message, "priority": priority, "click": click, "actions": actions or []})
        return self.push_ok and self.push_configured

    def issue_create(self, title, body):
        if not self.issue_ok:
            return None
        self.issues.append({"title": title, "body": body})
        return len(self.issues)

    def issue_close(self, number, comment):
        self.closed.append(number)
        return True

    def workflow_enable(self):
        self.enabled += 1
        return True

    def workflow_disable(self):
        self.disabled += 1
        return True


def at(day, hour, minute=0, month=12, year=2026):
    return dt.datetime(year, month, day, hour, minute, tzinfo=dt.timezone.utc)


def fetcher(text):
    return lambda: text


def failing(reason="HTTP 503"):
    def _raise():
        raise check.FetchError(reason)

    return _raise


class EvaluateTests(unittest.TestCase):
    def test_live_structure_without_half_marathon(self):
        ev = check.evaluate(BASE)
        self.assertTrue(ev["valid"])
        self.assertEqual(ev["marathon"], 13)
        self.assertEqual(ev["hm"], [])
        self.assertEqual(ev["other"], [])
        self.assertFalse(ev["hint"])

    def test_half_marathon_section(self):
        ev = check.evaluate(WITH_HM)
        self.assertTrue(ev["valid"])
        self.assertEqual(ev["marathon"], 13)
        self.assertEqual(len(ev["hm"]), 1)
        item = ev["hm"][0]
        self.assertEqual(item["key"], HM_ID)
        self.assertEqual(item["bib"], "20123")
        self.assertEqual(item["date"], "07.12.2026")
        self.assertEqual(item["url"], BUY + HM_ID)
        self.assertEqual(item["section"], "Generali Köln Halbmarathon")

    def test_half_marathon_only_in_competition_column(self):
        ev = check.evaluate(page(group("Generali Köln Marathon"), marathon_rows(3), record("Halbmarathon", 7, "X", urlid(7), "08.12.2026")))
        self.assertEqual(len(ev["hm"]), 1)
        self.assertEqual(ev["marathon"], 3)

    def test_section_says_half_but_competition_says_marathon(self):
        ev = check.evaluate(page(group("Generali Köln Halbmarathon"), record("Marathon", 7, "X", urlid(7), "08.12.2026")))
        self.assertEqual(len(ev["hm"]), 1)

    def test_english_and_other_spellings(self):
        for label in ("Half Marathon", "HALF-MARATHON", "Halb-Marathon", "HM", "21,1 km", "21.0975 km", "21 km", "21k"):
            ev = check.evaluate(page(group("Lauf"), record(label, 7, "X", urlid(7), "08.12.2026")))
            self.assertEqual(len(ev["hm"]), 1, label)

    def test_first_name_never_triggers(self):
        ev = check.evaluate(page(group("Generali Köln Marathon"), record("Marathon", 7, "Halbert", urlid(7), "08.12.2026"), record("Marathon", 8, "Halfdan", urlid(8), "08.12.2026")))
        self.assertEqual(ev["hm"], [])
        self.assertFalse(ev["hint"])
        self.assertEqual(ev["marathon"], 2)

    def test_bib_numbers_never_trigger(self):
        ev = check.evaluate(page(group("Generali Köln Marathon"), record("Marathon", 2110, "X", urlid(1), "21.12.2026"), record("Marathon", 211, "Y", urlid(2), "21.1.2027")))
        self.assertEqual(ev["hm"], [])
        self.assertEqual(ev["marathon"], 2)

    def test_empty_list_is_valid(self):
        ev = check.evaluate(page())
        self.assertTrue(ev["valid"])
        self.assertEqual(ev["marathon"], 0)
        self.assertEqual(ev["hm"], [])

    def test_garbage_is_invalid(self):
        for text in ("", "Not found", "<html><body><h1>503 Service Unavailable</h1></body></html>", '{"error":"invalid key"}'):
            ev = check.evaluate(text)
            self.assertFalse(ev["valid"], text)
            self.assertFalse(ev["hint"], text)

    def test_error_page_words_do_not_trigger_hint(self):
        ev = check.evaluate("<html><body>Bitte innerhalb weniger Minuten erneut versuchen, on behalf of us.</body></html>")
        self.assertFalse(ev["valid"])
        self.assertFalse(ev["hint"])

    def test_unreadable_page_mentioning_half_marathon_gives_hint(self):
        ev = check.evaluate("<html><body><p>Generali Köln Halbmarathon: 1 Platz</p></body></html>")
        self.assertFalse(ev["valid"])
        self.assertTrue(ev["hint"])

    def test_half_marathon_heading_without_rows_gives_hint(self):
        ev = check.evaluate(page(group("Generali Köln Marathon"), marathon_rows(2), group("Generali Köln Halbmarathon")))
        self.assertTrue(ev["valid"])
        self.assertEqual(ev["hm"], [])
        self.assertTrue(ev["hint"])

    def test_unknown_section_is_reported_and_relay_counts_as_marathon(self):
        ev = check.evaluate(page(group("Generali Köln Staffel"), record("Staffel", 7, "X", urlid(7), "08.12.2026"), group("Staffelmarathon"), record("Staffelmarathon", 8, "Y", urlid(8), "08.12.2026")))
        self.assertEqual(ev["hm"], [])
        self.assertEqual(ev["other"], ["Generali Köln Staffel / Staffel"])
        self.assertEqual(ev["marathon"], 1)

    def test_foreign_links_are_not_passed_on(self):
        for href in ("https://evil.example/kaufen?URLID=AAAAAAAAAAAAAAAA", "http://generali-koeln-marathon.de/x?URLID=AAAAAAAAAAAAAAAA", "javascript:alert(1)", "https://generali-koeln-marathon.de.evil.example/?URLID=AAAAAAAAAAAAAAAA"):
            ev = check.evaluate(page(group("Generali Köln Halbmarathon"), record("Halbmarathon", 7, "X", "", "08.12.2026", href=href)))
            self.assertEqual(len(ev["hm"]), 1, href)
            self.assertIsNone(ev["hm"][0]["url"], href)

    def test_repeated_header_rows_are_ignored(self):
        text = HEAD + COLHEAD + group("Generali Köln Marathon") + marathon_rows(2) + "</table><table>" + COLHEAD + group("Generali Köln Halbmarathon") + record("Halbmarathon", 5, "X", HM_ID, "09.12.2026") + FOOT
        ev = check.evaluate(text)
        self.assertEqual(ev["marathon"], 2)
        self.assertEqual(len(ev["hm"]), 1)
        self.assertEqual(ev["other"], [])

    def test_foreign_text_is_cleaned(self):
        ev = check.evaluate(page(group("Generali Köln Halbmarathon"), record("Halbmarathon", "12\x07345" + "9" * 40, "X", HM_ID, "09.12.2026\x1b[31m" + "x" * 80)))
        item = ev["hm"][0]
        self.assertLessEqual(len(item["bib"]), 12)
        self.assertLessEqual(len(item["date"]), 20)
        self.assertTrue(all(ch.isprintable() for ch in item["bib"] + item["date"]))

    def test_header_in_other_order(self):
        text = HEAD + "<tr><td>Startnummer</td><td>Wettbewerb</td><td>Vorname</td><td>Einstellungsdatum</td><td>Link</td></tr>" + group("Generali Köln Halbmarathon") + '<tr><td>77</td><td>Halbmarathon</td><td>X</td><td>09.12.2026</td><td><a href="%s">Kaufen</a></td></tr>' % (BUY + HM_ID) + FOOT
        ev = check.evaluate(text)
        self.assertEqual(len(ev["hm"]), 1)
        self.assertEqual(ev["hm"][0]["bib"], "77")
        self.assertEqual(ev["hm"][0]["date"], "09.12.2026")
        self.assertEqual(ev["hm"][0]["url"], BUY + HM_ID)


class FlowTests(unittest.TestCase):
    def run_cycle(self, state, now, text=None, io=None, mode="normal", fail=None, fresh=False):
        io = io or FakeIO()
        if not fresh:
            state.setdefault("setup_done", True)
        source = failing(fail) if fail else fetcher(text if text is not None else BASE)
        lines = check.cycle(state, now, io, mode, fetcher=source)
        return io, lines

    def test_quiet_when_nothing_is_offered(self):
        state = {}
        io, lines = self.run_cycle(state, at(7, 10))
        self.assertEqual(io.pushes, [])
        self.assertEqual(io.issues, [])
        self.assertEqual(io.enabled, 1)
        self.assertEqual(state["heartbeat"]["marathon"], 13)
        self.assertEqual(state["heartbeat"]["halbmarathon"], 0)
        self.assertIn("13 Marathon, 0 Halbmarathon", lines[0])

    def test_state_is_stable_between_quiet_runs_on_the_same_day(self):
        state = {}
        self.run_cycle(state, at(7, 10))
        snapshot = json.dumps(state, sort_keys=True)
        io, _ = self.run_cycle(state, at(7, 10, 5))
        self.assertEqual(json.dumps(state, sort_keys=True), snapshot)
        self.assertEqual(io.pushes, [])
        self.assertEqual(io.enabled, 0)
        io, _ = self.run_cycle(state, at(8, 10))  # naechster Tag: neues Lebenszeichen
        self.assertNotEqual(json.dumps(state, sort_keys=True), snapshot)
        self.assertEqual(io.enabled, 1)
        self.assertEqual(io.pushes, [])

    def test_new_offer_alerts_once_then_reminds_then_reports_gone(self):
        state = {}
        self.run_cycle(state, at(7, 10))
        io, _ = self.run_cycle(state, at(7, 10, 5), WITH_HM)
        self.assertEqual(len(io.pushes), 1)
        alert = io.pushes[0]
        self.assertEqual(alert["priority"], 5)
        self.assertEqual(alert["title"], "Halbmarathon-Startplatz frei!")
        self.assertEqual(alert["click"], BUY + HM_ID)
        self.assertIn("Startnummer 20123", alert["message"])
        self.assertIn("eingestellt am 07.12.2026", alert["message"])
        self.assertEqual([a["label"] for a in alert["actions"]], ["Kaufen", "Börse öffnen"])
        self.assertEqual(len(io.issues), 1)
        self.assertIn("@tester", io.issues[0]["body"])
        self.assertIn(BUY + HM_ID, io.issues[0]["body"])
        self.assertNotIn("Person99", json.dumps(state))

        io, _ = self.run_cycle(state, at(7, 10, 10), WITH_HM)  # 5 Minuten spaeter: Ruhe
        self.assertEqual(io.pushes, [])
        self.assertEqual(io.issues, [])
        io, _ = self.run_cycle(state, at(7, 10, 30), WITH_HM)  # 25 Minuten: noch Ruhe
        self.assertEqual(io.pushes, [])

        io, _ = self.run_cycle(state, at(7, 10, 36), WITH_HM)  # 31 Minuten: Erinnerung
        self.assertEqual(len(io.pushes), 1)
        self.assertEqual(io.pushes[0]["priority"], 4)
        self.assertIn("noch verfügbar", io.pushes[0]["title"])
        self.assertEqual(io.issues, [])

        io, _ = self.run_cycle(state, at(7, 10, 41))  # nicht mehr gelistet
        self.assertEqual(len(io.pushes), 1)
        self.assertEqual(io.pushes[0]["priority"], 2)
        self.assertIn("nicht mehr gelistet", io.pushes[0]["title"])
        self.assertEqual(io.closed, [1])
        self.assertEqual(state["hm"], {})

        io, _ = self.run_cycle(state, at(7, 11), WITH_HM)  # taucht wieder auf: neuer Alarm
        self.assertEqual(io.pushes[0]["priority"], 5)

    def test_failed_push_is_retried_and_issue_is_not_duplicated(self):
        state = {}
        io, _ = self.run_cycle(state, at(7, 10), WITH_HM, FakeIO(push_ok=False))
        self.assertEqual(len(io.pushes), 1)
        self.assertEqual(len(io.issues), 1)
        self.assertNotIn("pushed", state["hm"][HM_ID])
        io, _ = self.run_cycle(state, at(7, 10, 5), WITH_HM, FakeIO(push_ok=True))
        self.assertEqual(len(io.pushes), 1)
        self.assertEqual(io.pushes[0]["priority"], 5)
        self.assertEqual(io.issues, [])
        self.assertIn("pushed", state["hm"][HM_ID])

    def test_issue_is_retried_at_most_three_times(self):
        state = {}
        for minute in (0, 5, 10, 15, 20):
            io, _ = self.run_cycle(state, at(7, 10, minute), WITH_HM, FakeIO(issue_ok=False))
        self.assertEqual(state["hm"][HM_ID]["issue_tries"], 3)

    def test_without_push_channel_the_issue_still_goes_out(self):
        state = {}
        io, _ = self.run_cycle(state, at(7, 10), WITH_HM, FakeIO(configured=False))
        self.assertEqual(len(io.issues), 1)
        self.assertFalse(state["heartbeat"]["push"])
        io, _ = self.run_cycle(state, at(7, 10, 5), WITH_HM, FakeIO(configured=True))  # Kanal kommt dazu
        self.assertEqual(io.pushes[0]["priority"], 5)
        self.assertTrue(state["heartbeat"]["push"])

    def test_two_offers_in_one_alert(self):
        second = urlid(501)
        text = page(group("Generali Köln Halbmarathon"), record("Halbmarathon", 1, "A", HM_ID, "07.12.2026"), record("Halbmarathon", 2, "B", second, "07.12.2026", False))
        state = {}
        io, _ = self.run_cycle(state, at(7, 10), text)
        self.assertEqual(len(io.pushes), 1)
        self.assertIn("2 Halbmarathon-Startplätze", io.pushes[0]["message"])
        self.assertEqual([a["label"] for a in io.pushes[0]["actions"]], ["Kaufen Nr. 1", "Kaufen Nr. 2", "Börse öffnen"])
        self.assertEqual(len(io.issues), 1)
        self.assertEqual(sorted(state["hm"]), sorted([HM_ID, second]))

    def test_short_outage_stays_silent(self):
        state = {}
        self.run_cycle(state, at(7, 10))
        io, lines = self.run_cycle(state, at(7, 10, 5), fail="HTTP 503")
        self.assertEqual(io.pushes, [])
        self.assertIn("fail_since", state)
        self.assertIn("HTTP 503", lines[0])
        io, _ = self.run_cycle(state, at(7, 10, 10))
        self.assertEqual(io.pushes, [])
        self.assertNotIn("fail_since", state)

    def test_long_outage_alerts_once_repeats_daily_and_reports_recovery(self):
        state = {}
        io, _ = self.run_cycle(state, at(7, 10), fail="HTTP 503")
        self.assertEqual(io.pushes, [])
        io, _ = self.run_cycle(state, at(7, 10, 40), fail="HTTP 503")
        self.assertEqual(io.pushes, [])
        io, _ = self.run_cycle(state, at(7, 10, 46), fail="HTTP 503")
        self.assertEqual(len(io.pushes), 1)
        self.assertEqual(io.pushes[0]["priority"], 3)
        self.assertIn("gestört", io.pushes[0]["title"])
        self.assertEqual(len(io.issues), 1)
        io, _ = self.run_cycle(state, at(7, 12), fail="HTTP 503")
        self.assertEqual(io.pushes, [])
        io, _ = self.run_cycle(state, at(8, 10, 50), fail="HTTP 503")
        self.assertEqual(len(io.pushes), 1)
        self.assertEqual(io.issues, [])
        io, _ = self.run_cycle(state, at(8, 11))
        self.assertEqual(len(io.pushes), 1)
        self.assertIn("läuft wieder", io.pushes[0]["title"])
        self.assertEqual(io.closed, [1])
        for key in ("fail_since", "fail_reason", "fail_alerted_at", "fail_issue"):
            self.assertNotIn(key, state)

    def test_changed_format_counts_as_outage(self):
        state = {}
        self.run_cycle(state, at(7, 10), "<html><body>Wartung</body></html>")
        io, _ = self.run_cycle(state, at(7, 11), "<html><body>Wartung</body></html>")
        self.assertEqual(len(io.pushes), 1)
        self.assertIn("unerwartetes Format", io.pushes[0]["message"])

    def test_hint_alert_is_rate_limited(self):
        text = page(group("Generali Köln Marathon"), marathon_rows(2), group("Generali Köln Halbmarathon"))
        state = {}
        io, _ = self.run_cycle(state, at(7, 10), text)
        self.assertEqual(len(io.pushes), 1)
        self.assertEqual(io.pushes[0]["priority"], 5)
        self.assertIn("Möglicher", io.pushes[0]["title"])
        io, _ = self.run_cycle(state, at(7, 10, 5), text)
        self.assertEqual(io.pushes, [])
        io, _ = self.run_cycle(state, at(7, 10, 31), text)
        self.assertEqual(len(io.pushes), 1)
        io, _ = self.run_cycle(state, at(7, 10, 36))
        self.assertNotIn("hint_last_push", state)

    def test_unknown_section_is_reported_once(self):
        text = page(group("Generali Köln Staffel"), record("Staffel", 7, "X", urlid(7), "08.12.2026"))
        state = {}
        io, _ = self.run_cycle(state, at(7, 10), text)
        self.assertEqual(len(io.pushes), 1)
        self.assertEqual(io.pushes[0]["priority"], 4)
        io, _ = self.run_cycle(state, at(7, 10, 5), text)
        self.assertEqual(io.pushes, [])

    def test_test_mode_and_probe_alarm_do_not_touch_real_offers(self):
        state = {}
        io, lines = self.run_cycle(state, at(7, 10), mode="test")
        self.assertEqual(len(io.pushes), 1)
        self.assertEqual(io.pushes[0]["priority"], 3)
        self.assertIn("13 Marathon-Startplätze, kein Halbmarathon-Startplatz", io.pushes[0]["message"])
        self.assertTrue(state["last_test"]["push_ok"])
        io, _ = self.run_cycle(state, at(7, 10, 5), mode="probealarm")
        self.assertEqual(len(io.pushes), 1)
        self.assertEqual(io.pushes[0]["priority"], 5)
        self.assertTrue(io.pushes[0]["title"].startswith("PROBEALARM"))
        self.assertEqual(io.pushes[0]["click"], check.BOERSE_URL)
        self.assertEqual(state["hm"], {})
        self.assertEqual(io.issues, [])

    def test_first_run_with_push_channel_sends_test_and_probe_alarm_once(self):
        state = {}
        io, lines = self.run_cycle(state, at(7, 10), fresh=True)
        self.assertEqual([p["priority"] for p in io.pushes], [3, 5])
        self.assertTrue(io.pushes[0]["title"].startswith("Test:"))
        self.assertTrue(io.pushes[1]["title"].startswith("PROBEALARM"))
        self.assertTrue(state["setup_done"])
        self.assertEqual(state["last_test"]["mode"], "setup")
        self.assertTrue(state["last_test"]["push_ok"])
        self.assertEqual(state["hm"], {})
        io, _ = self.run_cycle(state, at(7, 10, 5), fresh=True)
        self.assertEqual(io.pushes, [])

    def test_first_run_waits_for_the_push_channel_and_retries_after_errors(self):
        state = {}
        io, _ = self.run_cycle(state, at(7, 10), io=FakeIO(configured=False), fresh=True)
        self.assertEqual(io.pushes, [])
        self.assertNotIn("setup_done", state)
        self.assertNotIn("last_test", state)
        io, _ = self.run_cycle(state, at(7, 10, 5), io=FakeIO(push_ok=False), fresh=True)
        self.assertEqual(len(io.pushes), 2)
        self.assertNotIn("setup_done", state)
        self.assertFalse(state["last_test"]["push_ok"])
        io, _ = self.run_cycle(state, at(7, 10, 10), fresh=True)
        self.assertEqual(len(io.pushes), 2)
        self.assertTrue(state["setup_done"])

    def test_after_closing_date_it_says_goodbye_once_and_switches_off(self):
        state = {}
        io, lines = self.run_cycle(state, at(31, 21, 0, month=8, year=2027))  # 31.08. 23:00 Ortszeit
        self.assertEqual(io.disabled, 0)
        io, lines = self.run_cycle(state, at(31, 22, 30, month=8, year=2027))  # 01.09. 00:30 Ortszeit
        self.assertEqual(io.disabled, 1)
        self.assertEqual(len(io.pushes), 1)
        self.assertIn("geschlossen", io.pushes[0]["title"])
        io, _ = self.run_cycle(state, at(1, 9, 0, month=9, year=2027))
        self.assertEqual(io.pushes, [])
        self.assertEqual(io.disabled, 1)


class ModeTests(unittest.TestCase):
    def setUp(self):
        self.old = dict(os.environ)
        self.cwd = os.getcwd()
        import tempfile

        self.tmp = tempfile.mkdtemp()
        os.chdir(self.tmp)

    def tearDown(self):
        os.chdir(self.cwd)
        os.environ.clear()
        os.environ.update(self.old)

    def test_schedule_is_always_normal(self):
        os.environ["EVENT_NAME"] = "schedule"
        with open(check.TRIGGER_FILE, "w") as handle:
            handle.write("probealarm 1")
        self.assertEqual(check.decide_mode({}), "normal")

    def test_trigger_file_fires_only_once_per_content(self):
        os.environ["EVENT_NAME"] = "push"
        with open(check.TRIGGER_FILE, "w") as handle:
            handle.write("test 1\n")
        state = {}
        self.assertEqual(check.decide_mode(state), "test")
        self.assertEqual(check.decide_mode(state), "normal")
        with open(check.TRIGGER_FILE, "w") as handle:
            handle.write("probealarm 2\n")
        self.assertEqual(check.decide_mode(state), "probealarm")
        with open(check.TRIGGER_FILE, "w") as handle:
            handle.write("init\n")
        self.assertEqual(check.decide_mode(state), "normal")

    def test_manual_start_uses_the_chosen_mode(self):
        os.environ["EVENT_NAME"] = "workflow_dispatch"
        os.environ["INPUT_MODE"] = "probealarm"
        self.assertEqual(check.decide_mode({}), "probealarm")
        os.environ["INPUT_MODE"] = "quatsch"
        self.assertEqual(check.decide_mode({}), "test")

    def test_topic_validation(self):
        os.environ["NTFY_TOPIC"] = "  gutes-Topic_123\n"
        self.assertTrue(check.RealIO().push_configured)
        os.environ["NTFY_TOPIC"] = "https://ntfy.sh/kaputt"
        self.assertFalse(check.RealIO().push_configured)
        os.environ.pop("NTFY_TOPIC")
        self.assertFalse(check.RealIO().push_configured)


if __name__ == "__main__":
    unittest.main()
