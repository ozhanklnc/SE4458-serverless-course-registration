"""Lambda 1 - ValidateRequest

Reads the uploaded registration JSON file from S3, validates its structure, and
registers it in the Registrations table *idempotently*:

* new registrationId              -> status PROCESSING, workflow continues
* registrationId already processed -> duplicate, counted and ignored (T11)
* registrationId with status FAILED -> may be re-submitted and is re-processed
* invalid file / fields           -> persisted as REJECTED (INVALID_REQUEST) (T2)
"""
import hashlib
import json
import re
import urllib.parse

from botocore.exceptions import ClientError

from common import config
from common.db import now_iso, s3, table
from common.errors import PermanentServiceError
from common.step import log, lambda_step

REG_ID = re.compile(r"^REG-[A-Za-z0-9-]{1,40}$")
STU_ID = re.compile(r"^STU-[0-9]{3,10}$")
SEMESTER = re.compile(r"^[0-9]{4}-(FALL|SPRING|SUMMER)$")
COURSE_ID = re.compile(r"^[A-Z]{2,5}[0-9]{3,4}$")
SECTION_ID = re.compile(r"^[0-9]{2}$")
ALLOWED_TEST_OPTIONS = {"failAt", "failureType", "failCount"}


def _read_object(bucket, key):
    """S3 keys in events may be URL-encoded; try the raw key first, then the decoded one."""
    for candidate in dict.fromkeys([key, urllib.parse.unquote_plus(key)]):
        try:
            obj = s3().get_object(Bucket=bucket, Key=candidate)
            return obj["Body"].read(), candidate
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in ("NoSuchKey", "404"):
                raise
    raise PermanentServiceError(f"[VALIDATE_REQUEST] Object s3://{bucket}/{key} does not exist")


def _validate(doc):
    errors = []
    if not isinstance(doc, dict):
        return ["Root element must be a JSON object"], [], []
    rid, sid, sem = doc.get("registrationId"), doc.get("studentId"), doc.get("semester")
    if not isinstance(rid, str) or not REG_ID.match(rid):
        errors.append("registrationId is missing or malformed (expected REG-xxxx)")
    if not isinstance(sid, str) or not STU_ID.match(sid):
        errors.append("studentId is missing or malformed (expected STU-nnn)")
    if not isinstance(sem, str) or not SEMESTER.match(sem):
        errors.append("semester is missing or malformed (expected YYYY-FALL|SPRING|SUMMER)")
    elif sem not in config.active_semesters():
        errors.append(f"semester {sem} is not open for registration")

    courses = doc.get("courses")
    unique, pre_rejected, seen = [], [], set()
    if not isinstance(courses, list) or not courses:
        errors.append("courses must be a non-empty list")
    elif len(courses) > config.MAX_COURSES_PER_REQUEST:
        errors.append(f"a request may contain at most {config.MAX_COURSES_PER_REQUEST} courses")
    else:
        for idx, c in enumerate(courses):
            if not isinstance(c, dict):
                errors.append(f"courses[{idx}] must be an object")
                continue
            cid, sec = c.get("courseId"), c.get("sectionId")
            if not isinstance(cid, str) or not COURSE_ID.match(cid):
                errors.append(f"courses[{idx}].courseId is missing or malformed")
                continue
            if not isinstance(sec, str) or not SECTION_ID.match(sec):
                errors.append(f"courses[{idx}].sectionId is missing or malformed")
                continue
            if cid in seen:
                # Business rule: one section per course. The first listed section wins.
                pre_rejected.append({
                    "courseId": cid, "sectionId": sec, "priority": idx + 1, "status": "REJECTED",
                    "reason": "DUPLICATE_COURSE_IN_REQUEST",
                    "details": "The same course was requested more than once; only the first section is considered",
                })
                continue
            seen.add(cid)
            unique.append({"courseId": cid, "sectionId": sec, "priority": idx + 1})
    return errors, unique, pre_rejected


