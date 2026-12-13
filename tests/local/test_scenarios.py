"""Local end-to-end tests: real ASL definitions + real Lambda code + moto (mocked DynamoDB/S3).

    pip install -r tests/requirements.txt
    pytest -q tests/local            (writes tests/results/local-test-results.md)

These complement - they do not replace - the AWS test run (scripts/run_test_scenarios.py).
"""
import importlib
import json
import os
import pathlib
import sys

import boto3
import pytest
import yaml
from moto import mock_aws

ROOT = pathlib.Path(__file__).resolve().parents[2]
STACK = "local"
REQ_BUCKET, REP_BUCKET = "local-requests", "local-reports"

os.environ.update({
    "AWS_DEFAULT_REGION": "eu-central-1", "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test",
    "ACTIVE_SEMESTERS": "2026-FALL", "ENABLE_FAULT_INJECTION": "true",
    "REQUESTS_BUCKET": REQ_BUCKET, "REPORTS_BUCKET": REP_BUCKET,
})
TABLE_ENV = {"StudentsTable": "STUDENTS_TABLE", "CoursesTable": "COURSES_TABLE", "CourseSectionsTable": "SECTIONS_TABLE",
             "PrerequisitesTable": "PREREQUISITES_TABLE", "AcademicHistoryTable": "ACADEMIC_HISTORY_TABLE",
             "RegistrationsTable": "REGISTRATIONS_TABLE", "RegistrationItemsTable": "REGISTRATION_ITEMS_TABLE",
             "EnrollmentsTable": "ENROLLMENTS_TABLE", "StudentTermStatusTable": "STUDENT_TERM_TABLE"}


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: (
    loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else
    loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else loader.construct_mapping(node)))

TEMPLATE = yaml.load((ROOT / "template.yaml").read_text(), Loader=_Loader)
TABLES = {lid: r["Properties"] for lid, r in TEMPLATE["Resources"].items() if r["Type"] == "AWS::DynamoDB::Table"}
for lid, props in TABLES.items():
    os.environ[TABLE_ENV[lid]] = props["TableName"].replace("${AWS::StackName}", STACK)

sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests" / "local"))
sys.path.insert(0, str(ROOT / "scripts"))
from asl_runner import Runner  # noqa: E402

FUNCTIONS = {lid[:-len("Function")]: r["Properties"]["Handler"]
             for lid, r in TEMPLATE["Resources"].items() if r["Type"] == "AWS::Serverless::Function"}
RESULTS = []
RUN_COUNTER = iter(range(1, 10_000))


def _handlers():
    out = {}
    for name, handler in FUNCTIONS.items():
        module, fn = handler.rsplit(".", 1)
        out["${%sFunctionArn}" % name] = getattr(importlib.import_module(module), fn)
    return out


def _definition(file, subs):
    text = (ROOT / "statemachines" / file).read_text()
    for k, v in subs.items():
        text = text.replace("${%s}" % k, v)
    return json.loads(text)


@pytest.fixture(scope="module")
def env():
    with mock_aws():
        ddb = boto3.resource("dynamodb")
        for props in TABLES.values():
            kwargs = {"TableName": props["TableName"].replace("${AWS::StackName}", STACK),
                      "KeySchema": props["KeySchema"], "AttributeDefinitions": props["AttributeDefinitions"],
                      "BillingMode": "PAY_PER_REQUEST"}
            if props.get("GlobalSecondaryIndexes"):
                kwargs["GlobalSecondaryIndexes"] = props["GlobalSecondaryIndexes"]
            ddb.create_table(**kwargs)
        s3 = boto3.client("s3")
        for b in (REQ_BUCKET, REP_BUCKET):
            s3.create_bucket(Bucket=b, CreateBucketConfiguration={"LocationConstraint": "eu-central-1"})
        import seed_database
        seed_database.main(["--stack", STACK])
        handlers = _handlers()
        reg = _definition("registration_workflow.asl.json", {"RegistrationsTableName": os.environ["REGISTRATIONS_TABLE"]})
        rep = _definition("reporting_workflow.asl.json", {})
        yield {"ddb": ddb, "s3": s3, "handlers": handlers, "reg": reg, "rep": rep}
    _write_report()


