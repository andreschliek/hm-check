#!/usr/bin/env python3
"""Halbmarathon-Check fuer die Startplatzboerse des Generali Koeln Marathon 2027.

Liest alle paar Minuten die oeffentliche Liste der Startplatzboerse und meldet,
sobald dort ein Halbmarathon-Startplatz angeboten wird.

Das Skript liest nur: Es kauft nichts, fuellt kein Formular aus und ruft keine
Kaufen-Links auf. Die Links aus der Liste werden lediglich in die Meldung
uebernommen, damit man sie selbst antippen kann.
"""

import datetime as dt
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from html.parser import HTMLParser

try:
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo("Europe/Berlin")
except Exception:  # pragma: no cover - Ausweichloesung ohne Zeitzonendaten
    TZ = dt.timezone(dt.timedelta(hours=1))

LIST_URL = "https://api.raceresult.com/432369/ZKOV3WVRYDVFME3QXBZ12BSB66PMDOXO"
BOERSE_URL = "https://generali-koeln-marathon.de/startplatzboerse/"
LAST_DAY = dt.date(2027, 8, 31)  # Die Boerse ist bis einschliesslich 31.08.2027 offen
REMINDER_MIN = 30  # Erinnerung, solange ein Platz gelistet bleibt
FAIL_ALERT_MIN = 45  # Stoerung erst melden, wenn sie so lange anhaelt
FAIL_REPEAT_HOURS = 24  # danach hoechstens einmal pro Tag erinnern
STATE_FILE = "state.json"
TRIGGER_FILE = "trigger.txt"
WORKFLOW_FILE = "check.yml"
NTFY_URL = "https://ntfy.sh/"
ALLOWED_LINK_HOSTS = ("generali-koeln-marathon.de", "raceresult.com")

# Treffer in den Spalten "Wettbewerb" und in Bereichs-Ueberschriften.
HM_RE = re.compile(r"halb|half|\bHM\b|21[.,]1|21[.,]0975|\b21\s?k", re.IGNORECASE)
# Strenger fuer unlesbare Seiten ("innerhalb", "behalf" duerfen nicht ausloesen).
HINT_STRICT_RE = re.compile(r"halb[\s-]?marathon|half[\s-]?marathon", re.IGNORECASE)

USER_AGENTS = (
    "Mozilla/5.0 (compatible; hm-check/1.0; private Verfuegbarkeitspruefung)",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36",
)


class FetchError(Exception):
    pass


# --------------------------------------------------------------------------
# Liste lesen und auswerten
# --------------------------------------------------------------------------


