"""Names and rules specific to AgentFlow."""

import re

APP = "AgentFlow"
PREFIX = "AGENTFLOW"
TOKEN_PREFIX = "af"

# Shown on the OAuth consent page, after "wants to use ... as you."
CONSENT_NOTE = "It will run the flows you can run, and its runs will be recorded under your name."

# Requests that need the admin role, as (methods, path pattern). Everything else
# under /api needs only a signed-in user with the role for the surface used.
# Flows and schedules are not listed: any user may make one, and only its owner or an
# admin may change it (checked by the service and in the store's SQL).
_WRITE = {"POST", "PUT", "PATCH", "DELETE"}
ADMIN_ROUTES = [
    ({"PUT"}, re.compile(r"^/api/peers$")),
    ({"GET"}, re.compile(r"^/api/capacity$")),
    ({"PUT", "POST"}, re.compile(r"^/api/models(/test)?$")),
    ({"POST", "PUT", "PATCH", "DELETE"}, re.compile(r"^/api/mcp-servers(/.*)?$")),
    ({"GET", *_WRITE}, re.compile(r"^/api/auth/users(/.*)?$")),
    ({"GET", *_WRITE}, re.compile(r"^/api/notify/delivery$")),
    ({"GET", *_WRITE}, re.compile(r"^/api/search/settings$")),
]
