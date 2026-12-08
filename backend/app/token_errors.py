"""Turn FABRIC token failures into something the user can act on.

FABlib exchanges a refresh token at the FABRIC Credential Manager (CM) for a
token scoped to the configured project. When the CM refuses — most often
because the project has expired — the reason sits in the HTTP response body,
which FABlib leaves out of the exception message ("Token refresh failed: 500:
HTTP request failed"). Callers then see either a generic internal error or
"No token available", neither of which says what to do.
"""
from __future__ import annotations

import json
import re
from typing import Optional

_MAX_DETAIL = 200
_CHAIN_DEPTH = 8

_CHOOSE_PROJECT = "Choose another project in Settings."
_SIGN_IN_AGAIN = (
    "Sign out of LoomAI and sign in again, or upload a new token in Settings."
)

# CM wording for a refresh token the identity provider no longer accepts.
_DEAD_REFRESH_TOKEN = re.compile(
    r"refresh token (was not accepted|is expired)|log in again|invalid_grant|"
    r"could not be associated with a pending flow",
    re.IGNORECASE,
)
_PROJECT_REFUSED = re.compile(r"is not active|not a member of project", re.IGNORECASE)


def _exception_chain(exc: BaseException):
    seen = 0
    while exc is not None and seen < _CHAIN_DEPTH:
        yield exc
        exc = exc.__cause__ or exc.__context__
        seen += 1


def _cm_detail(body: str) -> str:
    """The CM's own explanation from an error response body, or ''."""
    try:
        errors = json.loads(body).get("errors")
        detail = errors[0].get("details") or errors[0].get("message") or ""
    except (ValueError, AttributeError, IndexError, KeyError, TypeError):
        return ""
    if not isinstance(detail, str):
        return ""
    detail = " ".join(detail.split())
    if detail.lower().startswith("error:"):
        detail = detail[len("error:"):].strip()
    return detail[:_MAX_DETAIL]


def _project_label(project_id: str) -> str:
    return f"project {project_id}" if project_id else "the selected project"


def no_token_message(project_id: str = "") -> str:
    """Message for "we hold a refresh token but could not turn it into a token"."""
    return (
        f"LoomAI could not obtain a FABRIC token for {_project_label(project_id)}. "
        f"The project may be inactive, or you may no longer be a member of it. "
        f"{_CHOOSE_PROJECT} If that does not help: {_SIGN_IN_AGAIN}"
    )


def explain_token_failure(exc: BaseException, project_id: str = "") -> Optional[str]:
    """Return an actionable message if *exc* is a FABRIC token failure, else None.

    Only short, CM-authored reasons are passed through; token values and raw
    response bodies never are.
    """
    for err in _exception_chain(exc):
        if type(err).__name__ == "CredMgrHTTPError":
            detail = _cm_detail(getattr(err, "body_preview", "") or "")
            status = getattr(err, "status_code", None)
            if _PROJECT_REFUSED.search(detail):
                return (
                    f"FABRIC did not issue a token for {_project_label(project_id)}: "
                    f"{detail.rstrip('.!')}. {_CHOOSE_PROJECT}"
                )
            if status == 401 or _DEAD_REFRESH_TOKEN.search(detail):
                return f"Your FABRIC login has expired and could not be refreshed. {_SIGN_IN_AGAIN}"
            return None
    for err in _exception_chain(exc):
        if type(err).__name__ == "FabricManagerException" and "No id_token available" in str(err):
            return no_token_message(project_id)
    return None
