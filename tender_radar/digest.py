"""Digest output. Console by default; SMTP when you want it in your inbox."""

from __future__ import annotations

import json
import os
import smtplib
from datetime import datetime
from email.message import EmailMessage
from typing import Any, Sequence

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .config import settings

console = Console()


def _band(score: int) -> str:
    if score >= 85:
        return "bold green"
    if score >= 70:
        return "green"
    if score >= 55:
        return "yellow"
    return "dim"


def render_console(rows: Sequence[Any], gate_report: dict[str, int] | None = None) -> None:
    if not rows:
        console.print(Panel("No new qualifying tenders.", style="dim"))
    else:
        table = Table(title=f"Tender Radar — {datetime.now():%d %b %Y}", show_lines=True)
        table.add_column("Score", justify="right", width=6)
        table.add_column("Title", overflow="fold", max_width=52)
        table.add_column("Buyer", overflow="fold", max_width=24)
        table.add_column("Value", justify="right", width=12)
        table.add_column("Due", justify="right", width=12)
        table.add_column("Why", overflow="fold", max_width=40)

        for r in rows:
            deadline = r["deadline"][:10] if r["deadline"] else "—"
            value = f"{r['value_amount']:,.0f} {r['value_currency'] or ''}" if r["value_amount"] else "—"
            table.add_row(
                f"[{_band(r['score'])}]{r['score']}[/]",
                f"{r['title']}\n[dim]{r['url']}[/dim]",
                r["buyer_name"] or "—",
                value,
                deadline,
                r["score_reason"] or "",
            )
        console.print(table)

    if gate_report:
        gt = Table(title="Why tenders were filtered out", show_header=True)
        gt.add_column("Reason", overflow="fold")
        gt.add_column("Count", justify="right")
        for reason, count in list(gate_report.items())[:15]:
            gt.add_row(reason, str(count))
        console.print(gt)
        console.print(
            "[dim]Reasons naming a certification or framework are fixable. "
            "Fix the one at the top of this list first.[/dim]"
        )


def _html(rows: Sequence[Any]) -> str:
    cards = []
    for r in rows:
        signals = ", ".join(json.loads(r["gate_signals"] or "[]")[:6])
        cards.append(f"""
<div style="border-left:4px solid #2b6cb0;padding:10px 14px;margin:0 0 16px">
  <div style="font-size:13px;color:#666">{r['source']} &middot; score <b>{r['score']}</b>/100</div>
  <div style="font-size:16px;font-weight:600;margin:4px 0">
    <a href="{r['url']}" style="color:#1a365d;text-decoration:none">{r['title']}</a></div>
  <div style="font-size:13px;color:#444">{r['buyer_name'] or ''}</div>
  <div style="font-size:13px;color:#444">
    {f"{r['value_amount']:,.0f} {r['value_currency'] or ''}" if r['value_amount'] else 'value not stated'}
    &middot; due {r['deadline'][:10] if r['deadline'] else 'not stated'}</div>
  <div style="font-size:13px;margin-top:6px">{r['score_reason'] or ''}</div>
  <div style="font-size:11px;color:#888;margin-top:4px">{signals}</div>
</div>""")

    return f"""<html><body style="font-family:-apple-system,Segoe UI,sans-serif;max-width:680px">
<h2 style="margin-bottom:2px">Tender Radar</h2>
<div style="color:#666;font-size:13px;margin-bottom:20px">
  {len(rows)} qualifying {'opportunity' if len(rows) == 1 else 'opportunities'} &middot;
  {datetime.now():%d %B %Y}</div>
{''.join(cards)}
</body></html>"""


def send_email(rows: Sequence[Any]) -> None:
    if not rows:
        return
    cfg = settings()["digest"]["email"]
    user = os.getenv("SMTP_USER")
    password = os.getenv("SMTP_PASSWORD")
    if not (user and password):
        console.print("[yellow]SMTP_USER/SMTP_PASSWORD not set — falling back to console.[/]")
        render_console(rows)
        return

    msg = EmailMessage()
    msg["Subject"] = f"Tender Radar — {len(rows)} opportunit{'y' if len(rows) == 1 else 'ies'}"
    msg["From"] = cfg["from"]
    msg["To"] = cfg["to"]
    msg.set_content("\n\n".join(f"[{r['score']}] {r['title']} — {r['url']}" for r in rows))
    msg.add_alternative(_html(rows), subtype="html")

    with smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"]) as smtp:
        smtp.starttls()
        smtp.login(user, password)
        smtp.send_message(msg)


def deliver(rows: Sequence[Any], gate_report: dict[str, int] | None = None) -> None:
    mode = settings()["digest"].get("mode", "console")
    if mode == "email":
        send_email(rows)
    render_console(rows, gate_report)
