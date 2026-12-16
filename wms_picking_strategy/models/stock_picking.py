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
from odoo.exceptions import UserError, ValidationError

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
        clients_before = {}
        if {"owner_id", "partner_id"} & set(vals):
            clients_before = {picking.id: picking._wms_expected_owner() for picking in self}
        result = super().write(vals)
        if clients_before:
            self._wms_unreserve_after_client_change(clients_before)
        return result

    def _wms_unreserve_after_client_change(self, clients_before):
        """Le client d'une sortie non faite change : ses réservations tombent.

        Elles ont été prises pour l'ancien client ; comme Odoo quand un
        changement invalide une réservation, elles sont rendues, et la
        réservation suivante suit le nouveau client. Une ligne déjà prélevée
        ne se rend pas (``_do_unreserve`` la saute) : le changement est alors
        refusé. Hors société logistique 3PL, la réservation ne suit pas le
        client : rien ne tombe.
        """
        changed = self.filtered(
            lambda picking: picking.picking_type_code == "outgoing"
            and picking.company_id.wms_3pl
            and picking.state not in ("done", "cancel")
            and picking._wms_expected_owner() != clients_before[picking.id]
            and picking.move_ids.move_line_ids
        )
        for picking in changed:
            if picking.move_ids.move_line_ids.filtered("picked"):
                raise UserError(
                    _(
                        "La sortie %(picking)s a déjà des quantités prélevées "
                        "pour son client : son client ne peut plus changer. "
                        "Remettez à zéro les quantités prélevées, ou faites "
                        "une nouvelle sortie pour l'autre client.",
                        picking=picking.display_name,
                    )
                )
        if changed:
            changed.do_unreserve()

    @api.constrains(
        "wms_picking_strategy", "wms_picking_strategy_pallet_id", "owner_id", "partner_id"
    )
    def _check_precise_pallet_owner(self):
        """Une palette précise d'un autre client est refusée, jamais servie.

        ``stock_owner_restriction`` reste opposable (Risk Signals de la tâche) : le
        sélecteur ne doit jamais permettre de contourner la ségrégation par
        propriétaire. Le contrôle porte ici sur le choix lui-même, dès
        l'écriture, plutôt que d'attendre la réservation — un refus tardif
        laisserait croire un instant que la sortie est possible. Il se rejoue
        quand le client du bon change, et un bon sans client n'en désigne
        aucune : toute palette appartient à un client.
        """
        for picking in self:
            pallet = picking.wms_picking_strategy_pallet_id
            if picking.wms_picking_strategy != "palette_precise" or not pallet:
                continue
            expected_owner = picking._wms_expected_owner()
            if not expected_owner:
                raise ValidationError(
                    _(
                        "Le bon %(picking)s n'a pas de client : renseignez son "
                        "propriétaire (ou à défaut son contact) avant de "
                        "désigner la palette précise %(pallet)s.",
                        picking=picking.display_name,
                        pallet=pallet.name,
                    )
                )
            if pallet.owner_id.commercial_partner_id != expected_owner:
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

    def _wms_expected_owner(self):
        """Client de ce bon : son propriétaire, ou à défaut l'entité
        commerciale de son destinataire."""
        self.ensure_one()
        return (self.owner_id or self.partner_id).commercial_partner_id

    def action_assign(self):
        """Refuser la réservation d'une sortie de stock client sans client.

        ``stock.move._action_assign`` l'écarte sans bruit, pour ne pas faire
        échouer les réservations groupées ; la demande explicite, elle, dit
        quoi renseigner.
        """
        for picking in self:
            moves = picking.move_ids.filtered(
                lambda move: move.state not in ("cancel", "done")
            )
            if moves._wms_client_outgoing_without_owner():
                raise UserError(
                    _(
                        "La sortie %(picking)s n'a pas de client : renseignez "
                        "son propriétaire (ou à défaut son contact) avant de "
                        "réserver. Une sortie ne réserve que le stock de son "
                        "client.",
                        picking=picking.display_name,
                    )
                )
        return super().action_assign()
