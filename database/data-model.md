# DynamoDB data model

All tables are created by `template.yaml`, are named `<stack-name>-<Table>` and use on-demand
(PAY_PER_REQUEST) capacity. Sample data lives in `database/seed/*.json` and is loaded with
`scripts/seed_database.py`. All people, grades and balances are fictional.

## Mapping of the required logical entities

| Required entity | Table | Partition key | Sort key | Other attributes |
|---|---|---|---|---|
| Students | `Students` | `studentId` | - | `name`, `email`, `enrolmentStatus` (ACTIVE / INACTIVE / SUSPENDED / GRADUATED), `registrationHold` (optional), `tuitionStatus` (PAID / OUTSTANDING), `outstandingBalance`, `maxCredits`, `program` |
| Courses | `Courses` | `courseId` | - | `courseName`, `credits`, `department` |
| Course Sections | `CourseSections` | `courseId` | `sectionKey` = `<semester>#<sectionId>` | `sectionId`, `semester`, `courseSection` = `<courseId>#<sectionId>`, `courseName`, `capacity`, `enrolledCount`, `seedEnrolledCount`, `schedule` (list of `{day, start, end}`), `instructor`, `lastEnrolmentAt` |
| Course Prerequisites | `CoursePrerequisites` | `courseId` | `prerequisiteCourseId` | - |
| Academic History | `AcademicHistory` | `studentId` | `courseAttempt` = `<courseId>#<term>` | `courseId`, `term`, `completionStatus` (COMPLETED / FAILED / WITHDRAWN / IN_PROGRESS), `grade` |
| Registration Requests | `Registrations` | `registrationId` | - | `studentId`, `semester`, `status` (PROCESSING / APPROVED / PARTIALLY_APPROVED / REJECTED / FAILED), `receivedAt`, `processedAt`, `rejectionReason`, `validationErrors`, `approvedCount`, `rejectedCount`, `failedCount`, `approvedCredits`, `approvedCourses`, `sourceBucket`, `sourceKey`, `executionId`, `duplicateSubmissions`, `notificationStatus` (PENDING / SENT / FAILED / NOT_SENT), `notificationMessage`, `failedStep`, `errorType`, `errorMessage` |
| Registration Items | `RegistrationItems` | `registrationId` | `itemKey` = `<courseId>#<sectionId>` | `courseId`, `sectionId`, `studentId`, `semester`, `priority`, `registrationStatus` (APPROVED / REJECTED / FAILED), `rejectionReason`, `details`, `credits` |
| *(enrolment state)* | `Enrollments` | `studentTerm` = `<studentId>#<semester>` | `courseId` | `sectionId`, `studentId`, `semester`, `registrationId`, `sectionRef`, `credits`, `schedule`, `enrolledAt` |
| *(per-student counters / lock)* | `StudentTermStatus` | `studentId` | `semester` | `registeredCredits`, `lockedBy`, `lockExpiresAt`, `lockAcquiredAt` |

## Secondary indexes

| Table | Index | Keys | Used by |
|---|---|---|---|
| `CourseSections` | `SemesterIndex` | `semester` / `courseSection` | AggregateSections (report: all sections of a semester) |
| `Registrations` | `SemesterProcessedIndex` | `semester` / `processedAt` | AggregateRegistrations (report). *Sparse*: only finished registrations have `processedAt`. |
| `Registrations` | `StudentIndex` | `studentId` / `receivedAt` | Ad-hoc lookup of a student's requests (demo / support) |
| `Enrollments` | `SectionIndex` | `sectionRef` / `studentId` | List of students enrolled in a section (class list) |

## Why these keys

* **`Enrollments` key = (student+semester, courseId).** A student can hold at most one section of a
  course per semester. A conditional `Put` with `attribute_not_exists(courseId)` therefore makes
  duplicate enrolments impossible, even if two different requests or a retry try to create one.
