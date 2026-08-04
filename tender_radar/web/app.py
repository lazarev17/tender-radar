"""Tender Radar web UI.

Server-rendered FastAPI + Jinja. No build step, no SPA, no API layer — one
process reading the same SQLite file the CLI writes. If you can run the CLI you
can run this.

Auth is HTTP Basic. That is adequate for a single-operator internal tool behind
HTTPS and inadequate for anything else; if more than a couple of people need
access, put it behind an identity proxy rather than growing this.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..config import blocking_gaps, profile, settings
from ..store import Store

HERE = Path(__file__).parent


async def _daily_scan_loop() -> None:
    """Run the scan once a day at SCAN_HOUR_UTC. One process, one database —
    simpler than a separate cron container, and the state stays consistent."""
    hour = os.getenv("SCAN_HOUR_UTC")
    if not hour:
        return
    hour = int(hour)
    days = int(os.getenv("SCAN_LOOKBACK_DAYS", "3"))
    while True:
        now = datetime.now(timezone.utc)
        target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        await asyncio.sleep((target - now).total_seconds())
        if JOBS.get("scan", {}).get("state") != "running":
            await _run("scan", ["scan", "--days", str(days)])


@asynccontextmanager
async def lifespan(_: "FastAPI"):
    task = asyncio.create_task(_daily_scan_loop())
    yield
    task.cancel()


app = FastAPI(title="Tender Radar", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
security = HTTPBasic()

# In-memory job state. Restarting the process loses it, which is fine — the
# work itself is committed to SQLite and the filesystem.
JOBS: dict[str, dict[str, Any]] = {}


def db_path() -> str:
    return os.getenv("TENDER_RADAR_DB", settings()["storage"]["db_path"])


def store() -> Store:
    return Store(db_path())


def auth(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    user = os.getenv("WEB_USER")
    password = os.getenv("WEB_PASSWORD")
    if not (user and password):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "WEB_USER and WEB_PASSWORD are not set. The dashboard will not "
            "serve unauthenticated — set both and restart.",
        )
    ok_user = secrets.compare_digest(credentials.username, user)
    ok_pass = secrets.compare_digest(credentials.password, password)
    if not (ok_user and ok_pass):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Incorrect username or password",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


# ---------------------------------------------------------------------------
# view helpers
# ---------------------------------------------------------------------------

def _row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["cpv_codes"] = json.loads(d.get("cpv_codes") or "[]")
    d["gate_signals"] = json.loads(d.get("gate_signals") or "[]")
    d["blockers"] = json.loads(d.get("blockers") or "[]")
    d["matched_evidence"] = json.loads(d.get("matched_evidence") or "[]")

    days = None
    if d.get("deadline"):
        try:
            dl = datetime.fromisoformat(d["deadline"])
            now = datetime.now(dl.tzinfo) if dl.tzinfo else datetime.now()
            days = (dl - now).days
        except ValueError:
            pass
    d["days"] = days

    # Status vocabulary the operator actually acts on — not database states.
    if d.get("decision") == "pass":
        d["status"] = "passed"
    elif d.get("decision") == "bid":
        d["status"] = "bidding"
    elif d["blockers"]:
        d["status"] = "blocked"
    elif days is not None and days < 0:
        d["status"] = "closed"
    elif days is not None and days <= 7:
        d["status"] = "closing"
    else:
        d["status"] = "open"
    return d


def _ctx(request: Request, **kw: Any) -> dict[str, Any]:
    return {"request": request, "now": datetime.now(timezone.utc), **kw}


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def board(request: Request, view: str = "shortlist", _: str = Depends(auth)):
    st = store()
    threshold = settings()["scoring"]["shortlist_threshold"]

    if view == "blocked":
        sql = "SELECT * FROM tenders WHERE blockers != '[]' ORDER BY deadline ASC"
        params: tuple = ()
    elif view == "bidding":
        sql = "SELECT * FROM tenders WHERE decision = 'bid' ORDER BY deadline ASC"
        params = ()
    elif view == "all":
        sql = "SELECT * FROM tenders ORDER BY COALESCE(score,-1) DESC, deadline ASC LIMIT 300"
        params = ()
    else:
        view = "shortlist"
        # Blocked tenders never belong here — they failed the gate, so a high
        # score on one is noise. They live under Rejected.
        sql = (
            "SELECT * FROM tenders WHERE score >= ? AND blockers = '[]' "
            "AND (decision IS NULL OR decision = 'bid') "
            "ORDER BY deadline ASC, score DESC"
        )
        params = (threshold,)

    rows = [_row(r) for r in st.conn.execute(sql, params).fetchall()]

    counts = dict(
        shortlist=st.conn.execute(
            "SELECT COUNT(*) c FROM tenders WHERE score >= ? AND blockers = '[]' "
            "AND (decision IS NULL OR decision='bid')",
            (threshold,),
        ).fetchone()["c"],
        blocked=st.conn.execute("SELECT COUNT(*) c FROM tenders WHERE blockers != '[]'").fetchone()["c"],
        bidding=st.conn.execute("SELECT COUNT(*) c FROM tenders WHERE decision='bid'").fetchone()["c"],
        all=st.conn.execute("SELECT COUNT(*) c FROM tenders").fetchone()["c"],
    )
    last_run = st.conn.execute(
        "SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()
    st.close()

    return templates.TemplateResponse(
        request=request, name="board.html", context=_ctx(request, rows=rows, view=view, counts=counts,
             last_run=dict(last_run) if last_run else None,
             job=JOBS.get("scan"), threshold=threshold),
    )


@app.get("/tender/{key}", response_class=HTMLResponse)
def detail(request: Request, key: str, _: str = Depends(auth)):
    st = store()
    row = st.conn.execute("SELECT * FROM tenders WHERE key = ?", (key,)).fetchone()
    st.close()
    if not row:
        raise HTTPException(404, "No tender with that reference")

    t = _row(row)
    ev = {e["id"]: e for e in profile().get("evidence", [])}
    matched = [ev[i] for i in t["matched_evidence"] if i in ev]

    out_dir = Path(os.getenv("TENDER_RADAR_OUT", settings()["drafting"]["output_dir"]))
    packs = sorted(out_dir.glob(f"*{t['source'].lower()}*")) if out_dir.exists() else []

    return templates.TemplateResponse(
        request=request, name="detail.html", context=_ctx(request, t=t, matched=matched, packs=[p.name for p in packs],
             job=JOBS.get(f"draft:{key}")),
    )


@app.post("/tender/{key}/decision")
def decide(key: str, decision: str = Form(...), _: str = Depends(auth)):
    if decision not in {"bid", "pass", "clear"}:
        raise HTTPException(400, "Decision must be bid, pass or clear")
    st = store()
    st.set_decision(key, None if decision == "clear" else decision)
    st.close()
    return RedirectResponse(f"/tender/{key}", status_code=303)


@app.get("/blockers", response_class=HTMLResponse)
def blockers(request: Request, _: str = Depends(auth)):
    st = store()
    rows = st.conn.execute("SELECT blockers FROM tenders WHERE blockers != '[]'").fetchall()
    st.close()

    counts: dict[str, int] = {}
    for r in rows:
        for b in json.loads(r["blockers"]):
            key = b.split(" — ")[0] if "£" in b or "days" in b else b
            counts[key] = counts.get(key, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    top = ranked[0][1] if ranked else 1

    p = profile()
    return templates.TemplateResponse(
        request=request, name="blockers.html", context=_ctx(request, ranked=ranked, top=top, total=len(rows),
             gaps=blocking_gaps(),
             certs=p["eligibility"]["certifications"],
             frameworks=p["eligibility"]["frameworks"],
             evidence=p["evidence"]),
    )


# ---------------------------------------------------------------------------
# jobs — long work never runs inside a request
# ---------------------------------------------------------------------------

async def _run(job_key: str, args: list[str]) -> None:
    JOBS[job_key] = {"state": "running", "started": datetime.now(timezone.utc), "log": ""}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "tender_radar.cli", *args,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    JOBS[job_key] = {
        "state": "done" if proc.returncode == 0 else "failed",
        "started": JOBS[job_key]["started"],
        "log": (out or b"").decode(errors="replace")[-6000:],
    }


@app.post("/scan")
async def start_scan(days: int = Form(3), _: str = Depends(auth)):
    if JOBS.get("scan", {}).get("state") == "running":
        return RedirectResponse("/", status_code=303)
    asyncio.create_task(_run("scan", ["scan", "--days", str(days)]))
    return RedirectResponse("/", status_code=303)


@app.post("/tender/{key}/draft")
async def start_draft(key: str, _: str = Depends(auth)):
    job_key = f"draft:{key}"
    if JOBS.get(job_key, {}).get("state") == "running":
        return RedirectResponse(f"/tender/{key}", status_code=303)
    asyncio.create_task(_run(job_key, ["draft", key]))
    return RedirectResponse(f"/tender/{key}", status_code=303)


@app.get("/healthz")
def healthz():
    try:
        st = store()
        st.conn.execute("SELECT 1").fetchone()
        st.close()
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, str(exc))
