# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Réservation contractuelle d'une zone à un client.

La ségrégation par client compte parmi les règles de
stockage métier : « Zone client A != zone client B (si requis) », à obtenir par
« paramétrage propriétaire + règles putaway ». Le « si requis » compte : la
réservation est une clause de contrat, pas le régime général. Un entrepôt 3PL
mutualise ses emplacements par défaut, et n'en dédie que là où un client l'a
négocié.

Le champ est donc vide à la livraison, et tant qu'il l'est le moteur de
proposition se comporte exactement comme avant. Dès qu'il porte un client, la
zone cesse d'être proposée à quiconque d'autre — un filtre dur, pas une
préférence : la règle veut qu'un emplacement interdit ne remonte jamais, même
mal classé.
"""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class StockLocation(models.Model):
    _inherit = "stock.location"

    wms_reserved_owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Zone réservée au client",
        index=True,
        ondelete="restrict",
        help="Client auquel cette zone — ou cet emplacement — est réservée "
        "par contrat. Vide, l'emplacement reste mutualisé : c'est le cas "
        "général. Renseigné, le moteur ne le proposera plus qu'à ce client.",
    )

    @api.constrains("wms_reserved_owner_id", "location_id")
    def _check_wms_reservation_not_contradicted(self):
        """Deux réservations différentes ne peuvent pas se superposer.

        Sans cette garde, un emplacement pourrait annoncer un client pendant
        qu'un de ses ancêtres en annonce un second : le filtre dur exigerait
        alors les deux à la fois et ne proposerait plus rien — une zone qui
        disparaît des propositions sans que rien ne le dise.

        Le contrôle regarde dans les deux sens, ancêtres **et** descendants :
        la contradiction se crée aussi bien en réservant une alvéole sous une
        zone déjà prise qu'en réservant une zone dont une alvéole l'est déjà.
        ``parent_path`` porte la branche entière, ce qui évite de remonter la
        hiérarchie enregistrement par enregistrement.
        """
        for location in self:
            branch = location.parent_path or ""
            if not branch:
                # Un emplacement dont l'arbre n'est pas encore calculé n'a pas
                # de branche à comparer ; sans cette garde, « =like "%" »
                # comparerait l'entrepôt entier.
                continue
            ancestor_ids = [
                int(token)
                for token in branch.strip("/").split("/")
                if token.isdigit() and int(token) != location.id
            ]
            # Toute la branche : les ancêtres, l'emplacement lui-même et sa
            # descendance. Ne partir que de l'emplacement écrit laisserait
            # passer le rattachement d'une sous-arborescence déjà réservée sous
            # une zone réservée à un autre client — l'emplacement déplacé ne
            # porte alors lui-même aucune réservation.
            reserved_in_branch = self.with_context(active_test=False).search(
                [
                    "|",
                    ("id", "in", ancestor_ids),
                    ("parent_path", "=like", branch + "%"),
                    ("wms_reserved_owner_id", "!=", False),
                ]
            )
            owners = reserved_in_branch.wms_reserved_owner_id.commercial_partner_id
            if len(owners) > 1:
                first, second = reserved_in_branch[0], next(
                    other
                    for other in reserved_in_branch
                    if other.wms_reserved_owner_id.commercial_partner_id
                    != reserved_in_branch[0].wms_reserved_owner_id.commercial_partner_id
                )
                raise ValidationError(
                    _(
                        "Dans la branche de %(location)s, %(first_location)s "
                        "est réservé à %(first_owner)s et %(second_location)s "
                        "à %(second_owner)s. Une marchandise ne peut pas "
                        "appartenir aux deux : corrigez l'un des deux niveaux "
                        "avant de rattacher l'emplacement.",
                        location=location.display_name,
                        first_location=first.display_name,
                        first_owner=first.wms_reserved_owner_id.display_name,
                        second_location=second.display_name,
                        second_owner=second.wms_reserved_owner_id.display_name,
                    )
                )
