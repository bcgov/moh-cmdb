"""Deliver the report: email through Amazon SES when configured, else save to a file."""
import os
from datetime import datetime


def send_report(report, recipients=None, sender=None, region=None, outdir="reports"):
    recipients = [r.strip() for r in (recipients or []) if r.strip()]
    if recipients and sender:
        import boto3  # available by default in the Lambda Python runtime
        ses = boto3.client("ses", region_name=region)
        ses.send_email(
            Source=sender,
            Destination={"ToAddresses": recipients},
            Message={"Subject": {"Data": report["subject"]},
                     "Body": {"Text": {"Data": report["text"]}, "Html": {"Data": report["html"]}}},
        )
        return f"emailed {', '.join(recipients)}"
    os.makedirs(outdir, exist_ok=True)
    path = os.path.join(outdir, f"report-{datetime.now():%Y%m%d-%H%M%S}.html")
    with open(path, "w") as f:
        f.write(report["html"])
    return f"no email configured; report saved to {path}"