def upload_and_run(env, filename, key=None):
    key = key or f"incoming/{filename}"
    env["s3"].put_object(Bucket=REQ_BUCKET, Key=key, Body=(ROOT / "tests" / "registrations" / filename).read_bytes())
    # Same input shape that the EventBridge InputTransformer produces
    event = {"bucket": REQ_BUCKET, "key": key, "eTag": "x", "size": 1, "eventId": "e", "eventTime": "t"}
    runner = Runner(env["reg"], env["handlers"])
    return runner.start(event, name=f'{filename.split("_")[0]}-{next(RUN_COUNTER)}')


def registration(env, rid):
    return env["ddb"].Table(os.environ["REGISTRATIONS_TABLE"]).get_item(Key={"registrationId": rid}).get("Item", {})


def items(env, rid):
    resp = env["ddb"].Table(os.environ["REGISTRATION_ITEMS_TABLE"]).query(
        KeyConditionExpression=boto3.dynamodb.conditions.Key("registrationId").eq(rid))
    return {i["itemKey"]: (i["registrationStatus"], i["rejectionReason"]) for i in resp["Items"]}


def section(env, course, sec):
    return env["ddb"].Table(os.environ["SECTIONS_TABLE"]).get_item(
        Key={"courseId": course, "sectionKey": f"2026-FALL#{sec}"})["Item"]


def record(test_id, scenario, expected, actual, ok, run=None):
    path = " -> ".join(s for s, e in (run or {}).get("trace", []) if e == "entered" and not s.startswith(" "))
    RESULTS.append((test_id, scenario, expected, actual, "PASS" if ok else "FAIL", path))
    assert ok, f"{test_id}: expected {expected}, got {actual}"


# --------------------------------------------------------------------------- scenarios
def test_T01_T12_valid_registration(env):
    before = {c: int(section(env, c, s)["enrolledCount"]) for c, s in [("SE4458", "01"), ("SE3355", "02"), ("SE4402", "01")]}
    run = upload_and_run(env, "T01_valid_registration.json")
    reg = registration(env, "REG-1001")
    after = {c: int(section(env, c, s)["enrolledCount"]) for c, s in [("SE4458", "01"), ("SE3355", "02"), ("SE4402", "01")]}
    record("T1", "Valid registration request", "APPROVED, 3 items APPROVED, persisted",
           f'{reg["status"]}, items={items(env, "REG-1001")}',
           run["status"] == "SUCCEEDED" and reg["status"] == "APPROVED" and reg["approvedCount"] == 3, run)
    record("T12", "Successful registration updates enrolment and capacity",
           "enrolledCount +1 for each approved section, 9 credits registered",
           f"before={before} after={after}",
           all(after[c] == before[c] + 1 for c in before) and int(reg["approvedCredits"]) == 9, run)


def test_T02_invalid_or_ineligible(env):
    run = upload_and_run(env, "T02a_inactive_student.json")
    reg = registration(env, "REG-1002")
    record("T2a", "Inactive student", "REJECTED (STUDENT_NOT_ELIGIBLE)", f'{reg["status"]} ({reg.get("rejectionReason")})',
           reg["status"] == "REJECTED" and reg.get("rejectionReason") == "STUDENT_NOT_ELIGIBLE", run)
    run = upload_and_run(env, "T02b_unknown_student.json")
    reg = registration(env, "REG-1022")
    record("T2b", "Unknown student", "REJECTED (STUDENT_NOT_FOUND)", f'{reg["status"]} ({reg.get("rejectionReason")})',
           reg["status"] == "REJECTED" and "STUDENT_NOT_FOUND" in reg.get("rejectionReason", ""), run)
    run = upload_and_run(env, "T02c_malformed_request.json")
    found = [i for i in env["ddb"].Table(os.environ["REGISTRATIONS_TABLE"]).scan()["Items"]
             if i["registrationId"].startswith("INVALID-")]
    record("T2c", "Malformed JSON file", "REJECTED (INVALID_REQUEST), workflow ends in InvalidRequestRejected",
           f'{[f["status"] + "/" + f["rejectionReason"] for f in found]} terminal={run.get("terminal")}',
           run.get("terminal") == "InvalidRequestRejected" and found and found[0]["rejectionReason"] == "INVALID_REQUEST", run)


