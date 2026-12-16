# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import _, models
from odoo.exceptions import UserError


class WmsPallet(models.Model):
    """Protection des palettes historisées dans un relevé d'occupation.

    ``wms_forfait_overrun`` ne possède pas le référentiel palette : cette
    extension n'ajoute aucun champ et ne modifie aucun comportement de
    ``wms_pallet``. Elle défend seulement l'invariant que ce module-ci
    porte — INV-068, ``len(overrun_pallet_ids) == overrun_count`` sur tout
    relevé en dépassement — contre la seule opération capable de le rompre :
    la suppression d'une palette référencée par un relevé.

    Sans elle, la clé étrangère de la table de relation étant cascadante par
    défaut, supprimer une palette du surplus faisait tomber
    ``len(overrun_pallet_ids)`` sous ``overrun_count`` sans erreur ni trace,
    et effaçait la traçabilité indispensable au calcul de la
    couverture du risque : on ne saurait plus de quelles palettes prendre la
    valeur déclarée.

    La contrainte réelle est en base (``ondelete='restrict'`` sur
    ``wms.occupancy.record.overrun_pallet_ids``) ; cette surcharge lui donne
    un message lisible et actionnable, avant l'IntegrityError.
    """

    _inherit = "wms.pallet"

    def unlink(self):
        # TASK-055 financial evidence has precedence over this module's
        # occupancy-retention explanation, regardless of addon MRO order.
        self._wms_check_no_risk_evidence_unlink()
        records = (
            self.env["wms.occupancy.record"]
            .sudo()
            .search([("overrun_pallet_ids", "in", self.ids)])
        )
        if records:
            blocked = records.overrun_pallet_ids & self
            # After the evidence check above, in any module order: @api.ondelete has none.
            # pylint: disable-next=no-raise-unlink
            raise UserError(
                _(
                    "Impossible de supprimer %(count)s palette(s) (%(names)s) : "
                    "elles sont historisées comme surplus dans %(records)s "
                    "relevé(s) d'occupation. L'identité des palettes en "
                    "dépassement est la base de calcul de la couverture du "
                    "risque et ne peut pas être effacée après coup. "
                    "Ces palettes redeviendront supprimables lorsque les "
                    "relevés concernés sortiront de la période de "
                    "conservation et seront purgés.",
                    count=len(blocked),
                    names=", ".join(blocked.mapped("display_name")[:5]),
                    records=len(records),
                )
            )
        return super().unlink()
