# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

"""Sélecteur « Stratégie de préparation » sur le bon de sortie (TASK-081).

La règle pose un défaut — FEFO, « privilégier l'écoulement des marchandises
selon les dates de consommation/expiration » — et exige une flexibilité
explicite : cinq autres modes, dont quatre qu'Odoo ne couvre pas nativement
au niveau du bon de sortie (lot imposé, article, palette précise, palette
entamée). L'orientation effective de la réservation vit sur ``stock.move``
(voir ``models/stock_move.py``) ; ce champ n'est que le sélecteur et sa
trace — INV-125.
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .security import check_server_owned


class StockPicking(models.Model):
    _inherit = "stock.picking"

    wms_picking_strategy = fields.Selection(
        selection=[
            ("fefo", "DLC / FEFO"),
            ("fifo", "FIFO"),
            ("lot_impose", "Lot imposé"),
            ("article", "Article"),
            ("palette_precise", "Palette précise"),
            ("palette_entamee", "Palette entamée"),
        ],
        string="Stratégie de préparation",
        default="fefo",
        required=True,
        tracking=True,
        help="Mode de sélection appliqué à la réservation de ce bon de sortie. "
        "FEFO est le défaut; un choix explicite reste possible et est "
        "tracé — le champ lui-même en fait foi après coup.",
    )
    wms_picking_strategy_pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        string="Palette précise",
        copy=False,
        help="Palette nommément désignée en mode « Palette précise ». Ignoré "
        "pour tout autre mode.",
    )
    wms_native_topup = fields.Boolean(
        string="Complément hors stratégie",
        compute="_compute_wms_native_topup",
        store=True,
        readonly=True,
        copy=False,
        help="Coché quand les palettes de la stratégie ne couvrent pas le "
        "besoin et qu'Odoo a réservé le reste ailleurs dans le stock ; le "
        "message du picking nomme l'article et la quantité. Suit la "
        "réservation en cours : décoché quand plus aucune ligne réservée hors "
        "stratégie ne reste.",
    )

    @api.depends(
        "move_ids.state",
        "move_ids.move_line_ids.wms_native_topup",
        "move_ids.move_line_ids.quantity",
    )
    def _compute_wms_native_topup(self):
        """Coché tant qu'une ligne marquée native garde une quantité, réservée
        ou prélevée.

        Les lignes d'un mouvement annulé ne comptent pas. Une ligne retirée,
        par déréservation complète ou partielle ou à la main, emporte sa
        marque avec elle ; une ligne mise à zéro dans les opérations
        détaillées reste en base mais ne compte plus : le drapeau suit
        exactement les lignes qui portent encore une quantité.
        """
        for picking in self:
            picking.wms_native_topup = any(
                line.wms_native_topup and not line.uom_id.is_zero(line.quantity)
                for move in picking.move_ids
                if move.state != "cancel"
                for line in move.move_line_ids
            )

    @api.model_create_multi
    def create(self, vals_list):
        check_server_owned(self, vals_list, ["wms_native_topup"])
        return super().create(vals_list)

    def write(self, vals):
        check_server_owned(self, [vals], ["wms_native_topup"])
        return super().write(vals)

    @api.constrains("wms_picking_strategy", "wms_picking_strategy_pallet_id")
    def _check_precise_pallet_owner(self):
        """Une palette précise d'un autre client est refusée, jamais servie.

        ``stock_owner_restriction`` reste opposable (Risk Signals de la tâche) : le
        sélecteur ne doit jamais permettre de contourner la ségrégation par
        propriétaire. Le contrôle porte ici sur le choix lui-même, dès
        l'écriture, plutôt que d'attendre la réservation — un refus tardif
        laisserait croire un instant que la sortie est possible.
        """
        for picking in self:
            pallet = picking.wms_picking_strategy_pallet_id
            if picking.wms_picking_strategy != "palette_precise" or not pallet:
                continue
            expected_owner = picking.owner_id or picking.partner_id
            if expected_owner and pallet.owner_id != expected_owner:
                raise ValidationError(
                    _(
                        "La palette %(pallet)s appartient à %(pallet_owner)s, "
                        "pas à %(expected)s : une palette précise ne peut "
                        "jamais être réservée pour un autre client "
                        "(stock_owner_restriction).",
                        pallet=pallet.name,
                        pallet_owner=pallet.owner_id.display_name,
                        expected=expected_owner.display_name,
                    )
                )
