"""Middleware that opens a provenance window around mutating requests.

Every ``POST`` / ``PUT`` / ``PATCH`` / ``DELETE`` request carries a pending
:class:`ActionTrace` draft holding the submitted payload, the actor, the method,
the path and the resolved view. The draft is materialised as a real row only
when the request actually writes a tracked row — inside the same transaction as
that first write (see :func:`apps.app_audit.context.record_save`) — so a
request that only fails validation (or only touches the session) leaves no
trace, and a rolled-back write takes its trace with it. The final status is
written once the response has been produced, when the trace survived.
"""

from . import context as provenance
from .models import TraceStatus

_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class ActionTraceMiddleware:
    """Record a provenance trace around mutating requests."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not provenance.is_enabled() or request.method not in _MUTATING_METHODS:
            return self.get_response(request)

        draft = provenance.start_trace(request)
        draft_token = provenance.set_draft(draft)
        trace_token = provenance.set_trace(None)
        try:
            response = self.get_response(request)
        except Exception as exc:
            provenance.finish_trace(
                status=TraceStatus.FAILED,
                error=str(exc) or type(exc).__name__,
            )
            raise
        else:
            provenance.finish_trace()
            return response
        finally:
            provenance.reset_draft(draft_token)
            provenance.reset_trace(trace_token)
