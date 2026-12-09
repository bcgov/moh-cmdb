"""AWS Lambda entry point: S3 'object created' event -> process CSV -> email report.

Environment variables:
  CMDB_URL            CMDBuild REST base URL (.../services/rest/v3)
  CMDB_SECRET_ARN     Secrets Manager secret holding {"username": "...", "password": "..."}
                      (for local testing CMDB_USER / CMDB_PASSWORD are used instead)
  REPORT_RECIPIENTS   comma-separated email addresses
  REPORT_SENDER       SES-verified sender address
  ALLOW_CREATE        'true' (default) creates unknown servers; otherwise they are skipped
  PROFILE             optional: force a mapping profile (cmdb_server | server | infra_server | server_nic)
  PROCESSED_PREFIX    if set (e.g. 'processed/'), successfully handled files are moved there
"""
import json
import os
import traceback
import urllib.parse

from .client import CmdbClient
from .mapping import PROFILES
from .notify import send_report
from .processor import process
from .report import build_report


def _credentials():
    arn = os.environ.get("CMDB_SECRET_ARN")
    if arn:
        import boto3
        secret = json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=arn)["SecretString"])
        return secret["username"], secret["password"]
    return os.environ["CMDB_USER"], os.environ["CMDB_PASSWORD"]


def _profile_for(key):
    """PROFILE env var wins; else the production server profile (cmdb_server)."""
    name = os.environ.get("PROFILE") or "cmdb_server"
    if name not in PROFILES:
        raise ValueError(f"unknown profile {name!r}")
    return name


def _notify(report, s3=None, bucket=None, name="report"):
    """Email via SES when REPORT_SENDER and REPORT_RECIPIENTS are set; otherwise write the HTML report to
    s3://<bucket>/<REPORTS_PREFIX><timestamp>-<name>.html (when REPORTS_PREFIX is set) and log the counts."""
    sender = os.environ.get("REPORT_SENDER")
    recipients = [r for r in os.environ.get("REPORT_RECIPIENTS", "").split(",") if r.strip()]
    if sender and recipients:
        return send_report(report, recipients, sender, outdir="/tmp")
    print(f"{report['subject']} counts={report.get('counts')}")
    prefix = os.environ.get("REPORTS_PREFIX")
    if s3 and bucket and prefix:
        from datetime import datetime, timezone
        key = f"{prefix}{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{name}.html"
        s3.put_object(Bucket=bucket, Key=key, Body=report["html"].encode("utf-8"), ContentType="text/html")
        return f"report written to s3://{bucket}/{key}"
    return "no email or reports prefix configured; report only logged"


def _failure_report(source, exc):
    text = (f"The CMDB server import FAILED for {source}.\n\nNo further processing was done for this file.\n\n"
            f"Error: {exc}\n\n{traceback.format_exc()}")
    return {"subject": f"[CMDB] server import FAILED - {source}", "text": text,
            "html": "<pre>" + text.replace("&", "&amp;").replace("<", "&lt;") + "</pre>", "counts": {}}


def lambda_handler(event, context):
    import boto3
    s3 = boto3.client("s3")
    out = []
    for rec in event.get("Records", []):
        bucket = rec["s3"]["bucket"]["name"]
        key = urllib.parse.unquote_plus(rec["s3"]["object"]["key"])
        source = f"s3://{bucket}/{key}"
        try:
            user, password = _credentials()
            client = CmdbClient(os.environ["CMDB_URL"], user, password)
            text = s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8-sig")
            profile = _profile_for(key)
            results = process(client, text, profile=profile,
                              allow_create=os.environ.get("ALLOW_CREATE", "true").lower() == "true")
            report = build_report(results, f"{source} [{profile}]")
        except Exception as exc:
            _notify(_failure_report(source, exc), s3, bucket, "FAILED-" + key.rsplit("/", 1)[-1])   # tell the team, then let Lambda record the failure
            raise
        status = _notify(report, s3, bucket, key.rsplit("/", 1)[-1])

        prefix = os.environ.get("PROCESSED_PREFIX")
        if prefix:
            dest = prefix + key.split("/", 1)[-1]
            s3.copy_object(Bucket=bucket, Key=dest, CopySource={"Bucket": bucket, "Key": key})
            s3.delete_object(Bucket=bucket, Key=key)
        out.append({"file": key, "counts": report["counts"], "notify": status})
    return {"processed": out}
