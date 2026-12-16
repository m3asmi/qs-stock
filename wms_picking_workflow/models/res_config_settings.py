# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
# Vocabulaire du projet (dp-docs/domain/UBIQUITOUS_LANGUAGE.md) :
#   `Declared value`, `Reception 3PL`.

from odoo import api, fields, models

from .res_company import N3_MODE_SELECTION


class ResConfigSettings(models.TransientModel):
    """Les trois réglages de la règle N3, là où l'administrateur les cherche.

    Champs ordinaires, et non ``related`` : un champ lié s'inverse seul, ce qui
    écrirait le mode avant le seuil et ferait lever la contrainte au moment même
    où quelqu'un tente d'armer le mode conditionnel. ``set_values`` écrit les
    trois ensemble, donc la contrainte juge l'état final voulu.

    Le seuil est déclaré ``Float`` ici, pas ``Monetary`` : ``res.config.settings``
    ne porte ``currency_id`` que si ``account`` est installé, et ce module ne
    dépend pas de la comptabilité. Un ``Monetary`` y ferait échouer le montage du
    registre sur toute base sans ``account``. Le montant reste un ``Monetary`` sur
    ``res.company``, qui porte nativement sa devise.
    """

    _inherit = "res.config.settings"

    wms_n3_mode = fields.Selection(
        selection=N3_MODE_SELECTION,
        string="Validation finale des réceptions",
    )
    wms_seuil_n3 = fields.Float(
        string="Seuil de valeur déclarée (validation finale)",
    )
    wms_taux_ecart_n3 = fields.Float(
        string="Écart déclenchant la validation finale (%)",
    )

    @api.model
    def get_values(self):
        res = super().get_values()
        company = self.env.company
        res.update(
            wms_n3_mode=company.wms_n3_mode,
            wms_seuil_n3=company.wms_seuil_n3,
            wms_taux_ecart_n3=company.wms_taux_ecart_n3,
        )
        return res

    # pylint: disable-next=missing-return  # set_values returns nothing
    def set_values(self):
        super().set_values()
        for record in self:
            record.company_id.write(
                {
                    "wms_n3_mode": record.wms_n3_mode,
                    "wms_seuil_n3": record.wms_seuil_n3,
                    "wms_taux_ecart_n3": record.wms_taux_ecart_n3,
                }
            )
