"""Lambda 4 - CheckTuitionStatus (runs in parallel with CheckStudentEligibility)

Registration is blocked when tuitionStatus is not PAID or outstandingBalance > 0.
"""
from common import config
from common.db import table
from common.step import lambda_step


@lambda_step("CHECK_TUITION")
def handler(event, context=None):
    student = table(config.STUDENTS_TABLE).get_item(Key={"studentId": event["studentId"]}).get("Item")
    if not student:
        return {"passed": False, "reason": "STUDENT_NOT_FOUND",
                "details": f"No tuition account for {event['studentId']}"}
    status = student.get("tuitionStatus", "UNKNOWN")
    balance = float(student.get("outstandingBalance", 0))
    if status != "PAID" or balance > 0:
        return {"passed": False, "reason": "TUITION_OUTSTANDING", "tuitionStatus": status,
                "outstandingBalance": balance,
                "details": f"Outstanding tuition balance of {balance:.2f} TRY (status {status})"}
    return {"passed": True, "reason": None, "tuitionStatus": status, "outstandingBalance": balance}
