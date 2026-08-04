# Tender Radar

Finds UK and EU public sector software development tenders, scores them against
a structured company profile, and drafts a grounded bid pack for the ones worth
chasing.

```
sources ──► qualify (free) ──► score (Claude) ──► digest ──► draft bid pack
  FTS         CPV, value,        0–100 with        console      compliance
  CF          deadline,          evidence          / email      matrix +
  TED         cert gates         citations                      gap register +
                                                                draft response
```

---

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env                                        # add ANTHROPIC_API_KEY
cp config/company_profile.example.yaml config/company_profile.yaml
# then fill in the real profile — it is gitignored on purpose

# 1. See what the deterministic gate does — no API cost at all
python -m tender_radar.cli scan --dry-run --days 14

# 2. Full run with Claude scoring
python -m tender_radar.cli scan

# 3. Build a bid pack for one tender
python -m tender_radar.cli draft <key>

# 4. Find out what's actually blocking you
python -m tender_radar.cli profile-check
```

Cron it:

```
0 7 * * 1-5  cd /srv/tender-radar && /usr/bin/python -m tender_radar.cli scan >> logs/scan.log 2>&1
```

---

## Dashboard

```bash
export WEB_USER=you WEB_PASSWORD=something-long
uvicorn tender_radar.web.app:app --reload --port 8000
```

Three views:

- **Board** — what cleared the gate, ordered by deadline rather than score,
  because the constraint is time not opportunity. Bid/pass decisions are
  recorded per tender.
- **Rejected** — everything the gate killed, with the reason stamped on it.
  The most useful screen in the app.
- **Blockers** — the rejection reasons ranked by how many opportunities each one
  cost, next to your accreditation and evidence status. This is the screen that
  tells you what to fix.

## Deploying

**Fly.io** — a `fly.toml` and `Dockerfile` are included. SQLite on a mounted
volume, one small machine, roughly $3–5/month.

```bash
fly launch --no-deploy            # accept the bundled fly.toml
fly volumes create tender_data --size 1 --region lhr

fly secrets set \
  ANTHROPIC_API_KEY="sk-ant-..." \
  WEB_USER="you" \
  WEB_PASSWORD="$(openssl rand -base64 24)" \
  PROFILE_YAML="$(cat config/company_profile.yaml)"

