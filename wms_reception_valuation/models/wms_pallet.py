# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Lien palette → réception (TASK-055).

``wms.pallet`` ne portait jusqu'ici aucune référence à la réception
(``stock.picking``) qui l'a fait entrer en stock — un cas réel montre
pourtant une réception qui mélange plusieurs palettes
(850 kg / 65 DH et 720 kg / 70 DH), ce que l'agrégat
``stock.picking.wms_valeur_declaree`` doit désormais recalculer.

``wms_reception_valuation`` possède ce lien (et non ``wms_3pl_billing`` ni
``wms_pallet``) : c'est le seul module dont la responsabilité est
justement de porter un agrégat de lecture par réception (ownership_boundaries
de TASK-055 — « wms_reception_valuation ne possède plus qu'un agrégat de
lecture »).
"""
from odoo import _, api, fields, models
from odoo.exceptions import AccessError

# Non-serializable: an RPC caller cannot forge it through the context. Held only
# by _wms_link_reception, the server path that links pallets to their reception.
_RECEPTION_LINK_GUARD = object()
RECEPTION_LINK_GUARD_KEY = "_wms_reception_valuation_link_guard"


class WmsPallet(models.Model):
    _inherit = "wms.pallet"

    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Réception",
        index=True,
        help="Réception d'origine de la palette. Sert de base à l'agrégat "
        "stock.picking.wms_valeur_declaree / wms_montant_assurance.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        """Créer une palette sur une réception, c'est poser le lien.

        La garde de ``write`` vaut donc ici aussi, que la réception vienne des
        valeurs ou d'une valeur par défaut (``default_picking_id`` du
        contexte) : elle se lit sur les palettes créées, après les défauts.
        """
        pallets = super().create(vals_list)
        if pallets.filtered("picking_id") and not self._wms_may_change_reception_link():
            raise self._wms_reception_link_error()
        return pallets

    def write(self, vals):
        """La réception d'une palette ne change que par le serveur.

        Elle dit ce qu'une réception attend : la fiche de contrôle d'un
        reliquat liste ses palettes, le contrôle des manques s'y fie et la
        facturation en tire la valeur déclarée. Un magasinier qui la viderait
        par RPC retirerait une palette annoncée de tout cela. Réécrire la même
        réception reste permis ; la changer demande le code serveur
        (``_wms_link_reception``), le superutilisateur ou un responsable du
        stock.
        """
        if "picking_id" in vals:
            self._wms_check_reception_link_write(vals["picking_id"])
        return super().write(vals)

    def _wms_may_change_reception_link(self):
        return (
            self.env.su
            or self.env.context.get(RECEPTION_LINK_GUARD_KEY) is _RECEPTION_LINK_GUARD
            or self.env.user.has_group("stock.group_stock_manager")
        )

    def _wms_reception_link_error(self):
        return AccessError(
            self.env._("Only a stock manager can change the reception of a pallet.")
        )

    def _wms_check_reception_link_write(self, picking_id):
        if self._wms_may_change_reception_link():
            return
        if any(pallet.picking_id.id != (picking_id or False) for pallet in self):
            raise self._wms_reception_link_error()

    def _wms_link_reception(self, picking):
        """Rattacher ces palettes à ``picking``, au nom de l'utilisateur.

        Le chemin serveur des modules qui posent le lien sans dépendre de
        celui-ci (``wms_reception_listing``, ``wms_reception_control``) : ils
        l'appellent quand ``picking_id`` existe. Les droits de l'utilisateur et
        les autres gardes de la palette (gel de la réception validée) restent
        appliqués ; seule la garde du lien s'ouvre, pour cette écriture.
        """
        return self.with_context(
            **{RECEPTION_LINK_GUARD_KEY: _RECEPTION_LINK_GUARD}
        ).write({"picking_id": picking.id})

    def action_view_reception(self):
        """Bouton intelligent « Réception » : la réception d'origine."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Reception"),
            "res_model": "stock.picking",
            "view_mode": "form",
            "res_id": self.picking_id.id,
        }
