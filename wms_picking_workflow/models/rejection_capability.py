# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Process-local permission for the picking's validated rejection action."""

_REJECTION_CONTEXT_KEY = "_wms_picking_rejection_capability"
_REJECTION_CAPABILITY = object()


def has_rejection_capability(reviews):
    """An RPC caller cannot forge the identity of this non-serializable object."""
    return reviews.env.context.get(_REJECTION_CONTEXT_KEY) is _REJECTION_CAPABILITY


def with_rejection_capability(reviews):
    """Keep OCA's reviewer and company permissions while authorizing the write."""
    return reviews.with_context(**{_REJECTION_CONTEXT_KEY: _REJECTION_CAPABILITY})
