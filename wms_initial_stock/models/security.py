# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Capacité privée, non sérialisable, des étapes d'un import du stock initial.

L'état, la trace et la confirmation d'un import, comme l'état, la qualification
et la palette de ses lignes, ne s'écrivent que par ses propres étapes : un appel
RPC ne peut pas forger cette identité d'objet.
"""

SERVER_STEP = object()
SERVER_STEP_KEY = "_wms_initial_stock_server_step"


def has_server_step(records):
    return records.env.context.get(SERVER_STEP_KEY) is SERVER_STEP


def with_server_step(records):
    return records.with_context(**{SERVER_STEP_KEY: SERVER_STEP})


def without_defaults(records, field_names):
    """Ces enregistrements, sans les valeurs par défaut de ces champs en contexte.

    À la création, Odoo complète les valeurs absentes par les clés
    ``default_<champ>`` du contexte (``_add_missing_default_values``) : un
    appelant poserait ainsi un champ réservé aux étapes de l'import sans le
    nommer dans les valeurs, et sans passer par la garde qui les lit.
    """
    keys = {"default_" + name for name in field_names}
    # The dictionary replaces the context, so these keys go: kwargs would keep them.
    # pylint: disable-next=context-overridden
    return records.with_context(
        {key: value for key, value in records.env.context.items() if key not in keys}
    )
