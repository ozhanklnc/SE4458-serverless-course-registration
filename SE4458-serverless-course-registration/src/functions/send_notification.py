"""Lambda 10 - SendNotification (simulated)

Builds the student notification and "sends" it by writing a structured log line
(CloudWatch Logs) and storing the message on the registration record. No real email /
SMS provider is used.

This step runs AFTER the registration has been committed. If it fails, the workflow
retries it and finally records notificationStatus = FAILED via a direct DynamoDB
integration, without re-running any enrolment step.
"""
from common import config
from common.db import now_iso, table
from common.errors import NotificationServiceError
from common.step import log, lambda_step

REASON_TEXT = {
    "PREREQUISITE_NOT_SATISFIED": "prerequisite not satisfied",
    "SECTION_FULL": "section is full",
    "TIMETABLE_CONFLICT": "timetable conflict",
    "CREDIT_LIMIT_EXCEEDED": "credit limit exceeded",
    "ALREADY_COMPLETED": "course already completed",
    "ALREADY_ENROLLED": "already enrolled",
    "COURSE_NOT_FOUND": "course not found",
    "SECTION_NOT_FOUND": "section not offered",
    "STUDENT_NOT_ELIGIBLE": "student is not eligible to register",
    "STUDENT_NOT_FOUND": "student record not found",
    "TUITION_OUTSTANDING": "outstanding tuition payment",
    "DUPLICATE_COURSE_IN_REQUEST": "course requested twice",
}


def build_message(result):
    name = result.get("studentName") or result["studentId"]
    lines = [f"Dear {name},",
             f"your course registration {result['registrationId']} for {result['semester']} "
             f"was processed with status {result['status']}."]
    for i in result.get("items", []):
        if i["status"] == "APPROVED":
            lines.append(f"  [APPROVED] {i['courseId']}-{i['sectionId']}")
        else:
            lines.append(f"  [{i['status']}] {i['courseId']}-{i['sectionId']}: "
                         f"{REASON_TEXT.get(i.get('reason'), i.get('reason'))}")
    lines.append(f"Total approved credits: {result.get('approvedCredits', 0)}")
    return "\n".join(lines)


@lambda_step("SEND_NOTIFICATION", fault_error=NotificationServiceError)
def handler(event, context=None):
    result = event["result"]
    message = build_message(result)
    channel = "EMAIL (simulated)" if result.get("email") else "PORTAL (simulated)"
    log("NOTIFICATION_SENT", registrationId=result["registrationId"], studentId=result["studentId"],
        channel=channel, recipient=result.get("email"), message=message)
    table(config.REGISTRATIONS_TABLE).update_item(
        Key={"registrationId": result["registrationId"]},
        UpdateExpression="SET notificationStatus = :s, notifiedAt = :t, notificationChannel = :c, notificationMessage = :m",
        ExpressionAttributeValues={":s": "SENT", ":t": now_iso(), ":c": channel, ":m": message},
    )
    return {"sent": True, "channel": channel}
