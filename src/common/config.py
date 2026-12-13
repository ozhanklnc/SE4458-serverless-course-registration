"""Runtime configuration read from Lambda environment variables (set in template.yaml)."""
import os


def _env(name, default=None):
    return os.environ.get(name, default)


STUDENTS_TABLE = _env("STUDENTS_TABLE", "Students")
COURSES_TABLE = _env("COURSES_TABLE", "Courses")
SECTIONS_TABLE = _env("SECTIONS_TABLE", "CourseSections")
PREREQUISITES_TABLE = _env("PREREQUISITES_TABLE", "CoursePrerequisites")
ACADEMIC_HISTORY_TABLE = _env("ACADEMIC_HISTORY_TABLE", "AcademicHistory")
REGISTRATIONS_TABLE = _env("REGISTRATIONS_TABLE", "Registrations")
REGISTRATION_ITEMS_TABLE = _env("REGISTRATION_ITEMS_TABLE", "RegistrationItems")
ENROLLMENTS_TABLE = _env("ENROLLMENTS_TABLE", "Enrollments")
STUDENT_TERM_TABLE = _env("STUDENT_TERM_TABLE", "StudentTermStatus")

REQUESTS_BUCKET = _env("REQUESTS_BUCKET", "")
REPORTS_BUCKET = _env("REPORTS_BUCKET", "")

# Index names (must match template.yaml)
REGISTRATIONS_SEMESTER_INDEX = "SemesterProcessedIndex"
SECTIONS_SEMESTER_INDEX = "SemesterIndex"


def active_semesters():
    return [s.strip() for s in _env("ACTIVE_SEMESTERS", "2026-FALL").split(",") if s.strip()]


def fault_injection_enabled():
    return _env("ENABLE_FAULT_INJECTION", "false").lower() == "true"


LOCK_TTL_SECONDS = int(_env("LOCK_TTL_SECONDS", "900"))
MAX_COURSES_PER_REQUEST = int(_env("MAX_COURSES_PER_REQUEST", "8"))
RESULTS_PREFIX = _env("RESULTS_PREFIX", "results/")
