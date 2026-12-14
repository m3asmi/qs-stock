# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le bon de livraison entreposage prend son nom français sur une base installée.

Recette client C.7 du 06/11/2026 : le menu Imprimer offrait deux « Bon de
livraison », le bon natif d'Odoo et le nôtre. Le nôtre s'appelle désormais
« Bon de livraison entreposage ». Sur une base déjà installée, la mise à jour
n'écrit que le nom anglais, et le chargement du fr.po ne remplace pas une
traduction existante : le français resterait « Bon de livraison ». Le script
pose le nouveau nom en fr_FR sur cette seule action, et seulement là où la
valeur est encore exactement l'ancienne : un libellé retouché sur la base
reste tel quel. Rejouable : après la mise à jour, l'ancienne valeur n'y est
plus.
"""
import logging

_logger = logging.getLogger(__name__)

OLD_NAME = "Bon de livraison"
NEW_NAME = "Bon de livraison entreposage"


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        SELECT count(*)
          FROM ir_act_report_xml act
          JOIN ir_model_data imd
            ON imd.res_id = act.id
           AND imd.module = 'wms_reports'
           AND imd.name = 'action_report_wms_delivery_note'
           AND imd.model = 'ir.actions.report'
        """
    )
    found = cr.fetchone()[0]
    cr.execute(
        """
        UPDATE ir_act_report_xml act
           SET name = act.name || jsonb_build_object('fr_FR', %s::text)
          FROM ir_model_data imd
         WHERE imd.module = 'wms_reports'
           AND imd.name = 'action_report_wms_delivery_note'
           AND imd.model = 'ir.actions.report'
           AND imd.res_id = act.id
           AND act.name->>'fr_FR' = %s
        """,
        (NEW_NAME, OLD_NAME),
    )
    _logger.info(
        "wms_reports: delivery note French name, %s action(s) found, %s renamed",
        found,
        cr.rowcount,
    )
