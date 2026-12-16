# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Garantie comptable : owner obligatoire en réception client (INV-073).

Odoo 19 CE exclut déjà nativement de la valorisation tout mouvement, ligne et
quant dont l'``owner_id`` diffère du partenaire de la société — voir
``stock_account.stock.quant._should_exclude_for_valuation()`` et
``stock_account.stock.move.line._should_exclude_for_valuation()``. Ce module
ne touche à aucun de ces mécanismes (## Scope › Exclus). Son seul travail
est de rendre leur condition d'entrée obligatoire : rien, dans le cœur
d'Odoo, ne force un réceptionniste à renseigner ``owner_id`` sur une ligne de
réception — ``stock.move._prepare_move_line_vals()`` ne le déduit de
``picking.owner_id`` que lorsqu'un ``reserved_quant`` existe déjà (un
transfert interne ou un retour), jamais pour une entrée neuve en provenance
d'un fournisseur. Un ``owner`` oublié suffit donc à faire entrer la
marchandise d'un client au bilan de l'entrepôt, silencieusement.

Discriminant structurel de « réception de type client » : ce module n'a
droit à aucun nouveau champ ni aucune nouvelle dépendance (Simplicity
Budget). Le seul signal disponible sans l'un ou l'autre est
``stock.picking.type.owner_restriction`` (fourni par la dépendance déjà
déclarée ``stock_owner_restriction``), qui porte quatre valeurs :
``standard_behavior``, ``unassigned_owner``, ``picking_partner``,
``partner_or_unassigned``. Seules les deux dernières signifient « un
partenaire précis peut posséder cette marchandise » — un type "réception
client" au sens de la garantie comptable. ``unassigned_owner`` signifie sémantiquement
l'inverse : stock **sans** owner par conception (voir
``stock_owner_restriction.models.stock_move._action_assign`` : ce type force
``owner_id = False`` à la réservation), donc du stock propre, pas de la
marchandise client — l'inclure dans le discriminant classerait à tort une
réception de stock propre comme "réception client" et lui imposerait un
owner que ce type n'est pas censé porter (**F2, TASK-063 cycle 1** : le
discriminant est restreint aux deux valeurs qui signifient réellement
"un partenaire précis").
"""
from odoo import _, models
from odoo.exceptions import UserError


class StockPicking(models.Model):
    _inherit = "stock.picking"

    def button_validate(self):
        self._check_owner_required_for_client_receipt()
        return super().button_validate()

    def _action_done(self):
        # A receipt validated from draft gets its lines inside the
        # validation, after the check above: check them once they exist.
        self._check_owner_required_for_client_receipt()
        return super()._action_done()

    def _is_client_owned_receipt_type(self):
        self.ensure_one()
        picking_type = self.picking_type_id
        return bool(
            picking_type
            and picking_type.code == "incoming"
            and picking_type.owner_restriction
            in ("picking_partner", "partner_or_unassigned")
        )

    def _check_owner_required_for_client_receipt(self):
        """INV-073 : refuse la validation si une ligne de réception client
        n'a pas d'owner, ou porte le partenaire de la société (équivalent à
        une absence d'owner — hypothèse de la tâche, cohérente avec le code
        natif). Le contrôle porte sur les lignes, pas sur l'en-tête (Resolved
        Decisions de TASK-063) : un picking peut être partiellement
        renseigné.
        """
        for picking in self:
            # Hors société logistique 3PL, la réception n'appartient à aucun
            # client : Odoo seul.
            if (
                not picking.company_id.wms_3pl
                or not picking._is_client_owned_receipt_type()
            ):
                continue
            company_partner = picking.company_id.partner_id
            # Odoo writes the header owner onto every line when it validates:
            # a header owned by the company would make the client's goods its own.
            if picking.owner_id == company_partner:
                raise UserError(
                    _(
                        "Réception client refusée : %(picking)s a pour "
                        "propriétaire %(company)s. Une marchandise client "
                        "ne peut pas entrer en stock au nom de l'entrepôt.",
                        picking=picking.display_name,
                        company=company_partner.display_name,
                    )
                )
            for line in picking.move_line_ids:
                owner = line.owner_id
                if owner and owner != company_partner:
                    continue
                raise UserError(
                    _(
                        "Réception client refusée : la ligne "
                        "%(product)s du mouvement %(move)s ne porte aucun "
                        "owner distinct de %(company)s. Une marchandise "
                        "client ne peut pas entrer en stock sans "
                        "propriétaire déclaré — cette condition conditionne "
                        "toute l'exclusion comptable native d'Odoo.",
                        product=line.product_id.display_name,
                        move=line.move_id.display_name or line.move_id.id,
                        company=company_partner.display_name,
                    )
                )
