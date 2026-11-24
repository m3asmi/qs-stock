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


# The reception alert state is only set by successful transfer completion and
# by the queued digest. A caller-supplied context value cannot forge it.
_CONTRACT_ALERT_CONTEXT_KEY = "_wms_contract_alert_capability"
_CONTRACT_ALERT_CAPABILITY = object()


def has_contract_alert_capability(records):
    return records.env.context.get(_CONTRACT_ALERT_CONTEXT_KEY) is _CONTRACT_ALERT_CAPABILITY


def with_contract_alert_capability(records):
    return records.with_context(**{_CONTRACT_ALERT_CONTEXT_KEY: _CONTRACT_ALERT_CAPABILITY})


def has_risk_link_capability(records):
    return (
        records.env.context.get(_RISK_LINK_CONTEXT_KEY)
        is _RISK_LINK_CAPABILITY
    )


def with_risk_link_capability(records):
    return records.with_context(**{_RISK_LINK_CONTEXT_KEY: _RISK_LINK_CAPABILITY})


# Stock d'ouverture repris à la mise en service : sa couverture du risque a été
# facturée par l'ancien système (décision de Rachid du 9 octobre 2026). Seule la
# reprise (wms_initial_stock) détient cette capacité ; elle ne permet que de
# créer une palette déjà facturée, sans ligne de facture Odoo.
_PRIOR_RISK_COVERAGE_CONTEXT_KEY = "_wms_prior_risk_coverage_capability"
_PRIOR_RISK_COVERAGE_CAPABILITY = object()


def has_prior_risk_coverage_capability(records):
    return (
        records.env.context.get(_PRIOR_RISK_COVERAGE_CONTEXT_KEY)
        is _PRIOR_RISK_COVERAGE_CAPABILITY
    )


def with_prior_risk_coverage_capability(records):
    return records.with_context(
        **{_PRIOR_RISK_COVERAGE_CONTEXT_KEY: _PRIOR_RISK_COVERAGE_CAPABILITY}
    )


# « Extourner et créer une facture » : l'avoir complet ne crédite que ce que
# les avoirs déjà validés de sa facture ont laissé. Seul ``_reverse_moves``
# pose cette capacité ; ``_post`` la lit. Aucune clé de contexte venue d'un
# appel RPC ne déclenche ce report.
_PRIOR_CREDIT_NETTING_CONTEXT_KEY = "_wms_prior_credit_netting_capability"
_PRIOR_CREDIT_NETTING_CAPABILITY = object()


def has_prior_credit_netting_capability(records):
    return (
        records.env.context.get(_PRIOR_CREDIT_NETTING_CONTEXT_KEY)
        is _PRIOR_CREDIT_NETTING_CAPABILITY
    )


def with_prior_credit_netting_capability(records):
    return records.with_context(
        **{_PRIOR_CREDIT_NETTING_CONTEXT_KEY: _PRIOR_CREDIT_NETTING_CAPABILITY}
    )
