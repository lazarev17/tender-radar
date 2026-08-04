"""Tender Radar CLI.

  python -m tender_radar.cli scan            # fetch, qualify, score, digest
  python -m tender_radar.cli scan --dry-run  # no Claude calls, gate only
  python -m tender_radar.cli draft <key>     # build a bid pack for one tender
  python -m tender_radar.cli show <key>
  python -m tender_radar.cli profile-check   # what's blocking us, ranked
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone

import click
from rich.console import Console
from rich.table import Table

from .config import blocking_gaps, profile, settings
from .digest import deliver
from .models import Tender
from .qualify import gate_summary, passes_gate, qualify
from .sources import active_sources
from .store import Store

console = Console()
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("tender_radar")


def _store() -> Store:
    import os
    return Store(os.getenv("TENDER_RADAR_DB", settings()["storage"]["db_path"]))


@click.group()
def cli() -> None:
    ...


@cli.command()
@click.option("--days", default=None, type=int, help="Override lookback window.")
@click.option("--dry-run", is_flag=True, help="Skip Claude scoring; report the gate only.")
@click.option("--source", multiple=True, help="Limit to named sources, e.g. --source FTS")
def scan(days: int | None, dry_run: bool, source: tuple[str, ...]) -> None:
    cfg = settings()
    store = _store()
    run_id = store.start_run()
    since = datetime.now(timezone.utc) - timedelta(days=days) if days else None

    fetched: list[Tender] = []
    for src in active_sources():
        if source and src.name not in source:
            continue
        console.print(f"[cyan]fetching {src.name}…[/]")
        try:
            batch = list(src.fetch(since))
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]{src.name} failed: {exc}[/]")
            continue
        console.print(f"  {len(batch)} notices")
        fetched.extend(batch)

    # ---- stage 1: deterministic qualification -----------------------------
    qualified = [qualify(t) for t in fetched]
    new_or_changed: list[Tender] = []
    for t in qualified:
        if store.upsert(t) in {"new", "changed"}:
            new_or_changed.append(t)

    min_signals = cfg["scoring"]["gate_threshold"]
    candidates = [t for t in new_or_changed if passes_gate(t, min_signals)]
    console.print(
        f"[bold]{len(fetched)} fetched → {len(new_or_changed)} new/changed "
        f"→ {len(candidates)} through the gate[/]"
    )

    report = gate_summary(new_or_changed)

    if dry_run:
        rows = [
            {
                "score": 0, "title": t.title, "url": t.url, "buyer_name": t.buyer_name,
                "value_amount": t.value_amount, "value_currency": t.value_currency,
                "deadline": t.deadline.isoformat() if t.deadline else None,
                "score_reason": ", ".join(t.gate_signals[:5]), "source": t.source,
                "gate_signals": json.dumps(t.gate_signals),
            }
            for t in candidates[:40]
        ]
        deliver(rows, report)
        store.finish_run(run_id, fetched=len(fetched), new=len(new_or_changed), gated=len(candidates))
        return

    # ---- stage 2: Claude scoring ------------------------------------------
    from .scoring import Scorer

    scorer = Scorer()
    cap = cfg["scoring"]["max_scored_per_run"]
    scored = 0
    for t in candidates[:cap]:
        cached = store.cached_score(t)
        if cached:
            t.score, t.score_reason = cached
            continue
        scorer.score(t)
        store.save_score(t)
        scored += 1
        console.print(f"  [{t.score:>3}] {t.title[:70]}")

    threshold = cfg["scoring"]["shortlist_threshold"]
    rows = store.shortlist(threshold)
    deliver(rows, report)
    for r in rows:
        store.mark(r["key"], "digested_at")

    store.finish_run(
        run_id, fetched=len(fetched), new=len(new_or_changed),
        gated=len(candidates), scored=scored, shortlisted=len(rows),
    )

    auto = cfg["scoring"]["autodraft_threshold"]
    hot = [r for r in rows if r["score"] >= auto]
    if hot:
        console.print(f"\n[bold green]{len(hot)} tender(s) at or above the auto-draft threshold:[/]")
        for r in hot:
            console.print(f"  python -m tender_radar.cli draft {r['key']}   # {r['title'][:60]}")


@cli.command()
@click.argument("key")
@click.option("--no-documents", is_flag=True, help="Skip fetching attached tender documents.")
def draft(key: str, no_documents: bool) -> None:
    """Build a bid pack (.docx + .md) for one tender."""
    from .bid import BidDrafter, render_docx, render_markdown

    store = _store()
    row = store.get(key)
    if not row:
        raise click.ClickException(f"No tender with key {key}")

    t = Tender(
        source=row["source"], source_id=row["source_id"], ocid=row["ocid"],
        url=row["url"], title=row["title"], description="",
        buyer_name=row["buyer_name"], buyer_country=row["buyer_country"],
        cpv_codes=json.loads(row["cpv_codes"] or "[]"),
        value_amount=row["value_amount"], value_currency=row["value_currency"],
        deadline=datetime.fromisoformat(row["deadline"]) if row["deadline"] else None,
    )
    t.score, t.score_reason = row["score"], row["score_reason"]
    # Re-hydrate the full description from the stored raw payload if you kept it;
    # otherwise the drafter leans on the attached documents.

    console.print(f"[cyan]Drafting bid pack for:[/] {t.title}")
    pack = BidDrafter().build(t, with_documents=not no_documents)

    out = os.getenv("TENDER_RADAR_OUT", settings()["drafting"]["output_dir"])
    docx_path = render_docx(pack, out)
    md_path = render_markdown(pack, out)
    store.mark(key, "drafted_at")

    console.print(f"\n[bold]{pack.go_no_go}[/]")
    console.print(f"  requirements extracted : {len(pack.requirements)}")
    console.print(f"  unsupported            : {len(pack.gaps)}")
    console.print(f"  clarifications to ask  : {len(pack.clarifications)}")
    console.print(f"\n  {docx_path}\n  {md_path}")


@cli.command()
@click.argument("key")
def show(key: str) -> None:
    row = _store().get(key)
    if not row:
        raise click.ClickException(f"No tender with key {key}")
    for k in row.keys():
        console.print(f"[dim]{k:>18}[/] {row[k]}")


@cli.command("profile-check")
def profile_check() -> None:
    """Rank what is stopping us winning, using our own scan history."""
    p = profile()
    store = _store()

    console.print("\n[bold]Blocking gaps in the profile[/]")
    for c in blocking_gaps():
        console.print(f"  [red]✗[/] {c['name']} — {c.get('note', '')}")

    console.print("\n[bold]Frameworks[/]")
    for f in p["eligibility"]["frameworks"]:
        mark = "[green]✓[/]" if f.get("status") == "HELD" else "[red]✗[/]"
        console.print(f"  {mark} {f['name']}")

    console.print("\n[bold]Evidence library[/]")
    for e in p["evidence"]:
        pub = "public" if e.get("publishable") else "[yellow]not publishable[/]"
        ref = "reference OK" if not str(e.get("reference_contact", "")).startswith("TODO") else "[yellow]no named referee[/]"
        console.print(f"  {e['id']} {e['title'][:50]:<52} {pub}, {ref}")

    rows = store.conn.execute(
        "SELECT blockers FROM tenders WHERE blockers != '[]'"
    ).fetchall()
    if rows:
        counts: dict[str, int] = {}
        for r in rows:
            for b in json.loads(r["blockers"]):
                counts[b] = counts.get(b, 0) + 1
        table = Table(title="Observed blockers across all scanned tenders")
        table.add_column("Blocker", overflow="fold")
        table.add_column("Tenders lost", justify="right")
        for reason, count in sorted(counts.items(), key=lambda kv: -kv[1])[:20]:
            table.add_row(reason, str(count))
        console.print(table)


if __name__ == "__main__":
    cli()