fly deploy
fly open
```

`SCAN_HOUR_UTC` in `fly.toml` runs the scan daily inside the app. Keep
`min_machines_running = 1` — a suspended machine cannot wake itself to scan.

**Anything else with a Docker runtime** works the same way (Railway, Render,
Hetzner, a VPS): mount a volume at `/data`, set the four secrets above, expose
8080. The only real requirement is persistent disk — SQLite on ephemeral storage
means every restart re-notifies you about tenders you already dismissed.

**Or skip the server.** The GitHub Actions workflow runs the same scan on a
schedule and emails the digest, with no host to pay for or patch. You lose the
board and the decision tracking. Pick one — running both gives you two
databases and duplicate first-sightings.

Two things the deployment does deliberately:

- **The dashboard will not start without `WEB_USER` and `WEB_PASSWORD`.** It
  exposes your entire bid pipeline, scoring rationale, and capability gaps.
- **The bidding profile is never baked into the image.** It arrives as
  `PROFILE_YAML` and is written at boot, so the container is not itself a
  document describing your commercial weaknesses.

---

## The three pieces

### 1. Sources

| Source | Coverage | Auth | Notes |
|---|---|---|---|
| **Find a Tender** | UK, above *and* below threshold | none | Primary. Central digital platform since the Procurement Act 2023 went live on 24 Feb 2025. |
| **Contracts Finder** | UK, legacy + some below-threshold | none | Overlaps FTS. Deduped by OCID. |
| **TED** | EU/EEA, above threshold only | none | `POST /v3/notices/search`, expert-query syntax. |

**On Atamis** — there is no scraper for it and that is deliberate. Atamis is the
Salesforce-based eSourcing platform NHS bodies use to *run* competitions. It is
login-walled, has no public API, and its terms don't invite scraping. But
everything on it that a UK public body is legally required to advertise also
appears on Find a Tender. So FTS is your discovery layer and Atamis is your
submission layer: register as a supplier on the Health Family portal once, and
when a match comes through, the notice's submission URL takes you straight
there. Same logic for Mercell, Jaggaer, In-Tend, Proactis, Delta.

**On Portugal** — TED only carries above-threshold notices, so most PT
software work never reaches it. `base.gov.pt` publishes contracts after award;
live opportunities sit on acinGov, VortalGOV, Saphety and Anogov, each of which
needs its own supplier account. If you want PT coverage, that's a manual
registration exercise, not an API integration.

### 2. Company profile — `config/company_profile.yaml`

This is the actual product. It does three jobs:

- **Hard filter.** `eligibility` and `targeting` reject tenders you cannot win
  before spending a token on them.
- **Soft match.** `capabilities` and `cpv` feed the Claude scorer.
- **Bid grounding.** `evidence` is the *only* factual source the drafter may
  cite. Anything not in there comes out as `[GAP: ...]` rather than as an
  invented claim.

Fields marked `status: MISSING` are load-bearing, not placeholders. They drive
`profile-check`, which tells you which missing certification is costing you the
most opportunities — usually more valuable than the match list itself.

### 3. Bid pack — three passes, not one

The reference implementation you sent (`aniket-work/autonomous-rfp-agent`) does
extract → mock-retrieve → draft → review in one linear chain against a stub
vector store. That shape produces fluent, confident, unverifiable prose. This
one splits it:

1. **Extract** requirements from the notice *and* its attached PDFs. Structured
   only, no drafting.
2. **Map** each requirement to the evidence library. Coverage is `strong`,
   `partial`, or `none` — and `none` is a valid, expected answer.
3. **Draft** each section using only mapped evidence, marking unsupported points
   inline.

Output is a `.docx` (what portals accept) plus a `.md` (what you edit), opening
with a **compliance matrix** and a **gap register** before any prose. The gaps
are the deliverable as much as the writing is.

> This matters legally, not just editorially. Under the Procurement Act 2023 a
> false declaration in a tender is grounds for exclusion and can land a supplier
> on the central debarment list. Never let a model assert a certificate you
> don't hold. Every generated document is watermarked **NOT FOR SUBMISSION**.

---

## Before you run this: the uncomfortable part

The scanner is the easy half. Codex Software as it stands will fail the
eligibility gate on most UK public sector IT tenders, and the gate will tell you
so on the first run. Ranked by cost-to-fix versus opportunities unlocked:

| Fix | Effort | Unlocks |
|---|---|---|
| **Cyber Essentials** | ~£300, ~2 weeks | Near-mandatory on UK public sector IT. Cheapest win available. |
| **Cyber Essentials Plus** | ~£1.5–3k, audited | Anything touching personal data. |
| **G-Cloud 14 / Digital Outcomes** | Self-service application windows | The realistic route in for a 10-person firm. Most public buyers now call off frameworks rather than run open competitions — outside a framework you're bidding against incumbents with dedicated bid teams. |
| **PI / PL / EL insurance quotes** | Days | Typical asks: PI £1–5m, PL £5m, EL £5m. Get the quotes now so the numbers go in the profile. |
| **2 years of filed accounts + turnover figure** | Time only | Buyers commonly cap contract value at ~50% of turnover. This sets your realistic `max_value`. |
| **A UK social value answer** | A week of thought | Weighted at 10% minimum on UK central government contracts and *scored*, not pass/fail. With no answer you start 10 points down. |
| **PHL sign-off on a named case study** | Their comms/IG timeline | EV-001 is your strongest evidence and it's currently unpublishable. This is also a gating item for Claude Partner Network Select tier — one piece of work, two payoffs. |
| **ISO 27001** | 4–9 months | Biggest single scoring uplift, worst effort ratio. Do it last. |

The honest read: the fastest path to a first UK public sector win is
**G-Cloud/DOS + Cyber Essentials + a named PHL reference**, not open-market
tendering. Set `--dry-run` loose for a fortnight and let `profile-check` rank
the blockers with real data before committing to any of it.

EU tenders via TED are a different profile — Portuguese establishment is an
advantage there, and threshold sizes are larger, which cuts the other way
against your financial standing ceiling.

---

## Cost control

Claude is called twice per pipeline, both times behind a gate:

- **Scoring** runs only on notices that pass the deterministic filter and whose
  content hash has changed since last seen. A typical daily run scores 5–30
  notices, capped by `scoring.max_scored_per_run`.
- **Drafting** runs only when you ask, or above `autodraft_threshold`.

Everything upstream — CPV matching, value bands, deadline windows, certification
gates, exclusion patterns — is plain Python and costs nothing.

---

## Layout

```
config/
  company_profile.yaml    ← the thing to actually invest in
  settings.yaml
tender_radar/
  sources/                FTS, Contracts Finder, TED adapters (OCDS + TED v3)
  models.py               normalised Tender
  qualify.py              stage 1: deterministic gate
  scoring.py              stage 2: Claude relevance scoring
  store.py                SQLite dedupe (OCID-keyed) + score cache
  bid/draft.py            extract → map → draft
  bid/render.py           .docx + .md output
  digest.py               console / email
  cli.py
```

## Status

Gate logic, store, and renderers are tested and working. The three source
adapters are written against the current published API contracts but were not
executed against the live endpoints from the build environment, so run
`scan --dry-run --days 3 --source FTS` first and check the notice count looks
sane before trusting a full run.
