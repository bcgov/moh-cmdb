"""Build the run report (plain text + HTML) from processor results."""
import html
from collections import Counter
from datetime import datetime, timezone

ORDER = ["created", "updated", "unchanged", "skipped", "error",
         "would_create", "would_update"]


def _fmt(v):
    return "(empty)" if v in (None, "") else str(v)


def build_report(results, source, dry_run=False):
    counts = Counter(r.action for r in results)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    title = f"CMDB server import {'DRY RUN ' if dry_run else ''}- {source}"
    summary = ", ".join(f"{counts[a]} {a.replace('_', ' ')}" for a in ORDER if counts[a]) or "no rows"
    problems = counts["error"]
    subject = f"[CMDB] {title}: {summary}" + (" (ERRORS)" if problems else "")

    lines = [title, f"Run: {stamp}", f"Rows processed: {len(results)}", f"Result: {summary}", ""]
    for action in ORDER:
        group = [r for r in results if r.action == action and action != "unchanged"]
        if not group:
            continue
        lines.append(f"== {action.replace('_', ' ').upper()} ({len(group)}) ==")
        for r in group:
            lines.append(f"  row {r.row}  {r.key}" + (f"  - {r.detail}" if r.detail else ""))
            if action != "created" and action != "would_create":
                for a, (old, new) in r.changes.items():
                    lines.append(f"      {a}: {_fmt(old)} -> {_fmt(new)}")
        lines.append("")
    text = "\n".join(lines)

    rows = []
    for r in results:
        if r.action == "unchanged":
            continue
        ch = "<br>".join(f"{html.escape(a)}: {html.escape(_fmt(o))} &rarr; <b>{html.escape(_fmt(n))}</b>"
                         for a, (o, n) in r.changes.items())
        rows.append(f"<tr><td>{r.row}</td><td>{html.escape(r.key)}</td>"
                    f"<td>{r.action.replace('_', ' ')}</td><td>{ch}{html.escape(r.detail)}</td></tr>")
    body = (f"<h3>{html.escape(title)}</h3><p>{html.escape(stamp)} &middot; {html.escape(summary)}</p>"
            "<table border='1' cellpadding='4' cellspacing='0'>"
            "<tr><th>Row</th><th>Server</th><th>Action</th><th>Details</th></tr>"
            + "".join(rows) + "</table>")
    return {"subject": subject, "text": text, "html": body, "counts": dict(counts)}
