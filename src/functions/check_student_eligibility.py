"""Lambda 3 - CheckStudentEligibility (runs in parallel with CheckTuitionStatus)

A student is eligible when the student record exists, enrolmentStatus is ACTIVE and
there is no administrative registration hold.
"""
from common import config
from common.db import table
from common.step import lambda_step


@lambda_step("CHECK_ELIGIBILITY")
def handler(event, context=None):
    student = table(config.STUDENTS_TABLE).get_item(Key={"studentId": event["studentId"]}).get("Item")
    if not student:
        return {"passed": False, "reason": "STUDENT_NOT_FOUND",
                "details": f"No student record for {event['studentId']}"}
    status = student.get("enrolmentStatus", "UNKNOWN")
    base = {"studentName": student.get("name"), "maxCredits": int(student.get("maxCredits", 0)),
            "email": student.get("email"), "enrolmentStatus": status}
    if status != "ACTIVE":
        return {**base, "passed": False, "reason": "STUDENT_NOT_ELIGIBLE",
                "details": f"Student status is {status}; only ACTIVE students may register"}
    if student.get("registrationHold"):
        return {**base, "passed": False, "reason": "REGISTRATION_HOLD",
                "details": str(student.get("registrationHold"))}
    if base["maxCredits"] <= 0:
        return {**base, "passed": False, "reason": "NO_CREDIT_ALLOWANCE",
                "details": "Student has no allowed credits"}
    return {**base, "passed": True, "reason": None}
