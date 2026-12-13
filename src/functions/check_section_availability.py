"""Lambda 6 - CheckSectionAvailability (one invocation per requested course, inside the Map state)

Loads the course (credits) and the requested section (capacity, enrolment, timetable)
from the database. This is an early *pre-check*; the authoritative capacity check is
the conditional write performed by EnrollCourse.
"""
from common import config
from common.db import table
from common.step import lambda_step


@lambda_step("CHECK_SECTION", fault_scope_key="course")
def handler(event, context=None):
    course_id = event["course"]["courseId"]
    section_id = event["course"]["sectionId"]
    semester = event["semester"]

    course = table(config.COURSES_TABLE).get_item(Key={"courseId": course_id}).get("Item")
    if not course:
        return {"passed": False, "reason": "COURSE_NOT_FOUND", "details": f"Course {course_id} does not exist"}
    info = {"courseName": course.get("courseName"), "credits": int(course.get("credits", 0))}

    section = table(config.SECTIONS_TABLE).get_item(
        Key={"courseId": course_id, "sectionKey": f"{semester}#{section_id}"}).get("Item")
    if not section:
        return {**info, "passed": False, "reason": "SECTION_NOT_FOUND",
                "details": f"Section {course_id}-{section_id} is not offered in {semester}"}

    capacity = int(section.get("capacity", 0))
    enrolled = int(section.get("enrolledCount", 0))
    info.update({"capacity": capacity, "enrolledCount": enrolled, "availableSeats": max(capacity - enrolled, 0),
                 "schedule": section.get("schedule", []), "instructor": section.get("instructor")})
    if enrolled >= capacity:
        return {**info, "passed": False, "reason": "SECTION_FULL",
                "details": f"Section {course_id}-{section_id} is full ({enrolled}/{capacity})"}
    return {**info, "passed": True, "reason": None}