def test_T03_outstanding_tuition(env):
    before = int(section(env, "SE3354", "01")["enrolledCount"])
    run = upload_and_run(env, "T03_outstanding_tuition.json")
    reg = registration(env, "REG-1003")
    record("T3", "Outstanding tuition", "REJECTED (TUITION_OUTSTANDING), no capacity used",
           f'{reg["status"]} ({reg.get("rejectionReason")}), SE3354-01 count {before}->{section(env, "SE3354", "01")["enrolledCount"]}',
           reg["status"] == "REJECTED" and reg.get("rejectionReason") == "TUITION_OUTSTANDING"
           and int(section(env, "SE3354", "01")["enrolledCount"]) == before, run)


def test_T04_prerequisite(env):
    run = upload_and_run(env, "T04_prerequisite_not_satisfied.json")
    reg, it = registration(env, "REG-1004"), items(env, "REG-1004")
    record("T4", "Prerequisite not satisfied", "SE4458 REJECTED (PREREQUISITE_NOT_SATISFIED), SE3354 APPROVED -> PARTIALLY_APPROVED",
           f'{reg["status"]} {it}',
           it["SE4458#01"] == ("REJECTED", "PREREQUISITE_NOT_SATISFIED") and it["SE3354#01"][0] == "APPROVED"
           and reg["status"] == "PARTIALLY_APPROVED", run)


def test_T05_section_full(env):
    before = int(section(env, "SE4475", "01")["enrolledCount"])
    run = upload_and_run(env, "T05_section_full.json")
    reg, it = registration(env, "REG-1005"), items(env, "REG-1005")
    record("T5", "Section with no capacity", "SE4475 REJECTED (SECTION_FULL), SE3354 APPROVED",
           f'{reg["status"]} {it}',
           it["SE4475#01"] == ("REJECTED", "SECTION_FULL") and it["SE3354#01"][0] == "APPROVED"
           and int(section(env, "SE4475", "01")["enrolledCount"]) == before, run)


def test_T06_multiple_courses(env):
    run = upload_and_run(env, "T06_multiple_courses.json")
    reg, it = registration(env, "REG-1006"), items(env, "REG-1006")
    expected = {"SE4458#02": "APPROVED", "SE4410#01": "PREREQUISITE_NOT_SATISFIED", "SE4475#01": "SECTION_FULL",
                "SE3355#01": "APPROVED", "SE9999#01": "COURSE_NOT_FOUND", "SE3355#02": "DUPLICATE_COURSE_IN_REQUEST"}
    got = {k: (v[0] if v[0] == "APPROVED" else v[1]) for k, v in it.items()}
    record("T6", "Registration with 6 course lines", "all 6 evaluated individually -> PARTIALLY_APPROVED",
           f'{reg["status"]} {got}', got == expected and reg["status"] == "PARTIALLY_APPROVED", run)


def test_T07_timetable_conflict(env):
    run = upload_and_run(env, "T07a_timetable_conflict_in_request.json")
    it = items(env, "REG-1007")
    record("T7a", "Two requested courses overlap (MON 09-11:50 vs 10-12:50)",
           "SE4458 APPROVED (higher priority), SE3308 REJECTED (TIMETABLE_CONFLICT)", str(it),
           it["SE4458#01"][0] == "APPROVED" and it["SE3308#01"] == ("REJECTED", "TIMETABLE_CONFLICT"), run)
    run = upload_and_run(env, "T07b_timetable_conflict_with_existing.json")
    it = items(env, "REG-1017")
    record("T7b", "New request overlaps an existing enrolment (STU-101 already has SE4458-01)",
           "SE3308 REJECTED (TIMETABLE_CONFLICT)", str(it), it["SE3308#01"] == ("REJECTED", "TIMETABLE_CONFLICT"), run)


