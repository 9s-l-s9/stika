class StikaError(Exception):
    """A user-actionable Stika error."""


class ConfigError(StikaError):
    pass


class ValidationError(StikaError):
    pass


class CommandError(StikaError):
    pass


class HarnessError(StikaError):
    pass


class GraderError(StikaError):
    """A measurement failure: the grader itself could not produce a score.

    Distinct from a poor score.  A missing executable, an unreadable
    expectation file, or a malformed grader response is evidence that the
    experiment is incomplete, not that the skill performed badly.
    """
