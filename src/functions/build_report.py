"""Lambda 14 - BuildAndStoreReport (reporting workflow)

Combines both statistics branches into the summary report and stores it in the reports
bucket (a different bucket from the registration uploads, so it can never trigger the
registration workflow):

  reports/<semester>/<yyyy>/<mm>/<dd>/registration-summary-<timestamp>.json
  reports/<semester>/<yyyy>/<mm>/<dd>/section-occupancy-<timestamp>.csv
  reports/<semester>/latest.json
"""
import csv
import io
import json

from common import config
from common.db import plain, s3
from common.step import log, lambda_step


@lambda_step("BUILD_REPORT")
def handler(event, context=None):
    regs, secs = event["statistics"]["registrations"], event["statistics"]["sections"]
    semester, report_time = event["semester"], event["reportTime"]
    cum, win = regs["cumulative"], regs["window"]

    report = {
        "reportType": "COURSE_REGISTRATION_SUMMARY",
        "semester": semester,
        "generatedAt": report_time,
        "executionId": event.get("executionId"),
        "reportingPeriod": {
            "description": "Cumulative totals for the whole semester registration period up to generatedAt, "
                           "plus the totals of the last scheduler interval",
            "windowStart": regs["windowStart"], "windowEnd": regs["windowEnd"],
        },
        "registrationRequests": {
            "totalProcessed": cum["totalProcessed"],
            "fullyApproved": cum["APPROVED"],
            "partiallyApproved": cum["PARTIALLY_APPROVED"],
            "rejected": cum["REJECTED"],
            "failedDueToSystemError": cum["FAILED"],
            "duplicateSubmissionsIgnored": regs["duplicateSubmissionsIgnored"],
            "notificationFailures": regs["notificationFailures"],
        },
        "lastIntervalRegistrationRequests": {
            "totalProcessed": win["totalProcessed"], "fullyApproved": win["APPROVED"],
            "partiallyApproved": win["PARTIALLY_APPROVED"], "rejected": win["REJECTED"],
            "failedDueToSystemError": win["FAILED"],
        },
        "courseSections": secs["sections"],
        "fullSections": secs["fullSections"],
        "totals": {"sections": secs["sectionCount"], "capacity": secs["totalCapacity"],
                   "enrolled": secs["totalEnrolled"], "overallOccupancyPercent": secs["overallOccupancyPercent"]},
        "notes": [],
    }
    if cum["totalProcessed"] == 0:
        report["notes"].append("No registration requests have been processed for this semester yet.")
    if win["totalProcessed"] == 0:
        report["notes"].append("No registration requests were processed during the last interval.")

    stamp = report_time.replace(":", "").replace("-", "").split(".")[0]
    day = report_time[:10].replace("-", "/")
    json_key = f"reports/{semester}/{day}/registration-summary-{stamp}.json"
    csv_key = f"reports/{semester}/{day}/section-occupancy-{stamp}.csv"

    body = json.dumps(plain(report), indent=2, ensure_ascii=False).encode()
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["courseId", "sectionId", "courseName", "capacity", "enrolledStudents",
                                             "remainingCapacity", "occupancyPercent", "isFull"])
    writer.writeheader()
    writer.writerows(secs["sections"])

    bucket = config.REPORTS_BUCKET
    s3().put_object(Bucket=bucket, Key=json_key, Body=body, ContentType="application/json")
    s3().put_object(Bucket=bucket, Key=csv_key, Body=buf.getvalue().encode(), ContentType="text/csv")
    s3().put_object(Bucket=bucket, Key=f"reports/{semester}/latest.json", Body=body, ContentType="application/json")
    log("REPORT_STORED", bucket=bucket, key=json_key, totalProcessed=cum["totalProcessed"])
    return {"bucket": bucket, "reportKey": json_key, "csvKey": csv_key,
            "totalProcessed": cum["totalProcessed"], "processedInLastInterval": win["totalProcessed"],
            "fullSections": secs["fullSections"]}