def test_T08_credit_limit(env):
    run = upload_and_run(env, "T08_credit_limit_exceeded.json")
    reg, it = registration(env, "REG-1008"), items(env, "REG-1008")
    record("T8", "Max credit limit (6) exceeded by 3x3 credits", "first two APPROVED, SE3354 REJECTED (CREDIT_LIMIT_EXCEEDED)",
           f'{reg["status"]} {it} credits={reg["approvedCredits"]}',
           it["SE3354#01"] == ("REJECTED", "CREDIT_LIMIT_EXCEEDED") and int(reg["approvedCredits"]) == 6, run)


def test_T09_transient_failure(env):
    run = upload_and_run(env, "T09_transient_failure_retry.json")
    reg = registration(env, "REG-1009")
    retries = [e for s, e in run["trace"] if s == "  retry"]
    record("T9", "Temporary failure in CheckTuitionStatus (2 failing attempts)", "retried, then APPROVED",
           f'{reg["status"]}, attempts={reg.get("faultAttempts_CHECK_TUITION")}, retries={retries}',
           reg["status"] == "APPROVED" and int(reg["faultAttempts_CHECK_TUITION"]) == 3, run)


def test_T10_permanent_failure(env):
    run = upload_and_run(env, "T10_permanent_failure.json")
    reg = registration(env, "REG-1010")
    lock = env["ddb"].Table(os.environ["STUDENT_TERM_TABLE"]).get_item(
        Key={"studentId": "STU-109", "semester": "2026-FALL"}).get("Item", {})
    record("T10", "Permanent failure in CheckTuitionStatus", "no retry, HandleFailure -> FAILED, lock released, execution Failed",
           f'exec={run["status"]}, status={reg["status"]}, failedStep={reg.get("failedStep")}, lock={lock.get("lockedBy")}',
           run["status"] == "FAILED" and reg["status"] == "FAILED" and reg["failedStep"] == "CHECK_TUITION"
           and "lockedBy" not in lock, run)


def test_T11_duplicate(env):
    run1 = upload_and_run(env, "T11_duplicate_request.json")
    count1 = int(section(env, "SE3354", "01")["enrolledCount"])
    run2 = upload_and_run(env, "T11_duplicate_request.json", key="incoming/T11_duplicate_request_again.json")
    reg = registration(env, "REG-1011")
    count2 = int(section(env, "SE3354", "01")["enrolledCount"])
    record("T11", "Same registrationId uploaded twice", "2nd execution ends in DuplicateRequestIgnored, capacity unchanged",
           f'1st={run1.get("terminal")}, 2nd={run2.get("terminal")}, duplicates={reg["duplicateSubmissions"]}, '
           f'SE3354-01 {count1}->{count2}',
           run2.get("terminal") == "DuplicateRequestIgnored" and count1 == count2 and int(reg["duplicateSubmissions"]) == 1, run2)


def test_T11b_same_courses_new_id(env):
    """Same course content under a new registrationId: the enrolment table still prevents a second enrolment."""
    env["s3"].put_object(Bucket=REQ_BUCKET, Key="incoming/dup2.json", Body=json.dumps(
        {"registrationId": "REG-1111", "studentId": "STU-110", "semester": "2026-FALL",
         "courses": [{"courseId": "SE3354", "sectionId": "01"}]}).encode())
    before = int(section(env, "SE3354", "01")["enrolledCount"])
    run = Runner(env["reg"], env["handlers"]).start({"bucket": REQ_BUCKET, "key": "incoming/dup2.json"})
    it = items(env, "REG-1111")
    record("T11b", "Same course re-requested with a NEW registrationId", "REJECTED (ALREADY_ENROLLED), no capacity change",
           f'{it}, SE3354-01 {before}->{section(env, "SE3354", "01")["enrolledCount"]}',
           it["SE3354#01"] == ("REJECTED", "ALREADY_ENROLLED") and int(section(env, "SE3354", "01")["enrolledCount"]) == before, run)


