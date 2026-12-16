# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import models


class StockInventory(models.Model):
    """« Terminer » dans la campagne de ``qs_stock_inventory_variance``.

    wms_security détache les quants comptés de l'ajustement avant de les
    appliquer, pour qu'OCA ne les rattache pas à la mauvaise ligne ; le socle
    refuse ce détachement et veut appliquer ses lignes dans la campagne, où il
    crée un écart par quant. Ici les quants restent dans leur campagne,
    s'appliquent par le chemin du socle, sous l'utilisateur réel, et chaque
    mouvement est rattaché par l'écart qui l'a créé, donc par son propriétaire
    et son colis.
    """

    _inherit = "stock.inventory"

    def action_state_to_done(self):
        # Ce module dépend de wms_security et du socle : cette surcharge passe
        # avant les leurs, quel que soit leur ordre. Le socle refuserait une
        # campagne qui garde des lignes comptées ; elles sont donc appliquées
        # ici, et les super() ne trouvent plus rien de compté.
        self.ensure_one()
        self._wms_check_can_finish()
        conflict = self._wms_apply_counted_quants()
        if conflict:
            return conflict
        return super().action_state_to_done()

    def _wms_apply_and_link(self, quants):
        self.ensure_one()
        kept = self._wms_bridge_lines_oca_may_touch(quants)
        # sudo : les écarts comptent, quel que soit ce que voit l'utilisateur.
        before = self.sudo().qs_variance_line_ids
        # Le chemin du socle, sous l'utilisateur réel : ses contrôles (motif,
        # recomptage, valideur) et la garde de wms_security le jugent.
        quants.action_apply_inventory()
        self._wms_bridge_restore(kept)
        moves = (self.sudo().qs_variance_line_ids - before).move_id.with_env(self.env)
        prefix = f"{self.name}: "
        for move in moves:
            reference = move.reference or ""
            # OCA a pu préfixer ce mouvement, une ou plusieurs fois.
            while reference.startswith(prefix):
                reference = reference[len(prefix):]
            move.reference = f"{prefix}{reference}" if reference else self.name
        moves.move_line_ids.inventory_adjustment_id = self

    def _wms_bridge_lines_oca_may_touch(self, quants):
        """{ligne: (ajustement, référence)} des lignes existantes qu'OCA peut
        choisir comme « dernière ligne » d'un quant appliqué.

        OCA trie les lignes de même article, lot et emplacement par date de
        création et prend la dernière. Une ligne existante n'est donc choisie
        que si elle porte la date la plus récente de ces lignes : quand
        l'application n'en crée pas (Odoo saute l'écart nul sous
        ``from_inverse_qty``), ou quand elle a été créée dans cette transaction,
        dont la date est celle des lignes nouvelles.

        La recherche est celle d'OCA, sous le même utilisateur (ses règles
        d'accès par société) et avec le même filtre de société : la ligne qu'il
        choisit est l'une des plus récentes de ce qu'il voit.
        """
        lines = self.env["stock.move.line"]
        for quant in quants:
            visible = lines.search(
                [
                    ("product_id", "=", quant.product_id.id),
                    ("lot_id", "=", quant.lot_id.id),
                    "|",
                    ("location_id", "=", quant.location_id.id),
                    ("location_dest_id", "=", quant.location_id.id),
                ],
                order="create_date asc",
            ).filtered(
                lambda line, quant=quant: not line.company_id.id
                or not quant.company_id.id
                or quant.company_id.id == line.company_id.id
            )
            if visible:
                latest = visible[-1].create_date
                lines |= visible.filtered(lambda line, d=latest: line.create_date == d)
        # sudo : relever et remettre les deux valeurs, quels que soient les droits.
        lines = lines.sudo()
        return {
            line: (line.inventory_adjustment_id, line.move_id.reference) for line in lines
        }

    def _wms_bridge_restore(self, kept):
        """Remet les deux valeurs qu'OCA a pu écrire sur une ligne existante.
        Ni la ligne ni le mouvement n'ont de fil de messages : rien d'autre
        n'est écrit."""
        for line, (adjustment, reference) in kept.items():
            if line.inventory_adjustment_id != adjustment:
                line.inventory_adjustment_id = adjustment
            if line.move_id.reference != reference:
                line.move_id.reference = reference
