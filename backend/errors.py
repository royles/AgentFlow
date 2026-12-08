"""Errors the API and the MCP tools both understand."""


class BadRequest(Exception):
    """The caller asked for something the service will not do."""


class NotFound(Exception):
    """The flow, run or schedule does not exist, or the caller may not see it."""


class Forbidden(Exception):
    """The caller may see this, but not change it: only its owner or an admin can."""


class Busy(BadRequest):
    """The app is at its limit for now; the caller can try again shortly."""
