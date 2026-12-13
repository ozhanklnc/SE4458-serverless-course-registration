"""Per-student / per-semester processing lock stored in the StudentTermStatus table.

Only one registration request of the same student for the same semester is evaluated
and committed at a time. This prevents two concurrent requests of one student from
both passing the timetable-conflict check (which cannot be expressed as a DynamoDB
condition). Different students are never blocked by each other.
"""
import time

from botocore.exceptions import ClientError

from . import config
from .db import now_iso, table
from .errors import StudentBusyError


def acquire(student_id, semester, registration_id):
    now = int(time.time())
    try:
        table(config.STUDENT_TERM_TABLE).update_item(
            Key={"studentId": student_id, "semester": semester},
            UpdateExpression="SET lockedBy = :r, lockExpiresAt = :exp, lockAcquiredAt = :at",
            ConditionExpression="attribute_not_exists(lockedBy) OR lockedBy = :r OR lockExpiresAt < :now",
            ExpressionAttributeValues={
                ":r": registration_id,
                ":exp": now + config.LOCK_TTL_SECONDS,
                ":now": now,
                ":at": now_iso(),
            },
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise StudentBusyError(
                f"[ACQUIRE_STUDENT_LOCK] Student {student_id} already has a registration in progress for {semester}"
            ) from exc
        raise


def release(student_id, semester, registration_id):
    """Release the lock if (and only if) it is held by this registration. Never raises on 'not held'."""
    if not student_id or not semester:
        return False
    try:
        table(config.STUDENT_TERM_TABLE).update_item(
            Key={"studentId": student_id, "semester": semester},
            UpdateExpression="REMOVE lockedBy, lockExpiresAt, lockAcquiredAt",
            ConditionExpression="lockedBy = :r",
            ExpressionAttributeValues={":r": registration_id},
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
