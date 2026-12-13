"""Lambda 2 - AcquireStudentLock

Serialises the processing of registration requests that belong to the same student
and semester (see common/locks.py). Raises StudentBusyError while another request of
the same student is in progress; the workflow retries with back-off.
"""
from common import locks
from common.step import lambda_step


@lambda_step("ACQUIRE_STUDENT_LOCK")
def handler(event, context=None):
    locks.acquire(event["studentId"], event["semester"], event["registrationId"])
    return {"locked": True, "lockOwner": event["registrationId"]}
