# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, fields, models

from .stock_picking import with_first_scan_guard

_SCANNED_STATES = ("done", "done_forced")


def _is_scan(vals):
    return bool(vals.get("barcode_scanned")) or (
        vals.get("barcode_scan_state") in _SCANNED_STATES
    )


class StockMoveLine(models.Model):
    """Deux règles de scan sur la ligne de mouvement.

    Une ligne de sortie partie sans sa palette ne la prend pas après coup.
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

    Le premier scan d'un bon est noté sur le bon au moment du scan. La ligne
    scannée peut ensuite être supprimée (déréservation, correction) : la trace
    reste sur le bon, et la modification urgente de sa demande reste refusée
    (décision du 9 octobre 2026).
    """

    _inherit = "stock.move.line"

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines.filtered(
            lambda line: line.barcode_scanned
            or line.barcode_scan_state in _SCANNED_STATES
        )._wms_note_first_scan()
        return lines

    def write(self, vals):
        result = super().write(vals)
        if _is_scan(vals):
            self._wms_note_first_scan()
        return result

    def _wms_note_first_scan(self):
        pickings = self.picking_id.filtered(
            lambda picking: not picking.wms_first_scan_datetime
        )
        # ``sudo`` : le scanneur n'a pas forcément l'écriture du bon ; la date
        # est posée par ce seul chemin, sous sa garde. ``skip_validation_check``
        # : un bon en cours de validation (base_tier_validation) refuse toute
        # écriture d'un champ non autorisé ; cette trace ne doit jamais faire
        # échouer le scan.
        with_first_scan_guard(pickings.sudo()).with_context(
            skip_validation_check=True
        ).write({"wms_first_scan_datetime": fields.Datetime.now()})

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
