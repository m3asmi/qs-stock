# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Jeton serveur propre au module, pour les champs que seule la réservation pose.

Même forme que ``wms_outbound_request.models.security`` : un objet dont seule
l'identité compte, qu'un contexte RPC ne peut pas forger. Un jeton propre au
module plutôt qu'emprunté : la faille d'un module n'ouvre pas l'autre.
"""

from odoo import _
from odoo.exceptions import UserError

SERVER_GUARD = object()
SERVER_GUARD_CONTEXT_KEY = "_wms_picking_strategy_server_guard"


def has_server_guard(recordset):
    """An RPC context cannot forge this identity-only server capability."""
    return recordset.env.context.get(SERVER_GUARD_CONTEXT_KEY) is SERVER_GUARD


def with_server_guard(recordset):
    """Return the recordset carrying the server capability."""
    return recordset.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD})


def check_server_owned(recordset, vals_list, field_names):
    """Refuser l'écriture de ces champs hors du code du module.

    Le superutilisateur n'en est pas dispensé : ces champs sont une trace de
    la réservation, que rien d'autre ne doit poser. Les clés ``default_`` du
    contexte sont refusées aussi : à la création, Odoo s'en sert pour remplir
    les valeurs absentes, après ce contrôle.
    """
    if has_server_guard(recordset):
        return
    context = recordset.env.context
    for name in field_names:
        if any(name in vals for vals in vals_list) or "default_" + name in context:
            raise UserError(
                _(
                    "Le complément hors stratégie est posé par la réservation "
                    "seule, jamais à la main."
                )
            )
