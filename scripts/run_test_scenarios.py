#!/usr/bin/env python3
"""Run the mandatory test scenarios against the DEPLOYED stack and record actual results.

Every scenario is started the real way: the file is uploaded to s3://<requests-bucket>/incoming/,
EventBridge starts the workflow, and the script polls DynamoDB until the registration
reaches a final status. Results are written to tests/results/aws-test-results.md.

usage:
  python scripts/seed_database.py --stack course-reg --reset      # fresh data first
  python scripts/run_test_scenarios.py --stack course-reg [--region eu-central-1] [--skip-report]
"""
import argparse
import datetime
import json
import pathlib
import time

import boto3
from boto3.dynamodb.conditions import Key

ROOT = pathlib.Path(__file__).resolve().parent.parent
REG_DIR = ROOT / "tests" / "registrations"
FINAL = {"APPROVED", "PARTIALLY_APPROVED", "REJECTED", "FAILED"}


class Ctx:
    def __init__(self, stack, region):
        session = boto3.session.Session(region_name=region)
        outputs = {o["OutputKey"]: o["OutputValue"] for o in
                   session.client("cloudformation").describe_stacks(StackName=stack)["Stacks"][0]["Outputs"]}
        self.bucket, self.reports = outputs["RequestsBucket"], outputs["ReportsBucketName"]
        self.s3, self.sfn = session.client("s3"), session.client("stepfunctions")
        ddb = session.resource("dynamodb")
        self.t = {n: ddb.Table(f"{stack}-{n}") for n in
                  ("Registrations", "RegistrationItems", "CourseSections", "Enrollments")}
        self.rows = []

    def upload(self, filename, key=None):
        key = key or f"incoming/{filename}"
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=(REG_DIR / filename).read_bytes(),
                           ContentType="application/json")
        return key

    def wait(self, rid, timeout=180, cond=None):
        cond = cond or (lambda r: r.get("status") in FINAL and r.get("notificationStatus") != "PENDING")
        end = time.time() + timeout
        while time.time() < end:
            item = self.t["Registrations"].get_item(Key={"registrationId": rid}).get("Item")
            if item and cond(item):
                return item
            time.sleep(3)
        raise TimeoutError(f"{rid} did not finish in {timeout}s")

    def items(self, rid):
        resp = self.t["RegistrationItems"].query(KeyConditionExpression=Key("registrationId").eq(rid))
        return {i["itemKey"]: (i["registrationStatus"], i["rejectionReason"]) for i in resp["Items"]}

    def count(self, course, sec):
        return int(self.t["CourseSections"].get_item(
            Key={"courseId": course, "sectionKey": f"2026-FALL#{sec}"})["Item"]["enrolledCount"])

    def execution(self, reg):
        arn = reg.get("failedExecutionId") or reg.get("executionId")
        try:
            return self.sfn.describe_execution(executionArn=arn)["status"]
        except Exception:  # noqa: BLE001
            return "?"

    def record(self, test, scenario, expected, actual, ok):
        self.rows.append((test, scenario, expected, actual, "PASS" if ok else "FAIL"))
        print(f"[{'PASS' if ok else 'FAIL'}] {test}: {actual}")


