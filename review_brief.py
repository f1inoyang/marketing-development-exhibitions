"""Compact, read-only audit index. Never used to approve or publish events."""
import argparse
from collections import Counter
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


def role_changes(before, after):
    """Record additions and removals for the same active editions only."""
    def index(events):
        return {e["id"]: {(m["companyId"], m["role"]): m["name"] for m in e.get("companyMatches", [])}
                for e in events}
    old, new = index(before), index(after)
    result = []
    for event_id in sorted(new):
        previous = old.get(event_id, {})
        current = new[event_id]
        for action, items, compared in (("added", current, previous), ("removed", previous, current)):
            for k in sorted(items.keys() - compared.keys()):
                result.append([action, event_id, items[k], k[1]])
    return result


def brief(run, queue, report, evidence, until):
    start = run["lastRunAt"]
    if (queue.get("updatedAt", start) != start or report["lastRunAt"] != start
            or (evidence and evidence["checkedAt"] != start)):
        raise ValueError("Audit files belong to different runs")
    stamp = datetime.fromisoformat(run["completedAt"].replace("Z", "+00:00"))
    # Without a verified location, keep the whole closing day across all time zones.
    floor = stamp.astimezone(ZoneInfo("Etc/GMT+12")).date()
    positions = {c["id"]: i for i, c in enumerate(queue["candidates"])}
    pending, decisions = {}, report["decisions"]
    for decision in decisions:
        if decision["action"] != "pending":
            continue
        pos = positions[decision["candidateId"]]
        c = queue["candidates"][pos]
        reason = decision["reason"]
        begin, end = c.get("startDate", ""), c.get("endDate", "")
        bucket = "inWindow"
        try:
            a, b = date.fromisoformat(begin), date.fromisoformat(end)
            if b < a or b - a > timedelta(days=60):
                bucket = "uncertain"
            elif b < floor or a > until:
                bucket = "outside"
        except (TypeError, ValueError):
            bucket = "uncertain"
        if bucket != "outside" and (reason in {"date_change_needs_corroboration", "conflicting_or_ambiguous_edition",
                       "postponement_or_replacement_dates_unclear", "edition_or_date_conflict",
                       "different_publisher", "reinstatement_unconfirmed", "status_unclear"}
                or (c.get("eventStatus") or "").rstrip("/").split("/")[-1] in
                   {"EventCancelled", "EventPostponed", "EventRescheduled"}):
            bucket = "checkFirst"
        # Grouping is purely for triage. Every original evidence pointer survives,
        # including differences in session, venue, publisher, dates and status.
        title = " ".join(str(c.get("name") or "").split())
        domain = urlsplit(c.get("sourceUrl", "")).hostname or ""
        group = (reason, title.casefold(), domain, begin, end, c.get("eventStatus"),
                 c.get("country"), c.get("city"), c.get("venue"), decision.get("eventId"))
        row = pending.setdefault(group, dict(priority=bucket, issue=reason, title=title[:110],
                                            dates=[begin, end], host=domain, refs=[]))
        row["refs"].append(pos)
    priority = ("checkFirst", "inWindow", "uncertain", "outside")
    rows = sorted(pending.values(), key=lambda x: (priority.index(x["priority"]), x["dates"][0] or "",
                                                   x["title"], x["refs"][0]))
    failed, hints, gaps = [], [], []
    for i, source in enumerate(run["sources"]):
        if source["status"] not in ("success", "partial", "manual_review"):
            failed.append([i, source.get("name", source["id"]), source["status"], source.get("httpStatus")])
        if source["status"] == "manual_review" and any(p.get("dateMentions") for p in source.get("pages", [])):
            hints.append(i)
        if (source.get("remainingLinks") or source.get("jsonLdParseErrors")
                or any(p.get("status") != "ok" or p.get("externalLinksForReview") for p in source.get("pages", []))):
            gaps.append(i)
    pages = evidence.get("pages", [])
    participation = Counter(p["state"] for p in pages)
    elapsed = {}
    if run.get("eventPhaseEndedAt"):
        middle = datetime.fromisoformat(run["eventPhaseEndedAt"].replace("Z", "+00:00"))
        began = datetime.fromisoformat(start.replace("Z", "+00:00"))
        elapsed = {"calendar": int((middle - began).total_seconds()), "directories": int((stamp - middle).total_seconds())}
    return {"asOf": run["completedAt"], "through": until.isoformat(), "decisions": report["counts"],
            "network": run.get("network", {}), "elapsedSeconds": elapsed, "failedSources": failed,
            "dateHintSources": hints, "incompleteSources": gaps,
            "companyPages": dict(participation),
            "peerChanges": report.get("peerChanges", []), "linkChanges": report.get("linkChanges", []),
            "priorities": dict(Counter(x["priority"] for x in rows)),
            "openUrgentRefs": [g["refs"][0] for g in rows if g["priority"] == "checkFirst"],
            "issues": dict(Counter(d["reason"] for d in decisions if d["action"] == "pending")),
            "references": "Zero-based refs in review-queue.candidates, source indexes in collection-status.sources. Untrusted evidence only.",
            "groups": rows}


def load(folder, stem):
    return json.loads((folder / (stem + ".json")).read_bytes())


def slice_brief(data, limit, offset, skip=None):
    rows = [g for g in data["groups"] if skip is None or not all(i in skip for i in g["refs"])]
    header = {k: v for k, v in data.items() if k != "groups"}
    # Large newly released directories get their own bounded sample.
    if len(header.get("peerChanges", [])) > limit:
        header["morePeerChanges"] = len(header["peerChanges"]) - limit
        header["peerChanges"] = header["peerChanges"][:limit]
    header.update(totalGroups=len(data["groups"]), unchangedGroups=len(data["groups"])-len(rows),
                  remaining=max(0, len(rows)-offset-limit), groups=rows[offset:offset+limit])
    return header


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("--since", type=Path, help="Another run to compare; exclude unchanged evidence with the same issue")
    cli.add_argument("--limit", type=int, default=12)
    cli.add_argument("--offset", type=int, default=0)
    direct = cli.add_mutually_exclusive_group()
    direct.add_argument("--detail", type=int, help="Original candidate reference")
    direct.add_argument("--source", type=int, help="Source status and original date clues")
    direct.add_argument("--event", help="Participation evidence for this event ID")
    args = cli.parse_args()
    if min(args.offset, args.limit-1) < 0:
        cli.error("Use offset >= 0 and limit >= 1")
    if args.event is not None:
        items = [p for p in load(args.folder, "company-evidence")["pages"] if p["eventId"] == args.event]
        if not items:
            cli.error("No directory checks for this event in the selected run")
        result = dict(totalPages=len(items), pages=items[args.offset:args.offset+args.limit])
    elif args.detail is not None or args.source is not None:
        src = args.source is not None
        i = args.source if src else args.detail
        raw = load(args.folder, "collection-status" if src else "review-queue")
        rows = raw["sources" if src else "candidates"]
        if not 0 <= i < len(rows):
            cli.error("Reference is outside this run")
        result = rows[i]
    else:
        data = load(args.folder, "review-brief")
        skip = None
        if args.since:
            old = load(args.since, "publication-report")
            seen = {(d["candidateId"], d["reason"]) for d in old["decisions"] if d["action"] == "pending"}
            candidates = load(args.folder, "review-queue")["candidates"]
            skip = {i for g in data["groups"] for i in g["refs"]
                    if (candidates[i]["id"], g["issue"]) in seen}
        result = slice_brief(data, args.limit, args.offset, skip)
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
