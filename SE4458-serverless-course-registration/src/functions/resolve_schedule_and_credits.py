"""Lambda 7 - ResolveScheduleAndCredits

Runs once, after the Map state has evaluated every requested course. It needs the
results of all courses together, so it cannot run in parallel with them.

Courses are processed in *request order* (the order in the JSON file is the student's
priority). For each course that passed the prerequisite and section checks:

1. already enrolled in the same course this semester  -> ALREADY_ENROLLED
2. overlaps an existing enrolment                     -> TIMETABLE_CONFLICT
3. overlaps a higher-priority course of this request  -> TIMETABLE_CONFLICT
4. would push total credits above maxCredits          -> CREDIT_LIMIT_EXCEEDED
   (greedy: later, smaller courses that still fit are accepted)
5. otherwise                                           -> selected for enrolment
"""
from common import config
from common.db import query_pk, table
from common.step import lambda_step
from common.timetable import describe, schedules_conflict


def _rejection(ev, reason, details, extra=None):
    out = {"courseId": ev["courseId"], "sectionId": ev["sectionId"], "priority": ev.get("priority"),
           "status": "REJECTED", "reason": reason, "details": details}
    if extra:
        out.update(extra)
    return out


@lambda_step("RESOLVE_SCHEDULE_AND_CREDITS")
def handler(event, context=None):
    student_id, semester, registration_id = event["studentId"], event["semester"], event["registrationId"]
    max_credits = int(event["maxCredits"])
    evaluations = sorted(event.get("evaluations") or [], key=lambda e: e.get("priority") or 0)

    enrolments = query_pk(table(config.ENROLLMENTS_TABLE), "studentTerm", f"{student_id}#{semester}")
    # Enrolments created by *this* registration (only possible when a FAILED registration is
    # re-processed) are not "existing"; EnrollCourse will recognise them idempotently.
    existing = [e for e in enrolments if e.get("registrationId") != registration_id]
    existing_by_course = {e["courseId"]: e for e in existing}
    existing_credits = sum(int(e.get("credits", 0)) for e in existing)

    to_enroll, rejected, failed = [], [], []
    running = existing_credits
    for ev in evaluations:
        if ev.get("evaluationError"):
            err = ev["evaluationError"]
            failed.append({"courseId": ev["courseId"], "sectionId": ev["sectionId"], "priority": ev.get("priority"),
                           "status": "FAILED", "reason": "EVALUATION_ERROR",
                           "details": f'{err.get("Error")}: {str(err.get("Cause", ""))[:300]}'})
            continue
        prereq, section = ev.get("prerequisite") or {}, ev.get("section") or {}
        if not prereq.get("passed") or not section.get("passed"):
            reasons = [r for r in (prereq.get("reason"), section.get("reason")) if r]
            details = "; ".join(d for d in (prereq.get("details"), section.get("details")) if d)
            rejected.append(_rejection(ev, reasons[0], details, {"allReasons": reasons}))
            continue

        credits = int(section.get("credits", 0))
        schedule = section.get("schedule", [])
        if ev["courseId"] in existing_by_course:
            other = existing_by_course[ev["courseId"]]
            rejected.append(_rejection(ev, "ALREADY_ENROLLED",
                                       f'Already enrolled in {ev["courseId"]}-{other.get("sectionId")} '
                                       f'by {other.get("registrationId")}'))
            continue

        clash = next(((e, c) for e in existing
                      for c in [schedules_conflict(schedule, e.get("schedule", []))] if c), None)
        if clash:
            other, c = clash
            rejected.append(_rejection(ev, "TIMETABLE_CONFLICT",
                                       f'{describe([c["slot"]])} overlaps existing enrolment '
                                       f'{other["courseId"]}-{other.get("sectionId")}',
                                       {"conflictsWith": f'{other["courseId"]}-{other.get("sectionId")}'}))
            continue
        clash = next(((a, c) for a in to_enroll
                      for c in [schedules_conflict(schedule, a["schedule"])] if c), None)
        if clash:
            other, c = clash
            rejected.append(_rejection(ev, "TIMETABLE_CONFLICT",
                                       f'{describe([c["slot"]])} overlaps higher-priority course '
                                       f'{other["courseId"]}-{other["sectionId"]} in the same request',
                                       {"conflictsWith": f'{other["courseId"]}-{other["sectionId"]}'}))
            continue
        if running + credits > max_credits:
            rejected.append(_rejection(ev, "CREDIT_LIMIT_EXCEEDED",
                                       f"{running} + {credits} credits would exceed the limit of {max_credits}"))
            continue

        running += credits
        to_enroll.append({"courseId": ev["courseId"], "sectionId": ev["sectionId"], "priority": ev.get("priority"),
                          "credits": credits, "schedule": schedule, "courseName": section.get("courseName")})

    return {"toEnroll": to_enroll, "rejected": rejected, "failed": failed, "existingCredits": existing_credits,
            "plannedCredits": running, "maxCredits": max_credits, "hasCoursesToEnroll": bool(to_enroll)}
