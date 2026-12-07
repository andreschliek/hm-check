# hm-check

Kleiner privater Verfügbarkeits-Check. Er liest alle paar Minuten eine öffentliche Liste und schickt eine Push-Meldung aufs Handy, sobald dort ein Halbmarathon-Startplatz auftaucht.

Das Skript liest nur. Es kauft nichts, füllt kein Formular aus und ruft keine Kaufen-Links auf.

## So läuft es

- `.github/workflows/check.yml` startet `check.py` per Zeitplan alle 5 Minuten (GitHub Actions, Ubuntu-Runner).
- `check.py` holt die Liste live, wertet sie aus und meldet nur bei einem Treffer.
- `state.json` merkt sich, was schon gemeldet wurde. Einmal pro Tag schreibt der Check dort ein Lebenszeichen hinein.

## Meldungen

| Anlass | Priorität |
| --- | --- |
| Neuer Halbmarathon-Startplatz | höchste, mit direktem Kaufen-Link |
| Platz nach 30 Minuten noch gelistet | hoch (Erinnerung) |
| Platz nicht mehr gelistet | niedrig |
| Liste länger als 45 Minuten nicht prüfbar | normal, höchstens einmal pro Tag |

Zusätzlich legt der Check bei einem Treffer ein Issue in diesem Repo an. Darüber verschickt GitHub eine E-Mail.

## Einrichtung

1. ntfy-App installieren und das eigene Topic abonnieren.
2. Im Repo unter Settings, Secrets and variables, Actions ein Secret `NTFY_TOPIC` mit dem Topic-Namen anlegen.

Das Topic steht nirgends im Repo. Wer es kennt, kann mitlesen und Meldungen schicken.

## Testen

Unter Actions, hm-check, Run workflow:

- `test` schickt eine normale Testmeldung mit dem aktuellen Stand.
- `probealarm` schickt einen simulierten Alarm, damit man sieht und hört, wie der Ernstfall ankommt.

## Pausieren oder beenden

- Pausieren: Actions, hm-check, Menü mit den drei Punkten, Disable workflow.
- Beenden: Repo löschen.
- Nach dem 31.08.2027 schaltet sich der Check selbst ab.
