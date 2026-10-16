# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, fields, models
from odoo.exceptions import AccessError

from .stock_picking import with_first_scan_guard

_SCANNED_STATES = ("done", "done_forced")

# Le changement de palette d'une ligne est posé par l'écran de scan seul :
# capacité privée, non sérialisable, comme celle du premier scan.
_PALLET_SWAP_GUARD = object()
_PALLET_SWAP_GUARD_KEY = "_wms_scan_enforce_pallet_swap_guard"
_PALLET_SWAP_FIELDS = frozenset(
    (
        "wms_swap_reason",
        "wms_swap_replaced_package_id",
        "wms_swap_user_id",
        "wms_swap_datetime",
    )
)


def _check_pallet_swap_guard(records, vals):
    if (
        _PALLET_SWAP_FIELDS.intersection(vals)
        and records.env.context.get(_PALLET_SWAP_GUARD_KEY) is not _PALLET_SWAP_GUARD
    ):
        raise AccessError(
            records.env._("The pallet change of a move line is recorded by the scan.")
        )


def _is_scan(vals):
    return bool(vals.get("barcode_scanned")) or (
        vals.get("barcode_scan_state") in _SCANNED_STATES
    )


def _check_scan_right(records, vals):
    """Un scan se pose par un utilisateur du stock, ou par du code en sudo.

    Odoo donne à tout utilisateur interne l'écriture des lignes de mouvement :
    sans cette garde, un profil sans rôle de stock (ADV, qualité) marquerait
    une ligne scannée par appel direct, et le contrôle de scan comme la date
    du premier scan seraient faussés.
    """
    if (
        _is_scan(vals)
        and not records.env.su
        and not records.env.user.has_group("stock.group_stock_user")
    ):
        raise AccessError(
            records.env._("Only a stock user can mark a move line as scanned.")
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

    Une palette prise à la place de la palette réservée garde sur sa ligne le
    motif donné au scan, la palette remplacée, l'utilisateur et la date
    (décision du 11 octobre 2026). Ces champs ne s'écrivent que par le scan.
    """

    _inherit = "stock.move.line"

    wms_swap_reason = fields.Char(
        string="Pallet Change Reason", readonly=True, copy=False
    )
    wms_swap_replaced_package_id = fields.Many2one(
        comodel_name="stock.package",
        string="Replaced Pallet",
        readonly=True,
        copy=False,
    )
    wms_swap_user_id = fields.Many2one(
        comodel_name="res.users",
        string="Pallet Changed By",
        readonly=True,
        copy=False,
    )
    wms_swap_datetime = fields.Datetime(
        string="Pallet Changed On", readonly=True, copy=False
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            _check_pallet_swap_guard(self, vals)
        lines = super().create(vals_list)
        scanned = lines.filtered(
            lambda line: line.barcode_scanned
            or line.barcode_scan_state in _SCANNED_STATES
        )
        # Sur les lignes créées, pas sur les valeurs reçues : une valeur par
        # défaut du contexte (``default_barcode_scanned``) poserait sinon un
        # scan sans contrôle. L'erreur annule la création.
        if scanned:
            _check_scan_right(self, {"barcode_scanned": True})
        scanned._wms_note_first_scan()
        return lines

    def write(self, vals):
        _check_pallet_swap_guard(self, vals)
        _check_scan_right(self, vals)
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

    def _wms_record_pallet_swap(self, replaced, reason):
        """Noter sur ces lignes la palette prise à la place de ``replaced``."""
        self.with_context(**{_PALLET_SWAP_GUARD_KEY: _PALLET_SWAP_GUARD}).write(
            {
                "wms_swap_reason": reason,
                "wms_swap_replaced_package_id": replaced.id,
                "wms_swap_user_id": self.env.user.id,
                "wms_swap_datetime": fields.Datetime.now(),
            }
        )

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
