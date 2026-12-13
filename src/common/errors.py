"""Custom error types.

AWS Step Functions sees the *class name* of an exception raised by a Lambda
function as the error name. The Retry / Catch blocks in the workflow
definitions match on these names, so do not rename them without updating
statemachines/*.asl.json.
"""


class TransientServiceError(Exception):
    """A temporary failure (throttling, timeout, dependency unavailable). Retried by the workflow."""


class PermanentServiceError(Exception):
    """A failure that will not go away by retrying (bad data, missing table...). Not retried; caught."""


class StudentBusyError(Exception):
    """Another registration of the same student/semester is currently being processed. Retried with back-off."""


class EnrollmentContentionError(Exception):
    """DynamoDB transaction conflict while enrolling (concurrent writers on the same item). Retried."""


class NotificationServiceError(Exception):
    """The (simulated) notification provider failed. Retried, then caught without touching enrolments."""
