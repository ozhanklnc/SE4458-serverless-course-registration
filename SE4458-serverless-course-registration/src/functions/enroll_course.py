"""Lambda 8 - EnrollCourse (one invocation per selected course, inside the second Map state)

Performs the enrolment as ONE DynamoDB transaction, so capacity, credits and the
enrolment record can never get out of sync:

  [0] Put    Enrollments       condition: student not yet enrolled in this course   (duplicates)
  [1] Update CourseSections    enrolledCount + 1, condition: enrolledCount < capacity (last seat race)
  [2] Update StudentTermStatus registeredCredits + c, condition: result <= maxCredits (credit race)

If any condition fails nothing is written, so rejected courses never consume capacity.
"""
from botocore.exceptions import ClientError

from common import config
from common.db import dynamodb, now_iso, table
from common.errors import EnrollmentContentionError
from common.step import log, lambda_step

CONDITION_REASONS = {
    1: ("SECTION_FULL", "The last seat was taken by another student before this enrolment was committed"),
    2: ("CREDIT_LIMIT_EXCEEDED", "Committed credits would exceed the allowed limit (concurrent registration)"),
}


@lambda_step("ENROLL_COURSE", fault_scope_key="item")
def handler(event, context=None):
    item = event["item"]
    student_id, semester, registration_id = event["studentId"], event["semester"], event["registrationId"]
    course_id, section_id, credits = item["courseId"], item["sectionId"], int(item["credits"])
    threshold = int(event["maxCredits"]) - credits
    now = now_iso()
    result = {"courseId": course_id, "sectionId": section_id, "priority": item.get("priority"), "credits": credits}

    transaction = [
        {"Put": {
            "TableName": config.ENROLLMENTS_TABLE,
            "Item": {
                "studentTerm": f"{student_id}#{semester}", "courseId": course_id, "sectionId": section_id,
                "studentId": student_id, "semester": semester, "registrationId": registration_id,
                "sectionRef": f"{semester}#{course_id}#{section_id}", "credits": credits,
                "schedule": item.get("schedule", []), "enrolledAt": now,
            },
            "ConditionExpression": "attribute_not_exists(courseId)",
        }},
        {"Update": {
            "TableName": config.SECTIONS_TABLE,
            "Key": {"courseId": course_id, "sectionKey": f"{semester}#{section_id}"},
            "UpdateExpression": "SET #cnt = #cnt + :one, lastEnrolmentAt = :now",
            "ConditionExpression": "attribute_exists(courseId) AND #cnt < #cap",
            "ExpressionAttributeNames": {"#cnt": "enrolledCount", "#cap": "capacity"},  # capacity is reserved
            "ExpressionAttributeValues": {":one": 1, ":now": now},
        }},
        {"Update": {
            "TableName": config.STUDENT_TERM_TABLE,
            "Key": {"studentId": student_id, "semester": semester},
            "UpdateExpression": "SET registeredCredits = if_not_exists(registeredCredits, :zero) + :c, updatedAt = :now",
            "ConditionExpression": "attribute_not_exists(registeredCredits) OR registeredCredits <= :threshold",
            "ExpressionAttributeValues": {":zero": 0, ":c": credits, ":threshold": threshold, ":now": now},
        }},
    ]
    if threshold < 0:
        return {**result, "status": "REJECTED", "reason": "CREDIT_LIMIT_EXCEEDED",
                "details": "Course alone exceeds the allowed credit limit"}

    try:
        dynamodb().meta.client.transact_write_items(TransactItems=transaction)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "TransactionCanceledException":
            raise
        reasons = [r.get("Code", "None") for r in exc.response.get("CancellationReasons", [])]
        log("ENROLMENT_TRANSACTION_CANCELLED", courseId=course_id, reasons=reasons)
        if "TransactionConflict" in reasons:
            raise EnrollmentContentionError(
                f"[ENROLL_COURSE] Transaction conflict for {course_id}-{section_id}; will retry") from exc
        if reasons and reasons[0] == "ConditionalCheckFailed":
            existing = table(config.ENROLLMENTS_TABLE).get_item(
                Key={"studentTerm": f"{student_id}#{semester}", "courseId": course_id}).get("Item", {})
            if existing.get("registrationId") == registration_id and existing.get("sectionId") == section_id:
                # Replay of an enrolment that this registration already committed (retry / re-processing).
                return {**result, "status": "APPROVED", "idempotentReplay": True, "enrolledAt": existing.get("enrolledAt")}
            return {**result, "status": "REJECTED", "reason": "ALREADY_ENROLLED",
                    "details": f'Already enrolled in {course_id}-{existing.get("sectionId")} by {existing.get("registrationId")}'}
        for idx, (reason, details) in CONDITION_REASONS.items():
            if len(reasons) > idx and reasons[idx] == "ConditionalCheckFailed":
                return {**result, "status": "REJECTED", "reason": reason, "details": details}
        raise

    log("ENROLMENT_COMMITTED", registrationId=registration_id, studentId=student_id, courseId=course_id,
        sectionId=section_id, credits=credits)
    return {**result, "status": "APPROVED", "enrolledAt": now}
