"""Lambda 12 - AggregateRegistrations (reporting workflow, parallel branch 1)

Reads all *processed* registrations of the semester from the SemesterProcessedIndex GSI
(sparse index: only items that have processedAt, i.e. that reached a final status) and
returns cumulative semester totals plus the totals for the last reporting window.
"""
from datetime import datetime, timedelta

from boto3.dynamodb.conditions import Key

from common import config
from common.db import query_all, table
from common.step import lambda_step

STATUSES = ("APPROVED", "PARTIALLY_APPROVED", "REJECTED", "FAILED")


def _parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _empty():
    return {"totalProcessed": 0, **{s: 0 for s in STATUSES}}


@lambda_step("AGGREGATE_REGISTRATIONS")
def handler(event, context=None):
    semester = event["semester"]
    report_time = _parse(event["reportTime"])
    window_start = report_time - timedelta(minutes=int(event.get("windowMinutes") or 5))

    regs = query_all(table(config.REGISTRATIONS_TABLE), IndexName=config.REGISTRATIONS_SEMESTER_INDEX,
                     KeyConditionExpression=Key("semester").eq(semester))
    cumulative, window = _empty(), _empty()
    duplicates = notifications_failed = 0
    reasons = {}
    for r in regs:
        status = r.get("status")
        if status not in STATUSES:
            continue
        processed = _parse(r["processedAt"])
        if processed > report_time:
            continue  # processed after this report started; belongs to the next report
        for bucket in ([cumulative, window] if processed >= window_start else [cumulative]):
            bucket["totalProcessed"] += 1
            bucket[status] += 1
        duplicates += int(r.get("duplicateSubmissions", 0))
        if r.get("notificationStatus") == "FAILED":
            notifications_failed += 1
        if r.get("rejectionReason"):
            reasons[r["rejectionReason"]] = reasons.get(r["rejectionReason"], 0) + 1

    return {"semester": semester, "windowStart": window_start.isoformat().replace("+00:00", "Z"),
            "windowEnd": event["reportTime"], "cumulative": cumulative, "window": window,
            "duplicateSubmissionsIgnored": duplicates, "notificationFailures": notifications_failed,
            "registrationLevelRejectionReasons": reasons}
