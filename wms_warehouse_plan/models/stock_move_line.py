# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une position inactive refuse le stock qui entre (décision du 12 octobre 2026).

Le plan d'adressage la dit « créée mais interdite à l'affectation ». Le moteur
ne la propose déjà plus ; un mouvement saisi à la main, un rangement ou une
réception y entraient pourtant. Le refus suit donc les chemins de la
réservation d'un client (``wms_location_engine``) : ``_action_done``, et la
ligne faite créée ou corrigée, qui replace le stock sans lui.

Seule la destination elle-même compte, comme pour le moteur : le motif se
pose sur une position, jamais sur un rayon. Reste permis ce qui n'ajoute pas
de stock venu d'ailleurs : sortir de la position, un vrai comptage sur place
(depuis l'emplacement d'inventaire), un mouvement qui y reste
(reconditionnement).
"""
from collections import defaultdict

from odoo import _, api, models
from odoo.exceptions import ValidationError


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    # Les champs dont la correction, sur une ligne faite, replace le stock
    # (`stock.move.line.write` d'Odoo 20). ``quant_id`` y est développé par
    # ``_copy_quant_info`` en source, lot, colis et propriétaire.
    _WMS_QUANT_TRIGGER_FIELDS = frozenset(
        {
            "quant_id",
            "location_id",
            "location_dest_id",
            "lot_id",
            "package_id",
            "result_package_id",
            "owner_id",
            "uom_id",
            "quantity",
            "product_id",
        }
    )

    def _action_done(self):
        self._wms_check_inactive_destination()
        return super()._action_done()

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines.filtered(lambda line: line.state == "done")._wms_check_inactive_destination()
        return lines

    def write(self, vals):
        """Une ligne faite corrigée est jugée sur son effet net : refusée si,
        après la correction, une position inactive reçoit d'elle plus d'un
        article qu'avant. Une ligne fait entrer dans sa destination et sortir
        de sa source : sortir moins d'une position inactive, ou en changer la
        source, lui rend du stock. Le bilan est tenu ligne par ligne : une
        entrée de plus n'est pas compensée par une sortie de plus sur une
        autre ligne corrigée en même temps."""
        done = self.browse()
        if self._WMS_QUANT_TRIGGER_FIELDS & vals.keys():
            done = self.filtered(lambda line: line.state == "done")
        # Un comptage n'est exempté que sur place : redirigé, il entre.
        count_exempt = "location_dest_id" not in vals
        before = done._wms_inactive_net(count_exempt)
        res = super().write(vals)
        after = done._wms_inactive_net(count_exempt)
        for key in after.keys() | before.keys():
            line, location, product = key[:3]
            if product.uom_id.compare(after.get(key, 0.0), before.get(key, 0.0)) > 0:
                # La position peut ne plus figurer sur la ligne (source
                # changée), ni l'article (article changé) : nommer l'article.
                line._wms_raise_inactive_refusal(
                    location, item=line._wms_pallet() or product
                )
        return res

    def _action_reset_to_progress(self):
        """Remettre en cours une ligne faite rend sa quantité à sa source par
        ``_synchronize_quant``, sans passer par ``write`` : refusé quand
        cette source est une position inactive."""
        for line in self:
            source = line.location_id
            if (
                source.wms_inactive_reason
                and source != line.location_dest_id
                and line.product_id.is_storable
                and not line.uom_id.is_zero(line.quantity_product_uom)
            ):
                line._wms_raise_inactive_refusal(source)
        return super()._action_reset_to_progress()

    def _wms_is_real_count(self):
        """Une ligne d'inventaire venue de l'emplacement d'inventaire, qui
        compte la position même de son ajustement : la destination de la
        ligne est celle du mouvement d'inventaire. Ni le seul drapeau
        ``is_inventory``, ni un comptage redirigé n'exemptent rien."""
        self.ensure_one()
        move = self.move_id
        return (
            self.location_id.usage == "inventory"
            and move.is_inventory
            and move.location_dest_id == self.location_dest_id
        )

    def _wms_inactive_net(self, count_exempt):
        """``{(ligne, position inactive, article, lot, colis, propriétaire):
        quantité nette reçue}``, en unité de l'article : + pour la
        destination (colis d'arrivée), − pour la source (colis source), rien
        pour une ligne restée sur place. L'identité complète du quant est
        dans la clé : substituer un lot, un colis ou un propriétaire à
        quantité égale fait entrer un autre stock."""
        net = defaultdict(float)
        for line in self:
            source, destination = line.location_id, line.location_dest_id
            if source == destination:
                continue
            quantity = line.quantity_product_uom
            identity = (line.product_id, line.lot_id)
            if source.wms_inactive_reason:
                key = (line, source, *identity, line.package_id, line.owner_id)
                net[key] -= quantity
            if destination.wms_inactive_reason and not (
                count_exempt and line._wms_is_real_count()
            ):
                key = (line, destination, *identity, line.result_package_id, line.owner_id)
                net[key] += quantity
        return net

    def _wms_check_inactive_destination(self):
        for line in self:
            destination = line.location_dest_id
            if (
                not destination.wms_inactive_reason
                or line.location_id == destination
                or line._wms_is_real_count()
                or line.product_id.uom_id.compare(line.quantity_product_uom, 0) <= 0
            ):
                continue
            line._wms_raise_inactive_refusal(destination)

    def _wms_raise_inactive_refusal(self, destination, item=None):
        self.ensure_one()
        item = item or self._wms_pallet() or self.product_id
        reasons = dict(
            destination._fields["wms_inactive_reason"]._description_selection(self.env)
        )
        raise ValidationError(
            _(
                "%(location)s is inactive (%(reason)s): %(item)s cannot be "
                "put there.",
                location=destination.display_name,
                reason=reasons.get(
                    destination.wms_inactive_reason, destination.wms_inactive_reason
                ),
                item=item.sudo().display_name,
            )
        )
