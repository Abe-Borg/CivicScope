# CivicScope

CivicScope follows public construction projects and shows the evidence behind every
milestone. Search for a place, a school or a project, open its profile, and see what has
been confirmed, what has only been reported, and what is still a plan.

![A project profile](docs/profile.png)

The first region is the City of Los Angeles. It covers substantial new public buildings
and very large private ones, using the city's open permit, inspection and
certificate-of-occupancy records, plus a short list of owner and news pages.

## Quick start (Windows)

You need Python 3.11 or newer from [python.org](https://www.python.org/downloads/). In
PowerShell, from the folder that holds this README:

```powershell
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

**Try the demo first.** It uses made-up projects in a fictional town, so it works offline
(apart from the background map):

```powershell
.venv\Scripts\python -m civicscope demo
```

Open <http://localhost:8000>. Choose **Load next update** to see new documents arrive.
Each press moves the story forward a few months. After the third state, further refreshes
change nothing.

**Then use live data.** The first command loads Los Angeles, and the second starts the app:

```powershell
.venv\Scripts\python -m civicscope refresh
.venv\Scripts\python -m civicscope serve
```

A refresh usually takes between half a minute and a few minutes. Nearly all of that is
the city's portal answering. Press Ctrl+C to stop the app.

On macOS or Linux, use `python3 -m venv .venv` and `.venv/bin/python` instead.

### What to look for in the demo

| Look at | It shows |
| --- | --- |
| Search "gymnasium" | Three projects with overlapping names at two schools, kept apart |
| Gymnasium, Middle School | A planned start that passed with no confirmation. The status stays "Approved" |
| Patient Tower | A confirmed milestone. Open it to read the regulator's record |
| First update, Patient Tower | A new certificate of occupancy moves it to "Cleared for occupancy", not "Open" |
| First update, Gymnasium and Performing Arts Center | A newspaper says it opened. That is recorded as "reported" and the status does not move |
| First update, Main Library | One source fails to load. The page says so, and does not treat it as a lack of progress |
| First update, Review | A story that could be about two projects waits for you to decide |

## Keeping it up to date

Choose **Refresh** in the app, or run `python -m civicscope refresh`. To refresh once a day
while the app is running:

```powershell
.venv\Scripts\python -m civicscope serve --refresh-every 24
```

To refresh without the app open, create a basic task in Windows Task Scheduler. Set the
program to the full path of `.venv\Scripts\python.exe`, the arguments to
`-m civicscope refresh`, and "Start in" to this folder.

Refreshing is safe to repeat. The same documents always give the same events.

## How it decides what is true

1. **Every statement is quoted.** Each one is stored with the exact words it came from, the
   document, the publisher and the date it was read. A statement whose words are not in the
   document is refused.
2. **Only some publishers can confirm a milestone.** Everyone else can only report it.

   | Milestone | Who can confirm it |
   | --- | --- |
   | Announcement, approval | Owner, permitting authority |
   | Permit application, plan check, permit, inspections, certificate of occupancy | Permitting authority |
   | Bids, contract award | Owner |
   | Construction start | Owner, permitting authority |
   | Topping out, progress, completion, opening | Owner |

   News is always "reported". The full table is in `civicscope/vocab.py`.
3. **Plans never move the status.** A planned date that passes is shown as "passed, no
   confirmation found". It is not assumed to have been met or missed.
4. **Vague dates stay vague.** "Fall 2027" is kept as an interval, and is not overdue until
   the whole of it has passed.
5. **Publication date and event date are separate.** So is the date CivicScope read the
   document.
6. **"We could not look" is separate from "nothing happened".** Failed checks are recorded
   per project and per source, and never change a status.
7. **The matcher asks instead of guessing.** Official numbers match exactly. Names must match
   clearly, with no contradiction in school level, building letter, phase or location. If
   two projects fit, the question goes to **Review**.

Some distinctions that matter in practice: a groundbreaking ceremony is not a construction
start, a permit is not construction, a partial approval is not a final one, and a certificate
of occupancy is not an opening.

## Correcting and adding

When you run the app on your own computer, you are its editor. You can:

- add a project (likely duplicates are questioned first)
- add evidence, by recording one statement from a public document in its own words
- confirm or reject an event, with a reason
- move a document that was matched to the wrong project
- merge duplicates
- answer the questions under **Review**

Nobody can set a status directly. It always follows from the evidence. Decisions hold through
later refreshes and are kept in a corrections log.

## Following projects

Follow one project, or a search by type, map area and milestone. Alerts appear under
**Following** and in a private Atom feed that any feed reader can use. You are alerted when:

- a milestone is confirmed, corrected or withdrawn
- the status changes
- a planned date moves by more than about two weeks, becomes an exact day, or passes
- something new is reported but not confirmed
- a new project matches a search you follow

Routine inspections, repeated news and failed checks stay quiet. Follows are tied to the
browser through a cookie. There are no accounts, and no email is sent.

## Sources

| Source | Used for | Terms |
| --- | --- | --- |
| [Building permits issued](https://data.lacity.org/d/pi9x-tg5x) and [submitted](https://data.lacity.org/d/gwh9-jnip) | Applications, permits | CC BY 4.0, Los Angeles Department of Building and Safety |
| [Building inspections](https://data.lacity.org/d/9w5z-rg2h) | Signs of work under way, final inspections | CC0 1.0 |
| [Certificates of occupancy](https://data.lacity.org/d/3f9m-afei) | Legal occupancy | CC0 1.0 |
| Pages listed in `civicscope/regions/los_angeles.json` | Announcements, schedules, news | Short quotations with a link |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) | Background map | ODbL |

CivicScope obeys robots.txt, waits between requests, and stops when a publisher refuses.
It does not work around restrictions. City council records (Legistar) and the city's
permit detail pages refuse automated reading, so they are not used. Fields that name
individuals are not requested, and for web pages only the quoted sentences are stored.

The app contacts only these sources and the map server. Fonts and the map library are
included.

The public OpenStreetMap server is meant for light use. If you host CivicScope for others,
set your own map server with the settings below.

## Settings

All are optional environment variables. In PowerShell: `$env:CIVICSCOPE_DB = "D:\civic.db"`.

| Variable | Purpose |
| --- | --- |
| `CIVICSCOPE_DB` | Database file. Default `data\civicscope.db` in the current folder |
| `CIVICSCOPE_REGION` | Region file to use. Default `los_angeles` |
| `SOCRATA_APP_TOKEN` | Free token from the city's portal, for higher request limits |
| `CIVICSCOPE_CONTACT` | Contact details to include when reading websites. Nothing personal is sent unless you set this |
| `CIVICSCOPE_TILE_URL`, `CIVICSCOPE_TILE_ATTRIBUTION` | Another background map |
| `CIVICSCOPE_EDITOR_KEY` | Needed to share the app. Editors sign in with it |
| `CIVICSCOPE_ALLOWED_HOSTS` | Host names the shared app answers to, separated by commas |

**Sharing the app.** By default only this computer can open it. To serve others, set an editor
key and the allowed host name, put it behind a web server that provides HTTPS, and start it
with `--host 0.0.0.0`. The app will not start on a shared address without a key.

## Adding a region or a source

- **More pages or project names in Los Angeles:** edit `civicscope/regions/los_angeles.json`.
  Each watched page lists the statements to look for, in the page's exact words. On pages
  marked `"live": true`, new statements are also found and sent to Review.
- **Another kind of source:** write a connector with a `batches()` method that yields
  documents and their statements (see `civicscope/connectors/base.py`), and add it to
  `refresh()` in `civicscope/refresh.py`. A connector says what a document states. It never
  sets a status.
- **Another region:** write a connector for its permit records, add a file to
  `civicscope/regions/`, and set `CIVICSCOPE_REGION`. Use a separate database for each region.
- **An AI reader:** nothing in this version uses AI. Plain text is read by rules in
  `civicscope/extract.py`. A model could replace them if it returns the same statements,
  because each must still pass the exact-words check and the confirmation table.

## How it is built

```
sources -> documents -> revisions -> statements -> events -> project status
```

| Part | File |
| --- | --- |
| What counts as proof | `civicscope/vocab.py` |
| Statements to events and status | `civicscope/resolve.py` |
| Matching documents to projects | `civicscope/identity.py` |
| Storing documents, statements and changes | `civicscope/ledger.py` |
| Refresh, checks and schedule | `civicscope/refresh.py`, `civicscope/fetch.py` |
| Corrections | `civicscope/curation.py` |
| Follows and alerts | `civicscope/alerts.py` |
| Database: SQLite, with full-text and geographic indexes | `civicscope/db.py` |
| Web service and interface | `civicscope/api.py`, `civicscope/static/` |

## Tests

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
```

`tests/test_acceptance.py` checks the first release's goals on the demo story. The browser
tests in `tests/test_ui.py` run only if Playwright is installed.

## Limits

- **Coverage is selective.** Los Angeles projects are found by building use and permit
  value, set in the region file. Work under other agencies is mostly missing: state-permitted
  hospitals, public school districts under the Division of the State Architect, and other
  cities.
- **A gap is not a finding.** "No record found" means these sources do not show it.
- **Some permits go quiet.** A project may be finished without a close-out record. The profile
  says when nothing new has been recorded for a year.
- **Photos.** Live profiles link to pages with construction photos. They are not copied, to
  respect their copyright. The demo's pictures are illustrations.
- **Text reading is conservative.** The rules skip anything hedged, negated or unclear, so they
  miss statements that a person would catch.

## Roadmap

| Phase | State |
| --- | --- |
| 1. One region, map, profiles, evidence timeline, manual projects, repeatable refresh | Done |
| 2. Matching, duplicate detection, revisions, confirmation rules, corrections | Done. AI reading of difficult documents is not built |
| 3. Follow projects and searches, alerts, stale and failed checks | Done in the app and by feed. Email is not built |
| 4. More regions and source types | Next. Good candidates are state school and hospital construction records, where their terms allow it |
