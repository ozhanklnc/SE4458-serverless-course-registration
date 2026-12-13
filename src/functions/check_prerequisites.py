"""Lambda 5 - CheckPrerequisites (one invocation per requested course, inside the Map state)

* A prerequisite is satisfied when the academic history contains an attempt of that
  course with completionStatus = COMPLETED (a passing grade). FAILED, WITHDRAWN and
  IN_PROGRESS attempts do not count; co-requisites are not supported.
* A course the student has already COMPLETED cannot be taken again (ALREADY_COMPLETED).
"""
from common import config
from common.db import query_pk, table
from common.step import lambda_step


@lambda_step("CHECK_PREREQUISITES", fault_scope_key="course")
def handler(event, context=None):
    course_id = event["course"]["courseId"]
    student_id = event["studentId"]

    prereqs = query_pk(table(config.PREREQUISITES_TABLE), "courseId", course_id)
    history = query_pk(table(config.ACADEMIC_HISTORY_TABLE), "studentId", student_id)
    completed = {h["courseId"] for h in history if h.get("completionStatus") == "COMPLETED"}

    required = sorted(p["prerequisiteCourseId"] for p in prereqs)
    if course_id in completed:
        return {"passed": False, "reason": "ALREADY_COMPLETED", "required": required, "missing": [],
                "details": f"{course_id} has already been completed successfully"}
    missing = [p for p in required if p not in completed]
    if missing:
        return {"passed": False, "reason": "PREREQUISITE_NOT_SATISFIED", "required": required,
                "missing": missing, "details": "Missing prerequisite(s): " + ", ".join(missing)}
    return {"passed": True, "reason": None, "required": required, "missing": []}