def test_T14_last_seat(env):
    run_a = upload_and_run(env, "T14a_last_seat_student_A.json")
    run_b = upload_and_run(env, "T14b_last_seat_student_B.json")
    a, b = items(env, "REG-1014"), items(env, "REG-1015")
    sec = section(env, "SE4410", "01")
    record("T14", "Two students compete for the last seat of SE4410-01", "one APPROVED, one REJECTED (SECTION_FULL), 20/20",
           f'A={a} B={b} count={sec["enrolledCount"]}/{sec["capacity"]}',
           a["SE4410#01"][0] == "APPROVED" and b["SE4410#01"] == ("REJECTED", "SECTION_FULL")
           and int(sec["enrolledCount"]) == int(sec["capacity"]), run_b)


def test_T14b_transaction_guard(env):
    """Bypass the pre-check and call EnrollCourse directly on the full section: the transaction must refuse."""
    enroll = env["handlers"]["${EnrollCourseFunctionArn}"]
    res = enroll({"registrationId": "REG-RACE", "studentId": "STU-111", "semester": "2026-FALL", "maxCredits": 21,
                  "testOptions": {}, "item": {"courseId": "SE4410", "sectionId": "01", "credits": 3, "schedule": []}})
    sec = section(env, "SE4410", "01")
    enr = env["ddb"].Table(os.environ["ENROLLMENTS_TABLE"]).get_item(
        Key={"studentTerm": "STU-111#2026-FALL", "courseId": "SE4410"}).get("Item")
    record("T14c", "EnrollCourse called on a full section (simulated lost race)",
           "transaction cancelled -> SECTION_FULL, no enrolment row, count unchanged",
           f'{res["status"]}/{res.get("reason")}, enrolment={enr}, count={sec["enrolledCount"]}',
           res.get("reason") == "SECTION_FULL" and enr is None and int(sec["enrolledCount"]) == 20)


def test_T15_notification_failure(env):
    run = upload_and_run(env, "T15_notification_failure.json")
    reg = registration(env, "REG-1016")
    record("T15", "Notification provider fails permanently", "registration APPROVED and kept, notificationStatus FAILED",
           f'exec={run["status"]}/{run.get("terminal")}, status={reg["status"]}, notification={reg.get("notificationStatus")}',
           run.get("terminal") == "RegistrationCompletedNotificationFailed" and reg["status"] == "APPROVED"
           and reg.get("notificationStatus") == "FAILED", run)


def test_T13_report(env):
    run = Runner(env["rep"], env["handlers"]).start({"semester": "2026-FALL", "windowMinutes": 5})
    key = run["output"]["report"]["reportKey"]
    report = json.loads(env["s3"].get_object(Bucket=REP_BUCKET, Key=key)["Body"].read())
    r = report["registrationRequests"]
    (ROOT / "tests" / "results" / "sample-report.json").write_text(json.dumps(report, indent=2))
    record("T13", "Scheduled reporting workflow", "JSON + CSV report stored in the reports bucket",
           f'{key}; total={r["totalProcessed"]} approved={r["fullyApproved"]} partial={r["partiallyApproved"]} '
           f'rejected={r["rejected"]} failed={r["failedDueToSystemError"]} full={report["fullSections"]}',
           run["status"] == "SUCCEEDED" and r["totalProcessed"] > 0 and "SE4410-01" in report["fullSections"], run)


def _write_report():
    if not RESULTS:
        return
    order = lambda r: (int("".join(ch for ch in r[0][1:] if ch.isdigit())), r[0])  # noqa: E731
    lines = ["# Local test results (moto + local ASL interpreter)", "",
             "Generated by `pytest tests/local`. Real workflow definitions and Lambda code; DynamoDB and S3 mocked.",
             "See `TEST_SCENARIOS.md` for the AWS run.", "",
             "| Test | Scenario | Expected | Actual | Result |", "|---|---|---|---|---|"]
    for t, s, e, a, ok, _ in sorted(RESULTS, key=order):
        lines.append(f"| {t} | {s} | {e} | {a.replace('|', '/')} | {ok} |")
    lines += ["", "## Executed state paths", ""]
    for t, _, _, _, _, p in sorted(RESULTS, key=order):
        if p:
            lines.append(f"- **{t}**: {p}")
    (ROOT / "tests" / "results" / "local-test-results.md").write_text("\n".join(lines) + "\n")
