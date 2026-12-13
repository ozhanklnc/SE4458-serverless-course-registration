"""Lambda 13 - AggregateSections (reporting workflow, parallel branch 2)

Reads every course section of the semester (SemesterIndex GSI) and computes enrolment,
remaining capacity and occupancy per section.
"""
from boto3.dynamodb.conditions import Key

from common import config
from common.db import query_all, table
from common.step import lambda_step


@lambda_step("AGGREGATE_SECTIONS")
def handler(event, context=None):
    semester = event["semester"]
    sections = query_all(table(config.SECTIONS_TABLE), IndexName=config.SECTIONS_SEMESTER_INDEX,
                         KeyConditionExpression=Key("semester").eq(semester))
    rows = []
    for s in sections:
        capacity, enrolled = int(s.get("capacity", 0)), int(s.get("enrolledCount", 0))
        rows.append({
            "courseId": s["courseId"], "sectionId": s["sectionId"], "courseName": s.get("courseName"),
            "capacity": capacity, "enrolledStudents": enrolled, "remainingCapacity": max(capacity - enrolled, 0),
            "occupancyPercent": round(100.0 * enrolled / capacity, 1) if capacity else 0.0,
            "isFull": capacity > 0 and enrolled >= capacity,
        })
    rows.sort(key=lambda r: (r["courseId"], r["sectionId"]))
    total_cap = sum(r["capacity"] for r in rows)
    total_enr = sum(r["enrolledStudents"] for r in rows)
    return {"semester": semester, "sectionCount": len(rows), "sections": rows,
            "fullSections": [f'{r["courseId"]}-{r["sectionId"]}' for r in rows if r["isFull"]],
            "totalCapacity": total_cap, "totalEnrolled": total_enr,
            "overallOccupancyPercent": round(100.0 * total_enr / total_cap, 1) if total_cap else 0.0}
