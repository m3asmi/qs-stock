# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import SUPERUSER_ID, api, models
from odoo.exceptions import UserError


class StockInventory(models.Model):
    """Seul un responsable termine un ajustement d'inventaire.

    OCA ``stock_inventory`` laisse tout utilisateur du stock clore un ajustement.
    Même règle que ``stock.quant._apply_inventory`` : le magasinier compte, un
    responsable termine, ce qui applique les comptages. Seulement pour un
    ajustement d'une société logistique 3PL (``res.company.wms_3pl``) ou sans
    société ; les autres sociétés suivent Odoo.
    """

    _inherit = "stock.inventory"

    def _wms_check_can_finish(self):
        if self.env.su or self.env.uid == SUPERUSER_ID:
            return
        if not self.filtered(
            lambda inventory: not inventory.company_id or inventory.company_id.wms_3pl
        ):
            return
        if not self.env.user.has_group("stock.group_stock_manager"):
            raise UserError(
                self.env._(
                    "Only a stock manager can finish an inventory adjustment: "
                    "the storekeeper counts, a manager applies the counts."
                )
            )

    # The state field is writable by every stock user (OCA ir.access.csv):
    # writing it to done directly would bypass the button.
    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        # Checked on the created records: a context default can set the state.
        records.filtered(lambda record: record.state == "done")._wms_check_can_finish()
        return records

    def write(self, vals):
        # Passé dans une société hors 3PL, l'ajustement sortirait de la règle.
        leaves_3pl = vals.get("company_id") and not (
            self.env["res.company"].browse(vals["company_id"]).wms_3pl
        )
        if vals.get("state") == "done" or leaves_3pl:
            self._wms_check_can_finish()
        result = super().write(vals)
        # Et sur la société d'arrivée : terminé en passant dans une société
        # 3PL, il y entrerait sans responsable.
        if vals.get("state") == "done" or "company_id" in vals:
            self.filtered(lambda record: record.state == "done")._wms_check_can_finish()
        return result

    def action_state_to_done(self):
        self.ensure_one()
        self._wms_check_can_finish()
        conflict = self._wms_apply_counted_quants()
        if conflict:
            return conflict
        return super().action_state_to_done()

    def _wms_get_counted_quants(self):
        self.ensure_one()
        return self.stock_quant_ids.filtered(
            lambda quant: quant.current_inventory_id == self
            and quant.inventory_quantity_set
        )

    def _wms_apply_counted_quants(self):
        """« Terminer » applique les écarts comptés (recette client, fiche E.1).

        OCA ``stock_inventory`` ne fait que clore l'ajustement : la quantité
        comptée resterait en attente et le stock inchangé. Dans une société 3PL
        (ou sans société), le responsable termine donc en appliquant les lignes
        comptées, par le chemin d'Odoo : un comptage dépassé par un mouvement
        ouvre l'assistant de conflit, et l'ajustement reste en cours.
        """
        self.ensure_one()
        if self.company_id and not self.company_id.wms_3pl:
            return False
        quants = self._wms_get_counted_quants()
        if not quants:
            return False
        if quants.filtered("is_outdated"):
            # L'assistant de conflit d'Odoo : rien n'est encore appliqué.
            return quants.action_apply_inventory()
        self._wms_apply_and_link(quants)
        return False

    def _wms_apply_and_link(self, quants):
        """Applique les quants comptés et rattache leurs mouvements à l'ajustement.

        OCA rattache chaque quant appliqué à la dernière ligne de son article,
        lot et emplacement, sans regarder le propriétaire ni le colis : sur
        plusieurs quants, deux propriétaires reçoivent la même ligne, l'autre
        n'est rattachée à rien. Les quants sont donc détachés de l'ajustement
        avant l'application, et l'ajustement reprend les mouvements créés.
        """
        self.ensure_one()
        moves = self.env["stock.move"]
        # Le plus grand id, lu hors règles d'accès : un mouvement d'une autre
        # société invisible ne doit pas abaisser la borne.
        last_move_id = moves.sudo().search([], order="id desc", limit=1).id or 0
        quants.write({"current_inventory_id": False, "to_do": False})
        quants.action_apply_inventory()
        moves = moves.search(
            [
                ("id", ">", last_move_id),
                ("is_inventory", "=", True),
                ("product_id", "in", quants.product_id.ids),
            ]
        )
        for move in moves:
            move.reference = (
                f"{self.name}: {move.reference}" if move.reference else self.name
            )
        moves.move_line_ids.inventory_adjustment_id = self