class _TableParser(HTMLParser):
    """Sammelt alle Tabellenzeilen samt Zelltext und erstem Link je Zelle."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self._row = None
        self._cell = None

    def _close_cell(self):
        if self._cell is not None and self._row is not None:
            self._cell["text"] = " ".join(self._cell["text"].split())
            self._row.append(self._cell)
        self._cell = None

    def _close_row(self):
        self._close_cell()
        if self._row is not None:
            self.rows.append(self._row)
        self._row = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._close_row()
            self._row = []
        elif tag in ("td", "th"):
            if self._row is None:
                self._row = []
            self._close_cell()
            self._cell = {"text": "", "href": None}
        elif tag == "a" and self._cell is not None:
            href = dict(attrs).get("href")
            if href and not self._cell["href"]:
                self._cell["href"] = href

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self._close_cell()
        elif tag in ("tr", "table"):
            self._close_row()

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["text"] += data

    def close(self):
        super().close()
        self._close_row()


def _is_comp_header(text):
    return "wettbewerb" in text or "competition" in text or "contest" in text


def _is_header_row(row):
    return len(row) >= 3 and any(_is_comp_header(cell["text"].lower()) for cell in row)


def _clean(text, limit=60):
    """Fremde Texte aus der Liste entschaerfen: keine Steuerzeichen, begrenzte Laenge."""
    text = "".join(ch for ch in (text or "") if ch.isprintable())
    return " ".join(text.split())[:limit]


def _safe_link(href):
    """Nur https-Links des Veranstalters bzw. von RaceResult weiterreichen."""
    if not href:
        return None
    match = re.match(r"https://([^/?#:]+)(?::\d+)?(?:[/?#]|$)", href.strip(), re.IGNORECASE)
    if not match:
        return None
    host = match.group(1).lower()
    for allowed in ALLOWED_LINK_HOSTS:
        if host == allowed or host.endswith("." + allowed):
            return href.strip()
    return None


def classify(comp, section):
    """'hm', 'marathon' oder 'other' fuer eine Zeile der Liste."""
    if HM_RE.search(comp or "") or HM_RE.search(section or ""):
        return "hm"
    if re.search(r"marathon", "%s %s" % (comp or "", section or ""), re.IGNORECASE):
        return "marathon"
    return "other"


def evaluate(html_text):
    """Wertet den HTML-Text der Liste aus.

    Rueckgabe: dict mit valid, reason, marathon, hm (Liste), other (Liste von
    Bezeichnungen) und hint (True, wenn etwas nach Halbmarathon aussieht, aber
    keine Zeile sauber gelesen werden konnte).
    """
    text = html_text or ""
    parser = _TableParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception as exc:  # pragma: no cover - HTMLParser ist sehr tolerant
        return {
            "valid": False,
            "reason": "Liste nicht lesbar (%s)" % type(exc).__name__,
            "marathon": 0,
            "hm": [],
            "other": [],
            "hint": bool(HINT_STRICT_RE.search(text)),
        }

    rows = [row for row in parser.rows if row]
    cols = {"comp": 0, "bib": 1, "name": 2, "link": 3, "date": 4}
    header_idx = None
    for idx, row in enumerate(rows):
        if _is_header_row(row):
            header_idx = idx
            for pos, label in enumerate(cell["text"].lower() for cell in row):
                if _is_comp_header(label):
                    cols["comp"] = pos
                elif "startnummer" in label or "bib" in label:
                    cols["bib"] = pos
                elif "vorname" in label or "first" in label:
                    cols["name"] = pos
                elif "link" in label:
                    cols["link"] = pos
                elif "datum" in label or "date" in label:
                    cols["date"] = pos
            break

    section = ""
    sections = []
    listings = []
    for idx, row in enumerate(rows):
        if idx == header_idx or _is_header_row(row):
            continue
        if len(row) == 1:
            section = _clean(row[0]["text"], 80)
            if section:
                sections.append(section)
            continue
        if len(row) < 3:
            continue

        def cell_text(name, row=row):
            pos = cols[name]
            return row[pos]["text"] if pos < len(row) else ""

        comp = _clean(cell_text("comp"))
        bib = _clean(cell_text("bib"), 12)
        date = _clean(cell_text("date"), 20)
        href = None
        link_pos = cols["link"]
        if link_pos < len(row) and row[link_pos]["href"]:
            href = row[link_pos]["href"]
        else:
            href = next((cell["href"] for cell in row if cell["href"]), None)
        match = re.search(r"URLID=([0-9A-Fa-f]{8,})", href or "")
        key = match.group(1).upper() if match else "%s|%s|%s" % (comp, bib, date)
        listings.append(
            {
                "key": key,
                "comp": comp,
                "section": section,
                "bib": bib,
                "date": date,
                "url": _safe_link(href),
                "kind": classify(comp, section),
            }
        )

    valid = header_idx is not None or bool(listings)
    hm = [item for item in listings if item["kind"] == "hm"]
    other = []
    for item in listings:
        if item["kind"] == "other":
            label = " / ".join(part for part in (item["section"], item["comp"]) if part) or "(ohne Namen)"
            if label not in other:
                other.append(label)

    if valid:
        # Bereichs-Ueberschrift fuer Halbmarathon ohne lesbare Zeile darunter
        hint = not hm and any(HM_RE.search(name) for name in sections)
    else:
        hint = bool(HINT_STRICT_RE.search(text))

    return {
        "valid": valid,
        "reason": "" if valid else "unerwartetes Format, keine Tabelle gefunden",
        "marathon": sum(1 for item in listings if item["kind"] == "marathon"),
        "hm": hm,
        "other": other,
        "hint": hint,
    }


def fetch_list(url=LIST_URL):
    """Holt die Liste live vom Server (ohne Zwischenspeicher)."""
    last = "unbekannter Fehler"
    for attempt in range(3):
        if attempt:
            time.sleep(6 * attempt)
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENTS[min(attempt, len(USER_AGENTS) - 1)],
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                status = getattr(response, "status", 200)
                body = response.read()
            if status != 200:
                last = "HTTP %s" % status
                continue
            return body.decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            last = "HTTP %s" % exc.code
        except Exception as exc:
            last = type(exc).__name__
    raise FetchError(last)


# --------------------------------------------------------------------------
# Zeit-Helfer
# --------------------------------------------------------------------------


def iso(moment):
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value):
    return dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def minutes_since(value, now):
    try:
        return (now - parse_iso(value)).total_seconds() / 60.0
    except Exception:
        return float("inf")


def fmt_local(moment):
    return moment.astimezone(TZ).strftime("%d.%m.%Y, %H:%M Uhr")


def fmt_duration(minutes):
    minutes = int(minutes)
    if minutes < 120:
        return "%d Minuten" % minutes
    hours = minutes // 60
    if hours < 48:
        return "%d Stunden" % hours
    return "%d Tagen" % (hours // 24)


# --------------------------------------------------------------------------
# Meldungen
# --------------------------------------------------------------------------


def describe(item):
    parts = []
    if item.get("bib"):
        parts.append("Startnummer %s" % item["bib"])
    if item.get("date"):
        parts.append("eingestellt am %s" % item["date"])
    return ", ".join(parts) or "ohne weitere Angaben"


def count_text(count):
    if count == 1:
        return "1 Halbmarathon-Startplatz"
    return "%d Halbmarathon-Startplätze" % count


def push_alert(io, items, total, reminder=False, probe=False):
    """Schickt den eigentlichen Alarm (oder die Erinnerung) aufs Handy."""
    title = "Halbmarathon-Startplatz noch verfügbar" if reminder else "Halbmarathon-Startplatz frei!"
    details = "; ".join(describe(item) for item in items[:3])
    message = "Köln 2027: %s in der Börse (%s). Antippen, um das Kaufformular zu öffnen." % (
        count_text(max(total, len(items))),
        details,
    )
    if probe:
        title = "PROBEALARM: " + title
        message = "Nur ein Test, es ist kein Platz frei. So sieht der echte Alarm aus: " + message
    actions = []
    for item in items[:2]:
        if item.get("url"):
            label = "Kaufen" if len(items) == 1 else "Kaufen Nr. %s" % (item.get("bib") or "?")
            actions.append({"action": "view", "label": label, "url": item["url"]})
    actions.append({"action": "view", "label": "Börse öffnen", "url": BOERSE_URL})
    return io.push(
        title,
        message,
        priority=4 if reminder else 5,
        tags=["bell"] if reminder else ["rotating_light"],
        click=items[0].get("url") or BOERSE_URL,
        actions=actions,
    )


def issue_text(items, now, owner):
    title = "Halbmarathon-Startplatz frei (%s)" % describe(items[0])
    lines = []
    if owner:
        lines.append("@%s" % owner)
        lines.append("")
    lines.append(
        "In der Startplatzbörse wird ein Halbmarathon-Startplatz angeboten (Stand %s)." % fmt_local(now)
    )
    lines.append("")
    for item in items:
        if item.get("url"):
            lines.append("- %s: [Kaufen](%s)" % (describe(item), item["url"]))
        else:
            lines.append("- %s" % describe(item))
    lines.append("")
    lines.append("Börse: %s" % BOERSE_URL)
    lines.append("")
    lines.append("Dieses Issue wird automatisch geschlossen, sobald der Platz nicht mehr gelistet ist.")
    return title, "\n".join(lines)


# --------------------------------------------------------------------------
# Ablauf-Logik (ohne Netzwerk, damit sie testbar bleibt)
# --------------------------------------------------------------------------


def on_success(state, now, ev, io):
    # Eine vorherige Stoerung ist vorbei
    if state.get("fail_since"):
        if state.get("fail_alerted_at"):
            note = "Die Liste ist wieder abrufbar (Stand %s)." % fmt_local(now)
            io.push(
                "Börsen-Check läuft wieder",
                note,
                priority=2,
                tags=["white_check_mark"],
                click=BOERSE_URL,
            )
            if state.get("fail_issue"):
                io.issue_close(state["fail_issue"], note)
        for key in ("fail_since", "fail_reason", "fail_alerted_at", "fail_issue"):
            state.pop(key, None)

    known = state.setdefault("hm", {})
    current = {}
    for item in ev["hm"]:
        current.setdefault(item["key"], item)

    # 1) Plaetze, die nicht mehr gelistet sind
    for key in [key for key in known if key not in current]:
        entry = known.pop(key)
        note = "Der Halbmarathon-Startplatz (%s) steht nicht mehr in der Börse (Stand %s)." % (
            describe(entry),
            fmt_local(now),
        )
        if entry.get("pushed"):
            io.push(
                "Halbmarathon-Startplatz nicht mehr gelistet",
                note,
                priority=2,
                tags=["wastebasket"],
                click=BOERSE_URL,
            )
        if entry.get("issue"):
            io.issue_close(entry["issue"], note)

    # 2) Neue Plaetze merken
    for key, item in current.items():
        if key not in known:
            known[key] = {"first_seen": iso(now), "bib": item["bib"], "date": item["date"]}

    # 3) Alarm fuer alles, was noch nicht erfolgreich gemeldet wurde
    unpushed = [item for key, item in current.items() if not known[key].get("pushed")]
    if unpushed and push_alert(io, unpushed, total=len(current)):
        for item in unpushed:
            known[item["key"]]["pushed"] = iso(now)
            known[item["key"]]["last_push"] = iso(now)

    # 4) Zweiter Kanal: GitHub-Issue (loest eine E-Mail von GitHub aus)
    need_issue = [
        item
        for key, item in current.items()
        if not known[key].get("issue") and known[key].get("issue_tries", 0) < 3
    ]
    if need_issue:
        title, body = issue_text(need_issue, now, io.owner)
        number = io.issue_create(title, body)
        for item in need_issue:
            entry = known[item["key"]]
            if number:
                entry["issue"] = number
                entry.pop("issue_tries", None)
            else:
                entry["issue_tries"] = entry.get("issue_tries", 0) + 1

    # 5) Erinnerung, solange der Platz gelistet bleibt
    due = [
        item
        for key, item in current.items()
        if known[key].get("pushed") and minutes_since(known[key].get("last_push", ""), now) >= REMINDER_MIN
    ]
    if due and push_alert(io, due, total=len(current), reminder=True):
        for item in due:
            known[item["key"]]["last_push"] = iso(now)

    # 6) Unbekannte Bereiche einmalig melden (falls der Halbmarathon anders heisst)
    seen = state.setdefault("other_seen", [])
    for label in ev["other"]:
        if label in seen:
            continue
        sent = io.push(
            "Neuer Bereich in der Startplatzbörse",
            "In der Börse steht ein unbekannter Bereich: „%s“. "
            "Bitte prüfen, ob das der Halbmarathon ist." % label[:120],
            priority=4,
            tags=["eyes"],
            click=BOERSE_URL,
        )
        if sent or not io.push_configured:
            seen.append(label)

    # 7) Halbmarathon-Ueberschrift ohne lesbare Zeile darunter
    handle_hint(state, now, ev, io, bool(current))

    # 8) Lebenszeichen: einmal pro Tag (und wenn der Push-Kanal dazukommt)
    day = now.astimezone(TZ).date().isoformat()
    beat = state.get("heartbeat") or {}
    if beat.get("day") != day or beat.get("push") != io.push_configured:
        if beat.get("day") != day:
            io.workflow_enable()  # haelt den Zeitplan bei GitHub aktiv
        state["heartbeat"] = {
            "day": day,
            "time": now.astimezone(TZ).strftime("%H:%M"),
            "marathon": ev["marathon"],
            "halbmarathon": len(current),
            "push": io.push_configured,
        }


def handle_hint(state, now, ev, io, has_listing):
    if ev.get("hint") and not has_listing:
        last = state.get("hint_last_push")
        if not last or minutes_since(last, now) >= REMINDER_MIN:
            sent = io.push(
                "Möglicher Halbmarathon-Startplatz",
                "In der Startplatzbörse taucht „Halbmarathon“ auf, die Zeile ließ sich aber "
                "nicht eindeutig lesen. Bitte sofort selbst nachsehen.",
                priority=5,
                tags=["rotating_light"],
                click=BOERSE_URL,
            )
            if sent:
                state["hint_last_push"] = iso(now)
    else:
        state.pop("hint_last_push", None)


def on_failure(state, now, reason, io):
    reason = (reason or "unbekannter Fehler")[:160]
    if not state.get("fail_since"):
        state["fail_since"] = iso(now)
        state["fail_reason"] = reason
        return
    state["fail_reason"] = reason
    minutes = minutes_since(state["fail_since"], now)
    alerted = state.get("fail_alerted_at")
    first_alert = not alerted and minutes >= FAIL_ALERT_MIN
    repeat = bool(alerted) and minutes_since(alerted, now) >= FAIL_REPEAT_HOURS * 60
    if not (first_alert or repeat):
        return
    note = (
        "Die Startplatzbörse lässt sich seit %s nicht automatisch prüfen (%s). "
        "Bis das behoben ist, bitte selbst nachsehen." % (fmt_duration(minutes), reason)
    )
    sent = io.push("Börsen-Check gestört", note, priority=3, tags=["warning"], click=BOERSE_URL)
    number = None
    if first_alert:
        prefix = "@%s\n\n" % io.owner if io.owner else ""
        number = io.issue_create(
            "Börsen-Check gestört",
            prefix + note + "\n\nBörse: " + BOERSE_URL + "\n\nDieses Issue wird automatisch geschlossen, "
            "sobald die Liste wieder abrufbar ist.",
        )
        if number:
            state["fail_issue"] = number
    if sent or number or not io.push_configured:
        state["fail_alerted_at"] = iso(now)


def cycle(state, now, io, mode="normal", fetcher=fetch_list):
    """Ein kompletter Durchlauf. Gibt Textzeilen fuer das Protokoll zurueck."""
    lines = []
    if now.astimezone(TZ).date() > LAST_DAY:
        if not state.get("closed"):
            io.push(
                "Startplatzbörse geschlossen",
                "Die Börse hat am 31.08.2027 geschlossen. Der Halbmarathon-Check ist damit beendet.",
                priority=3,
                tags=["checkered_flag"],
                click=BOERSE_URL,
            )
            state["closed"] = iso(now)
        io.workflow_disable()
        lines.append("Börse geschlossen (nach dem 31.08.2027), Check beendet.")
        return lines

    try:
        ev = evaluate(fetcher())
    except FetchError as exc:
        ev = {
            "valid": False,
            "reason": "Abruf fehlgeschlagen (%s)" % exc,
            "marathon": 0,
            "hm": [],
            "other": [],
            "hint": False,
        }

    if ev["valid"]:
        on_success(state, now, ev, io)
        lines.append(
            "Stand %s: %d Marathon, %d Halbmarathon%s"
            % (
                fmt_local(now),
                ev["marathon"],
                len(ev["hm"]),
                ", unbekannt: %s" % "; ".join(ev["other"]) if ev["other"] else "",
            )
        )
    else:
        handle_hint(state, now, ev, io, False)
        on_failure(state, now, ev["reason"], io)
        lines.append("Stand %s: Prüfung fehlgeschlagen, %s" % (fmt_local(now), ev["reason"]))

    if mode == "normal" and not state.get("setup_done") and io.push_configured:
        mode = "setup"  # erster Lauf mit Push-Kanal: Testmeldung plus Probealarm

    results = []
    if mode in ("test", "setup"):
        if ev["valid"]:
            hm_count = len(ev["hm"])
            message = "Die Überwachung läuft. Aktuell in der Börse: %d Marathon-Startplätze, %s. %s" % (
                ev["marathon"],
                "kein Halbmarathon-Startplatz" if not hm_count else count_text(hm_count),
                "Ein echter Alarm kommt mit höchster Priorität.",
            )
        else:
            message = "Die Überwachung läuft, die Liste war aber gerade nicht lesbar (%s)." % ev["reason"]
        sent = io.push(
            "Test: Halbmarathon-Check aktiv",
            message,
            priority=3,
            tags=["white_check_mark"],
            click=BOERSE_URL,
        )
        results.append(("Testmeldung", bool(sent), io.last_detail))
    if mode in ("probealarm", "setup"):
        fake = {
            "key": "PROBE",
            "bib": "12345",
            "date": now.astimezone(TZ).strftime("%d.%m.%Y"),
            "url": None,
        }
        sent = push_alert(io, [fake], total=1, probe=True)
        results.append(("Probealarm", bool(sent), io.last_detail))
    if results:
        all_sent = all(sent for _, sent, _ in results)
        state["last_test"] = {
            "mode": mode,
            "time": fmt_local(now),
            "push_ok": all_sent,
            "detail": "; ".join("%s: %s" % (name, detail) for name, _, detail in results),
        }
        for name, sent, detail in results:
            lines.append("%s: %s (%s)" % (name, "gesendet" if sent else "NICHT gesendet", detail))
        if mode == "setup" and all_sent:
            state["setup_done"] = True
    return lines


# --------------------------------------------------------------------------
# Echte Ein- und Ausgabe (ntfy, GitHub)
# --------------------------------------------------------------------------


class RealIO:
    def __init__(self):
        topic = (os.environ.get("NTFY_TOPIC") or "").strip()
        self.topic = topic if re.fullmatch(r"[-_A-Za-z0-9]{1,64}", topic) else ""
        self.push_configured = bool(self.topic)
        self.last_detail = "kein Push gesendet"
        if topic and not self.topic:
            self.last_detail = "NTFY_TOPIC hat ein ungültiges Format"
            print("WARNUNG: NTFY_TOPIC hat ein ungültiges Format (erlaubt: Buchstaben, Ziffern, - und _).")
        elif not topic:
            self.last_detail = "NTFY_TOPIC ist nicht hinterlegt"
            print("HINWEIS: NTFY_TOPIC ist nicht hinterlegt, es geht kein Handy-Push raus.")
        self.token = os.environ.get("GH_TOKEN") or ""
        self.repo = os.environ.get("GITHUB_REPOSITORY") or ""
        self.owner = os.environ.get("GITHUB_REPOSITORY_OWNER") or ""

    # -- ntfy ---------------------------------------------------------------
    def push(self, title, message, priority=3, tags=None, click=None, actions=None):
        if not self.topic:
            print("Push übersprungen (kein Topic): %s" % title)
            return False
        payload = {"topic": self.topic, "title": title, "message": message, "priority": priority}
        if tags:
            payload["tags"] = tags
        if click:
            payload["click"] = click
        if actions:
            payload["actions"] = actions[:3]
        data = json.dumps(payload).encode("utf-8")
        last = "unbekannter Fehler"
        for wait in (0, 8, 25):
            if wait:
                time.sleep(wait)
            request = urllib.request.Request(
                NTFY_URL,
                data=data,
                method="POST",
                headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "hm-check/1.0"},
            )
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    status = getattr(response, "status", 200)
                    response.read()
                if 200 <= status < 300:
                    self.last_detail = "ntfy HTTP %s" % status
                    print("Push gesendet (Priorität %s): %s" % (priority, title))
                    return True
                last = "ntfy HTTP %s" % status
            except urllib.error.HTTPError as exc:
                last = "ntfy HTTP %s" % exc.code
            except Exception as exc:
                last = "ntfy %s" % type(exc).__name__
        self.last_detail = last
        print("Push FEHLGESCHLAGEN (%s): %s" % (last, title))
        return False

    # -- GitHub -------------------------------------------------------------
    def _github(self, method, path, payload=None):
        if not (self.token and self.repo):
            return None
        data = json.dumps(payload).encode("utf-8") if payload is not None else b""
        request = urllib.request.Request(
            "https://api.github.com/repos/%s%s" % (self.repo, path),
            data=data if method != "GET" else None,
            method=method,
            headers={
                "Authorization": "Bearer %s" % self.token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "hm-check/1.0",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                body = response.read()
            return json.loads(body.decode("utf-8")) if body else {}
        except Exception as exc:
            detail = "HTTP %s" % exc.code if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            print("GitHub-Aufruf fehlgeschlagen (%s %s): %s" % (method, path, detail))
            return None

    def issue_create(self, title, body):
        result = self._github("POST", "/issues", {"title": title, "body": body})
        number = (result or {}).get("number")
        if number:
            print("GitHub-Issue #%s angelegt: %s" % (number, title))
        return number

    def issue_close(self, number, comment):
        self._github("POST", "/issues/%s/comments" % number, {"body": comment})
        result = self._github("PATCH", "/issues/%s" % number, {"state": "closed"})
        return result is not None

    def workflow_enable(self):
        return self._github("PUT", "/actions/workflows/%s/enable" % WORKFLOW_FILE) is not None

    def workflow_disable(self):
        return self._github("PUT", "/actions/workflows/%s/disable" % WORKFLOW_FILE) is not None


def load_state(path=STATE_FILE):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state, path=STATE_FILE):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


def decide_mode(state):
    """normal (Zeitplan), test (Testmeldung) oder probealarm (simulierter Alarm)."""
    event = os.environ.get("EVENT_NAME", "")
    if event == "workflow_dispatch":
        mode = (os.environ.get("INPUT_MODE") or "test").strip().lower()
        return mode if mode in ("normal", "test", "probealarm") else "test"
    if event == "push":
        try:
            with open(TRIGGER_FILE, encoding="utf-8") as handle:
                trigger = handle.read().strip()
        except OSError:
            trigger = ""
        if trigger and trigger != state.get("last_trigger"):
            state["last_trigger"] = trigger
            word = trigger.split()[0].lower()
            if word in ("test", "probealarm"):
                return word
    return "normal"


def main():
    now = dt.datetime.now(dt.timezone.utc)
    state = load_state()
    before = json.dumps(state, sort_keys=True)
    io = RealIO()
    mode = decide_mode(state)
    try:
        lines = cycle(state, now, io, mode)
    except Exception as exc:
        # Kein Absturz mit E-Mail-Flut: als Stoerung behandeln und weiterlaufen.
        traceback.print_exc()
        lines = ["Interner Fehler: %s" % type(exc).__name__]
        try:
            on_failure(state, now, "interner Fehler (%s)" % type(exc).__name__, io)
        except Exception:
            traceback.print_exc()
    if json.dumps(state, sort_keys=True) != before:
        save_state(state)
    for line in lines:
        print(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