def _clean_test_options(doc):
    opts = doc.get("testOptions") if isinstance(doc, dict) else None
    if not isinstance(opts, dict):
        return {}
    return {k: v for k, v in opts.items() if k in ALLOWED_TEST_OPTIONS}


def _record_duplicate(registrations, registration_id, key):
    resp = registrations.update_item(
        Key={"registrationId": registration_id},
        UpdateExpression="ADD duplicateSubmissions :one SET lastDuplicateAt = :t, lastDuplicateKey = :k",
        ExpressionAttributeValues={":one": 1, ":t": now_iso(), ":k": key},
        ReturnValues="ALL_NEW",
    )
    return resp["Attributes"]


@lambda_step("VALIDATE_REQUEST")
def handler(event, context=None):
    bucket, key = event["bucket"], event["key"]
    execution_id = event.get("executionId", "local")
    body, key = _read_object(bucket, key)

    doc, errors = None, []
    try:
        doc = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        errors.append("File is not valid JSON")

    unique, pre_rejected = [], []
    if doc is not None:
        v_errors, unique, pre_rejected = _validate(doc)
        errors.extend(v_errors)

    raw_id = doc.get("registrationId") if isinstance(doc, dict) else None
    if isinstance(raw_id, str) and REG_ID.match(raw_id):
        registration_id = raw_id
    else:
        registration_id = "INVALID-" + hashlib.sha1(key.encode()).hexdigest()[:12]
    student_id = doc.get("studentId") if isinstance(doc, dict) and isinstance(doc.get("studentId"), str) else "UNKNOWN"
    semester = doc.get("semester") if isinstance(doc, dict) and isinstance(doc.get("semester"), str) else "UNKNOWN"

    registrations = table(config.REGISTRATIONS_TABLE)
    now = now_iso()
    base = {
        "registrationId": registration_id,
        "studentId": student_id,
        "semester": semester,
        "sourceBucket": bucket,
        "sourceKey": key,
        "sourceETag": event.get("eTag", ""),
        "executionId": execution_id,
        "receivedAt": now,
        "requestedCourses": [{"courseId": c["courseId"], "sectionId": c["sectionId"]} for c in unique + pre_rejected],
        "duplicateSubmissions": 0,
    }

    result = {
        "registrationId": registration_id, "studentId": student_id, "semester": semester,
        "courses": unique, "preRejected": pre_rejected, "testOptions": _clean_test_options(doc),
        "sourceKey": key, "valid": not errors, "duplicate": False, "validationErrors": errors,
    }

    if errors:
        item = {**base, "status": "REJECTED", "rejectionReason": "INVALID_REQUEST",
                "validationErrors": errors, "processedAt": now, "notificationStatus": "NOT_SENT"}
        try:
            registrations.put_item(Item=item, ConditionExpression="attribute_not_exists(registrationId)")
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            _record_duplicate(registrations, registration_id, key)
            result["duplicate"] = True
        log("REQUEST_INVALID", registrationId=registration_id, errors=errors)
        return result

    # Claim the registrationId. Re-processing is only allowed after a permanent system failure.
    try:
        registrations.put_item(
            Item={**base, "status": "PROCESSING"},
            ConditionExpression="attribute_not_exists(registrationId) OR #s = :failed",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":failed": "FAILED"},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        existing = registrations.get_item(Key={"registrationId": registration_id}).get("Item", {})
        if existing.get("executionId") == execution_id:
            # Same execution retried this step after a successful write - not a duplicate.
            log("REQUEST_CLAIM_REPLAYED", registrationId=registration_id)
            return result
        updated = _record_duplicate(registrations, registration_id, key)
        result["duplicate"] = True
        result["existingStatus"] = existing.get("status")
        log("DUPLICATE_REQUEST", registrationId=registration_id, existingStatus=existing.get("status"),
            duplicateSubmissions=updated.get("duplicateSubmissions"))
    return result
