# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models


class StockMoveLine(models.Model):
    """Une ligne de sortie partie sans sa palette ne la prend pas après coup.

    Après le déplacement des quants, Odoo 20 repasse son contrôle de colis
    entier (fin de ``stock.move.line._action_done``, puis
    ``stock.picking._check_entire_pack``) : une ligne qui a pris autant de
    cartons qu'il en reste dans la palette y est marquée « colis entier », la
    palette en destination, alors que ses cartons sont partis sans elle. La
    palette entamée, restée dans l'allée, aurait alors cette sortie pour
    dernier mouvement (type de flux de son étiquette, ``wms_package_label``),
    et ``wms_pallet`` perdrait le lot pris (tâche 105). La marque est retirée
    avant que la sortie ne soit close, donc avant que ``wms_pallet`` ne lise
    ses lignes.
    """

    _inherit = "stock.move.line"

    def _action_done(self):
        loose = self.filtered(
            lambda line: line.picking_code == "outgoing"
            and line.package_id
            and not line.result_package_id
        )
        res = super()._action_done()
        remarked = loose.exists().filtered(
            lambda line: line.result_package_id == line.package_id
        )
        if remarked:
            remarked.write({"result_package_id": False, "is_entire_pack": False})
        return res
