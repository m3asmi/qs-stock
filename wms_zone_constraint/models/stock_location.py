# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import _, fields, models
from odoo.exceptions import ValidationError


class StockLocation(models.Model):
    _inherit = "stock.location"

    wms_zone_category_id = fields.Many2one(
        comodel_name="wms.zone.category",
        string="Zone Storage Category",
        help="Storage category for this zone. "
        "Stock moves into this zone will be blocked if the product's "
        "storage category is declared incompatible.",
    )

    def write(self, vals):
        if "wms_zone_category_id" not in vals:
            return super().write(vals)
        before = {location.id: location.wms_zone_category_id for location in self}
        res = super().write(vals)
        self.filtered(
            lambda location: location.wms_zone_category_id != before[location.id]
        )._wms_check_reclassification()
        return res

    def _wms_check_reclassification(self):
        """Décision du 22 octobre 2026 : une zone ne prend une catégorie
        incompatible avec le stock qu'elle porte déjà, elle ou ses
        descendants, que sous dérogation sanitaire active, comme un
        mouvement. Même règle, même résolution de la catégorie (palette,
        puis article) et des zones (``_wms_destination_zones``, la chambre
        comprise), mêmes dérogations (``_wms_zone_pair_refusal``). Une
        catégorie vidée ou archivée ne contrôle rien."""
        for location in self.filtered(
            lambda loc: loc.wms_zone_category_id.active
        ):
            goods = location._wms_reclassification_refused_goods()
            if goods:
                raise ValidationError(
                    _(
                        "Cannot set the zone category '%(category)s' on "
                        "'%(location)s': it holds goods incompatible with this "
                        "category, without an active sanitary derogation:\n"
                        "%(goods)s",
                        category=location.wms_zone_category_id.name,
                        location=location.display_name,
                        goods="\n".join(goods),
                    )
                )

    def _wms_reclassification_refused_goods(self):
        """Une ligne par palette (ou article hors palette) que le contrôle des
        mouvements refuserait dans cette zone, avec son emplacement."""
        self.ensure_one()
        Move = self.env["stock.move"]
        # sudo : la garde voit tout le stock de la zone, quels que soient la
        # société ou le propriétaire que l'utilisateur peut lire.
        quants = self.env["stock.quant"].sudo().search(
            [("location_id", "child_of", self.id), ("quantity", ">", 0)]
        )
        lines = []
        for quant in quants:
            if self not in Move._wms_destination_zones(quant.location_id):
                continue
            for pallet_ref in Move._wms_package_pallet_refs(quant.package_id):
                if not Move._wms_zone_pair_refusal(
                    quant.product_id, quant.location_id, self, pallet_ref=pallet_ref
                ):
                    continue
                line = self._wms_reclassification_goods_line(quant, pallet_ref)
                if line not in lines:
                    lines.append(line)
        return lines

    def _wms_reclassification_goods_line(self, quant, pallet_ref):
        if not pallet_ref:
            return _(
                "- %(product)s (no pallet) in %(location)s",
                product=quant.product_id.display_name,
                location=quant.location_id.display_name,
            )
        model_name, res_id = pallet_ref.split(",")
        # sudo : la palette se lit comme dans _wms_resolve_pallet_refs.
        pallet = self.env[model_name].sudo().browse(int(res_id))
        return _(
            "- pallet %(pallet)s (%(product)s) in %(location)s",
            pallet=pallet.display_name,
            product=quant.product_id.display_name,
            location=quant.location_id.display_name,
        )
