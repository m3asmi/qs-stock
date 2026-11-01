# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Rendre au menu de l'Inventaire son nom « Fiches de contrôle » (01/11/2026).

Le catalogue français traduisait ce menu par « Contrôles de réception », nom de
l'action et de la liste, alors que le menu de la facturation, qui ouvre la même
action, s'appelle « Fiches de contrôle ». Le catalogue est corrigé, mais Odoo
n'efface jamais une traduction déjà enregistrée : ni un rechargement des
traductions, même en écrasant, ni la mise à jour du module n'y touchent.

Ici, une langue autre que l'anglais dont le nom vaut encore exactement
« Contrôles de réception » est retirée : le menu lit alors son nom d'origine.
Un nom posé à la main, différent, reste. Rejouable : une seconde passe ne
trouve plus rien.
"""
import logging

_logger = logging.getLogger(__name__)

STALE = "Contrôles de réception"


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        UPDATE ir_ui_menu m
           SET name = (
                 SELECT jsonb_object_agg(t.key, t.value)
                   FROM jsonb_each(m.name) t
                  WHERE t.key = 'en_US' OR t.value <> to_jsonb(%(stale)s::text)
               )
          FROM ir_model_data d
         WHERE d.model = 'ir.ui.menu'
           AND d.module = 'wms_reception_control'
           AND d.name = 'wms_reception_control_action_menuitem'
           AND d.res_id = m.id
           AND EXISTS (
                 SELECT 1
                   FROM jsonb_each_text(m.name) t
                  WHERE t.key <> 'en_US' AND t.value = %(stale)s
               )
        """,
        {"stale": STALE},
    )
    _logger.info(
        "wms_reception_control: stale French name cleared on %s Inventory menu(s).",
        cr.rowcount,
    )
