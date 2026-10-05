# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    wms_pallet_processed = fields.Boolean(
        string="Entame enregistrée",
        default=False,
        copy=False,
        index=True,
        help=(
            "Marqueur d'audit : la ligne a déjà été prise en compte dans le "
            "réalignement de la quantité résiduelle d'une palette."
        ),
    )

    def _wms_pallet_register_move(self):
        """Réaligner les palettes touchées sur la vérité de leurs quants.

        La version d'origine reconnaissait une sortie au signal « la ligne a un
        `package_id` et pas de `result_package_id` », puis **décrémentait** la
        palette du delta de la ligne. Deux défauts structurels :

        1. Le prédicat n'observait pas la marchandise, il pariait sur un
           comportement du cœur qui n'est pas systématique (colis réutilisable,
           contexte `bypass_entire_pack`).
        2. La décrémentation était un lire-modifier-écrire sans verrou, et
           divergeait fatalement de l'action de recalcul, qui, elle, lisait les
           quants.

        On ne regarde donc plus que ceci : quelles palettes ce mouvement
        touche-t-il, et que disent les quants de leur colis **après** que le
        cœur a fait son travail. La quantité de la ligne ne sert plus qu'à
        orienter l'imputation FEFO sur le bon lot.

        `wms_pallet_processed` reste posé : il n'est plus nécessaire à
        l'idempotence — reposer une valeur absolue est idempotent par
        construction — mais il documente les lignes déjà prises en compte et
        évite de relire les quants sans raison.
        """
        candidates = self.filtered(
            lambda line: line.state == "done"
            and not line.wms_pallet_processed
            and (line.package_id or line.result_package_id)
        )
        if not candidates:
            return
        package_ids = list(set(candidates.package_id.ids) | set(candidates.result_package_id.ids))
        pallets = self.env["wms.pallet"].search([("package_id", "in", package_ids)])
        for pallet in pallets:
            package = pallet.package_id
            # Une ligne qui sort du colis sans y être remise désigne le lot que
            # le magasinier a effectivement prélevé ; c'est la seule information
            # que la ligne apporte encore.
            outgoing = candidates.filtered(
                lambda line, pkg=package: line.package_id == pkg
                and line.result_package_id != pkg
            )
            lot_hints = {}
            for line in outgoing:
                if line.lot_id:
                    lot_hints[line.lot_id.id] = lot_hints.get(line.lot_id.id, 0) + int(
                        line.quantity
                    )
            pallet._wms_sync_from_quants(lot_hints=lot_hints)
        # Marchandise sans palette : la société stocke aussi son
        # propre matériel, qui n'a aucune raison d'être palettisé — les lignes
        # sont marquées comme les autres, sans effet.
        candidates.write({"wms_pallet_processed": True})
