"""Lambda 11 - HandleFailure

Target of the Catch blocks of the registration workflow. Marks the registration as
FAILED (with the error name, cause and the failing step), releases the student lock and
returns. The workflow then ends in a Fail state so the execution is clearly red in the
console / CloudWatch metrics (ExecutionsFailed).

A FAILED registration may be re-submitted with the same registrationId (see
ValidateRequest); enrolments are idempotent, so nothing is duplicated.
"""
import json
import re

from common import config, locks
from common.db import now_iso, table
from common.step import log, lambda_step

STEP_PATTERN = re.compile(r"\[([A-Z_]+)\]")


def _parse_error(error):
    error = error or {}
    name, cause = error.get("Error", "Unknown"), error.get("Cause", "")
    message = cause
    try:
        parsed = json.loads(cause)
        message = parsed.get("errorMessage", cause)
    except (TypeError, ValueError):
        pass
    match = STEP_PATTERN.search(str(message))
    return name, str(message)[:1000], match.group(1) if match else "UNKNOWN"


@lambda_step("HANDLE_FAILURE")
def handler(event, context=None):
    name, message, failed_step = _parse_error(event.get("error"))
    registration_id = event.get("registrationId")
    if not registration_id:
        # Failure before the request could be parsed (e.g. file deleted). Nothing to update.
        log("REGISTRATION_FAILED_UNPARSED", source=event.get("source"), error=name, message=message)
        return {"registrationId": None, "status": "FAILED", "failedStep": failed_step, "error": name}

    table(config.REGISTRATIONS_TABLE).update_item(
        Key={"registrationId": registration_id},
        UpdateExpression="SET #s = :s, processedAt = :t, failedStep = :fs, errorType = :e, errorMessage = :m, "
                         "failedExecutionId = :x, notificationStatus = :n",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":s": "FAILED", ":t": now_iso(), ":fs": failed_step, ":e": name,
                                   ":m": message, ":x": event.get("executionId", ""), ":n": "NOT_SENT"},
    )
    released = locks.release(event.get("studentId"), event.get("semester"), registration_id)
    log("REGISTRATION_FAILED", registrationId=registration_id, failedStep=failed_step, error=name,
        message=message, lockReleased=released)
    return {"registrationId": registration_id, "status": "FAILED", "failedStep": failed_step, "error": name}
