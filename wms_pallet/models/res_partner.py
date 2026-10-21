# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import api, models
from odoo.exceptions import UserError


class ResPartner(models.Model):
    """Le stock d'un contact ne change pas de client.

    Le portail, la facturation et la ségrégation lisent le partenaire
    commercial du propriétaire : rattacher à un autre client un contact qui
    détient du stock ou des palettes ferait passer sa marchandise à ce client.
    En Odoo 20, le partenaire commercial ne dépend que de ``parent_id``.
    """

    _inherit = "res.partner"

    def write(self, vals):
        # Le superutilisateur seul corrige un rattachement : la reprise de
        # données est une décision à part.
        if not self.env.su and ("parent_id" in vals or "commercial_partner_id" in vals):
            self._wms_check_commercial_partner_kept(vals)
        return super().write(vals)

    def _wms_check_commercial_partner_kept(self, vals):
        for partner in self:
            # Le partenaire commercial est recalculé depuis le parent après
            # l'écriture : un ``commercial_partner_id`` inchangé écrit avec un
            # nouveau parent ne dit pas où le contact finit.
            targets = []
            if "parent_id" in vals:
                parent = self.browse(vals["parent_id"])
                targets.append(parent.commercial_partner_id if parent else partner)
            if "commercial_partner_id" in vals:
                targets.append(self.browse(vals["commercial_partner_id"]))
            if all(target == partner.commercial_partner_id for target in targets):
                continue
            owner = partner._wms_stock_owner_in_tree()
            if owner:
                raise UserError(
                    self.env._(
                        "%(partner)s cannot be attached to another client: "
                        "%(owner)s owns stock or pallets in the warehouse, which "
                        "would then belong to that client. Create a new contact "
                        "under the other client instead.",
                        partner=partner.display_name,
                        owner=owner.display_name,
                    )
                )

    def _wms_stock_owner_in_tree(self):
        """Le premier partenaire de l'arbre de ``self`` (lui, ses contacts,
        archivés compris) propriétaire d'un quant non nul ou d'une palette en
        cours ; un enregistrement vide sinon."""
        self.ensure_one()
        # sudo : la garde vaut pour tout utilisateur, y compris celui qui ne
        # lit ni les contacts d'une autre société, ni le stock, ni les palettes.
        partners = (
            self.sudo()
            .with_context(active_test=False)
            .search([("id", "child_of", self.id)])
        )
        quant = (
            self.env["stock.quant"]
            .sudo()
            .search(self._wms_stock_owner_quant_domain(partners), limit=1)
        )
        if quant:
            return quant.owner_id
        pallet = (
            self.env["wms.pallet"]
            .sudo()
            .with_context(active_test=False)
            .search(self._wms_stock_owner_pallet_domain(partners), limit=1)
        )
        return pallet.owner_id

    @api.model
    def _wms_stock_owner_quant_domain(self, partners):
        return [("owner_id", "in", partners.ids), ("quantity", "!=", 0)]

    @api.model
    def _wms_stock_owner_pallet_domain(self, partners):
        # Une palette annulée, expédiée ou épuisée ne porte plus rien : elle
        # ne retient pas son contact chez son client pour toujours.
        return [
            ("owner_id", "in", partners.ids),
            ("state", "not in", ("cancelled", "shipped", "depleted")),
        ]
