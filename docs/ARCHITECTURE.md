# Architecture notes

## Why two-stage filtering

FTS alone publishes on the order of a few hundred notices a day. Scoring all of
them with an LLM is both expensive and pointless: most fail a check that a
regex can do for free — wrong CPV, deadline already passed, value an order of
magnitude outside the band, requires SC clearance.

Stage 1 (`qualify.py`) is deterministic and produces two lists per notice:
`gate_signals` (reasons this looks like our work) and `blockers` (reasons we
can't bid). A notice with any blocker never reaches Claude.

Stage 2 (`scoring.py`) is where judgement lives — "is this actually the shape
of work we've done, or does it just share vocabulary with it?" That's exactly
the question a keyword filter can't answer and an LLM can.

The scorer prompt is deliberately harsh. A scorer that returns 80 for everything
is worse than no scorer, because you stop opening the digest.

## Why the gate report is a feature

`gate_summary()` and `profile-check` aggregate *why* things were rejected. After
two weeks of scanning you have a ranked, evidence-based answer to "which single
certification would unlock the most opportunities for us?" That is a better
input to a capability-investment decision than any amount of guessing, and it's
free — it falls out of the filter you were running anyway.

## Why OCID is the dedupe key

A single procurement generates many notices: prior information notice, tender
notice, corrigenda, award notice. It also appears on both FTS and Contracts
Finder during the transition period. OCDS gives every procurement process a
stable `ocid` that survives all of that; the notice id does not. Falling back to
`source:source_id` only when there's no OCID (TED) keeps the store honest.

Scores are cached against a hash of `title + description + deadline + value`, so
a corrigendum that changes the deadline triggers a rescore while a duplicate
publication does not.

## Why bid drafting is three passes

One-shot "here's an RFP, write a proposal" produces prose that reads well and
cannot be verified. Splitting it forces a checkpoint between *what was asked*
and *what we can prove*:

| Pass | Input | Output | Fails safely by |
|---|---|---|---|
| Extract | notice + attached PDFs | structured requirements | missing a requirement (visible — the matrix is short) |
| Map | requirements + evidence library | coverage per requirement | marking coverage `none` |
| Draft | mapped evidence only | prose per section | emitting `[GAP: ...]` |

The failure modes are all *visible*. A one-pass drafter fails by generating a
plausible sentence about an ISO 27001 certificate you don't have, which is
invisible until a buyer checks.

## Why documents get fetched

Many notices carry a two-line description and put the real requirements in an
attached PDF. `fetch_documents()` pulls up to five attachments and extracts
text, which is often the difference between extracting 3 requirements and 30.
It's best-effort: some portals put documents behind the login wall, in which
case you download them manually and the drafter works from the notice alone.

## What isn't here

- **No vector store.** The evidence library is a few dozen entries in YAML. At
  that size, putting the whole thing in the prompt beats retrieval — retrieval
  would only add a way to silently drop the relevant case study. Revisit past
  ~50 evidence entries.
- **No scraping of eSourcing portals** (Atamis, Jaggaer, Mercell, In-Tend,
  Proactis, Delta). Login-walled, ToS-restricted, and redundant: the legally
  advertisable content is on FTS. They're the submission layer, not the
  discovery layer.
- **No auto-submission.** Nothing here files a bid. A machine-drafted response
  going to a buyer without a human reading it is how you end up making a false
  declaration by accident.
- **No multi-user / tenancy.** Single-company tool. If it becomes a product,
  `company_profile.yaml` is already the tenant boundary.

## Extension points

- **New source** — subclass `sources.base.Source`, emit `Tender`, register in
  `sources/__init__.py`. Anything OCDS-shaped can reuse `parse_ocds_release`
  (Scotland's Public Contracts Scotland, Ireland's eTenders both publish OCDS).
- **Win/loss feedback** — the `decision` column on `tenders` is unused. Record
  bid/no-bid and outcome, then feed historical decisions into the scorer prompt
  as few-shot examples. That's the single highest-value upgrade once you have
  ~20 decisions logged.
- **Section templates per buyer type** — NHS, local authority, and central
  government ITTs have different standard section sets. `drafting.sections` is
  a flat list today; keying it by buyer type is a small change.
