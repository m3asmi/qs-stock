# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Process-local capabilities for Recurring contract financial evidence writes."""

_EVIDENCE_WRITE_CONTEXT_KEY = "_wms_evidence_write_capability"
_EVIDENCE_WRITE_CAPABILITY = object()

_RISK_LINK_CONTEXT_KEY = "_wms_risk_link_capability"
_RISK_LINK_CAPABILITY = object()


def has_evidence_write_capability(records):
    return (
        records.env.context.get(_EVIDENCE_WRITE_CONTEXT_KEY)
        is _EVIDENCE_WRITE_CAPABILITY
    )


def with_evidence_write_capability(records):
    return records.with_context(
        **{_EVIDENCE_WRITE_CONTEXT_KEY: _EVIDENCE_WRITE_CAPABILITY}
    )


def has_risk_link_capability(records):
    return (
        records.env.context.get(_RISK_LINK_CONTEXT_KEY)
        is _RISK_LINK_CAPABILITY
    )


def with_risk_link_capability(records):
    return records.with_context(**{_RISK_LINK_CONTEXT_KEY: _RISK_LINK_CAPABILITY})