* **`enrolledCount` is stored on the section** and changed only inside the enrolment transaction
  with `enrolledCount < capacity` as condition. Remaining capacity and occupancy are *calculated*
  (`capacity - enrolledCount`). Counting `Enrollments` rows on every request would need a query per
  section and cannot be used in a condition expression, so it could not stop over-booking.
* **`registeredCredits` is stored** in `StudentTermStatus` and incremented in the same transaction
  with the condition `registeredCredits <= maxCredits - credits`. It is the authoritative guard for
  the credit limit when requests race. The same value can be recomputed from `Enrollments`
  (`ResolveScheduleAndCredits` does so for its early decision).
* **`seedEnrolledCount`** keeps the enrolment that existed before the demo (students that are not part
  of the fictional data set), so `seed_database.py --reset` can restore the initial state.

## The enrolment transaction (EnrollCourse)

```
TransactWriteItems
 [0] Put    Enrollments(studentTerm, courseId)         IF attribute_not_exists(courseId)
 [1] Update CourseSections SET enrolledCount += 1       IF enrolledCount < capacity
 [2] Update StudentTermStatus SET registeredCredits += c IF registeredCredits <= maxCredits - c
```
All three succeed or none does. Which condition failed is read from `CancellationReasons`
(index 0 -> ALREADY_ENROLLED, 1 -> SECTION_FULL, 2 -> CREDIT_LIMIT_EXCEEDED).
`TransactionConflict` is raised as `EnrollmentContentionError` and retried by the workflow.

## Sample data overview (2026-FALL)

| Student | Situation | Used in |
|---|---|---|
| STU-101 Elif Arslan | eligible, all prerequisites | T1, T12, T7b |
| STU-102 Mert Kaya | INACTIVE | T2a |
| STU-103 Zeynep Celik | outstanding tuition 15,000 TRY | T3 |
| STU-104 Can Yilmaz | failed SE2224 (prerequisite of SE4458) | T4 |
| STU-105 Deniz Sahin | requests full section SE4475-01 | T5 |
| STU-106 Ece Demir | requests overlapping sections | T7a |
| STU-107 Burak Ozturk | maxCredits = 6 | T8 |
| STU-108 Selin Aydin | transient failure injected | T9 |
| STU-109 Emre Koc | permanent failure injected | T10 |
| STU-110 Ayse Polat | duplicate upload | T11 |
| STU-111 Kerem Aksoy | six course lines, mixed outcomes | T6 |
| STU-112 / STU-113 | compete for the last seat of SE4410-01 (19/20) | T14 |
| STU-114 Derya Kurt | notification failure injected | T15 |
| STU-999 | does not exist | T2b |

| Section | Capacity | Seed enrolment | Timetable |
|---|---|---|---|
| SE4458-01 | 40 | 12 | MON 09:00-11:50 |
| SE4458-02 | 40 | 5 | THU 13:00-15:50 |
| SE3355-01 | 35 | 10 | MON 13:00-15:50 |
| SE3355-02 | 35 | 8 | TUE 09:00-11:50 |
| SE4402-01 | 30 | 3 | WED 09:00-11:50 |
| SE3308-01 | 40 | 20 | MON 10:00-12:50 (overlaps SE4458-01) |
| SE3354-01 | 50 | 30 | FRI 09:00-11:50 |
| SE4475-01 | 25 | 25 | THU 09:00-11:50 (full) |
| SE4410-01 | 20 | 19 | WED 13:00-15:50 (one seat left) |
| MATH2201-01 | 60 | 40 | TUE 13:00-15:50 |
| SE2224-01 | 45 | 30 | FRI 13:00-15:50 |

Prerequisites: SE2224, SE2230 <- SE1105; SE3308 <- SE2224; SE3355, SE4402 <- SE2230;
SE4410 <- SE3308; SE4458 <- SE2224 + SE2230; SE4475 <- MATH2201.