def simple(ctx, test, scenario, file, rid, expected, check):
    ctx.upload(file)
    reg = ctx.wait(rid)
    it = ctx.items(rid)
    ctx.record(test, scenario, expected, f'{reg["status"]} ({reg.get("rejectionReason", "")}) {it} exec={ctx.execution(reg)}',
               check(reg, it))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stack", required=True)
    ap.add_argument("--region")
    ap.add_argument("--skip-report", action="store_true")
    args = ap.parse_args()
    ctx = Ctx(args.stack, args.region)
    started = datetime.datetime.now(datetime.timezone.utc)

    before = {k: ctx.count(*k) for k in [("SE4458", "01"), ("SE3355", "02"), ("SE4402", "01")]}
    simple(ctx, "T1", "Valid registration request", "T01_valid_registration.json", "REG-1001",
           "APPROVED, persisted", lambda r, i: r["status"] == "APPROVED" and len(i) == 3)
    after = {k: ctx.count(*k) for k in before}
    ctx.record("T12", "Successful registration updates enrolment and capacity", "+1 per approved section",
               f"before={before} after={after}", all(after[k] == before[k] + 1 for k in before))

    simple(ctx, "T2a", "Inactive student", "T02a_inactive_student.json", "REG-1002", "REJECTED",
           lambda r, i: r["status"] == "REJECTED")
    simple(ctx, "T2b", "Unknown student", "T02b_unknown_student.json", "REG-1022", "REJECTED",
           lambda r, i: r["status"] == "REJECTED")
    ctx.upload("T02c_malformed_request.json")
    time.sleep(20)
    invalid = [x for x in ctx.t["Registrations"].scan()["Items"] if x["registrationId"].startswith("INVALID-")]
    ctx.record("T2c", "Malformed JSON", "REJECTED (INVALID_REQUEST)",
               str([(x["registrationId"], x["status"], x.get("rejectionReason")) for x in invalid]),
               any(x.get("rejectionReason") == "INVALID_REQUEST" for x in invalid))
    simple(ctx, "T3", "Outstanding tuition", "T03_outstanding_tuition.json", "REG-1003", "REJECTED (TUITION_OUTSTANDING)",
           lambda r, i: r.get("rejectionReason") == "TUITION_OUTSTANDING")
    simple(ctx, "T4", "Prerequisite not satisfied", "T04_prerequisite_not_satisfied.json", "REG-1004",
           "SE4458 rejected, SE3354 approved", lambda r, i: i["SE4458#01"][1] == "PREREQUISITE_NOT_SATISFIED")
    simple(ctx, "T5", "Section full", "T05_section_full.json", "REG-1005", "SE4475 SECTION_FULL",
           lambda r, i: i["SE4475#01"][1] == "SECTION_FULL")
    simple(ctx, "T6", "Multiple courses", "T06_multiple_courses.json", "REG-1006", "6 items evaluated, PARTIALLY_APPROVED",
           lambda r, i: len(i) == 6 and r["status"] == "PARTIALLY_APPROVED")
    simple(ctx, "T7a", "Timetable conflict within request", "T07a_timetable_conflict_in_request.json", "REG-1007",
           "SE3308 TIMETABLE_CONFLICT", lambda r, i: i["SE3308#01"][1] == "TIMETABLE_CONFLICT")
    simple(ctx, "T7b", "Timetable conflict with existing enrolment", "T07b_timetable_conflict_with_existing.json",
           "REG-1017", "SE3308 TIMETABLE_CONFLICT", lambda r, i: i["SE3308#01"][1] == "TIMETABLE_CONFLICT")
    simple(ctx, "T8", "Credit limit exceeded", "T08_credit_limit_exceeded.json", "REG-1008",
           "SE3354 CREDIT_LIMIT_EXCEEDED", lambda r, i: i["SE3354#01"][1] == "CREDIT_LIMIT_EXCEEDED")
    simple(ctx, "T9", "Temporary failure + retry", "T09_transient_failure_retry.json", "REG-1009",
           "APPROVED after retries", lambda r, i: r["status"] == "APPROVED" and int(r.get("faultAttempts_CHECK_TUITION", 0)) == 3)
    simple(ctx, "T10", "Permanent failure", "T10_permanent_failure.json", "REG-1010", "FAILED, execution FAILED",
           lambda r, i: r["status"] == "FAILED" and r.get("failedStep") == "CHECK_TUITION")

    ctx.upload("T11_duplicate_request.json")
    ctx.wait("REG-1011")
    c1 = ctx.count("SE3354", "01")
    ctx.upload("T11_duplicate_request.json", key="incoming/T11_duplicate_request_again.json")
    reg = ctx.wait("REG-1011", cond=lambda r: int(r.get("duplicateSubmissions", 0)) >= 1)
    time.sleep(5)
    c2 = ctx.count("SE3354", "01")
    ctx.record("T11", "Duplicate registration request", "ignored, no capacity change",
               f'duplicates={reg["duplicateSubmissions"]}, SE3354-01 {c1}->{c2}', c1 == c2)

    ctx.upload("T14a_last_seat_student_A.json")
    ctx.upload("T14b_last_seat_student_B.json")
    a, b = ctx.wait("REG-1014"), ctx.wait("REG-1015")
    statuses = sorted([a["status"], b["status"]])
    ctx.record("T14", "Two students, last seat (simultaneous upload)", "one APPROVED, one REJECTED",
               f'A={a["status"]} B={b["status"]} SE4410-01={ctx.count("SE4410", "01")}/20', statuses == ["APPROVED", "REJECTED"])
    simple(ctx, "T15", "Notification failure", "T15_notification_failure.json", "REG-1016",
           "APPROVED, notification FAILED",
           lambda r, i: r["status"] == "APPROVED" and r.get("notificationStatus") == "FAILED")

    if not args.skip_report:
        print("waiting for the scheduled report (up to 7 minutes)...")
        key = "reports/2026-FALL/latest.json"
        deadline = time.time() + 420
        ok, detail = False, "no report"
        while time.time() < deadline:
            try:
                head = ctx.s3.head_object(Bucket=ctx.reports, Key=key)
                if head["LastModified"] > started:
                    rep = json.loads(ctx.s3.get_object(Bucket=ctx.reports, Key=key)["Body"].read())
                    ok, detail = True, f'{key} generatedAt={rep["generatedAt"]} totals={rep["registrationRequests"]}'
                    break
            except ctx.s3.exceptions.ClientError:
                pass
            time.sleep(15)
        ctx.record("T13", "Scheduled workflow execution", "report generated automatically in S3", detail, ok)

    out = ROOT / "tests" / "results" / "aws-test-results.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# AWS test results ({args.stack}, {started:%Y-%m-%d %H:%M} UTC)", "",
             "| Test | Scenario | Expected | Actual | Result |", "|---|---|---|---|---|"]
    lines += [f"| {t} | {s} | {e} | {a.replace('|', '/')} | {r} |" for t, s, e, a, r in ctx.rows]
    out.write_text("\n".join(lines) + "\n")
    print(f"\nwritten {out}")


if __name__ == "__main__":
    main()
