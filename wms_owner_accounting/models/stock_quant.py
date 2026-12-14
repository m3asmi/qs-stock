# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Rapport de contrôle (INV-077) : quants sans owner en chambre client.

Aucun champ nouveau (Simplicity Budget) : une « chambre client » est définie
de façon purement opérationnelle, sans configuration ni convention de
nommage — c'est tout emplacement interne qui héberge (ou a hébergé) au moins
un quant possédé par un tiers (``owner_id`` renseigné et différent du
partenaire de la société). Un quant sans owner qui apparaît dans un tel
emplacement est l'anomalie comptable que le rapport remonte ; en régime
normal (INV-073 respecté à la réception), ce rapport est vide.

**Correctif F1 (TASK-063, retry_cycle 1)** : la classification ne peut plus
reposer uniquement sur les quants *actuellement* vivants. `stock.quant`
supprime silencieusement les lignes à quantité nulle
(`_unlink_zero_quants()`, appelée par `_quant_tasks()`, elle-même déclenchée
par une action aussi banale qu'ouvrir la vue Inventaire physique). Une
chambre client entièrement vidée par livraison — un événement normal et
fréquent en 3PL — perdait alors sa classification, rendant invisible tout
quant sans owner apparaissant ensuite au même endroit : exactement le
sinistre comptable que l'INV-073 existe pour empêcher. La
classification est donc désormais l'**union** de deux sources :
(a) les quants actuellement possédés par un tiers (instantané vivant,
inchangé) ; (b) tout emplacement ayant un jour reçu une ligne de mouvement
terminée (`stock.move.line`, `state = 'done'`) portant un `owner_id` non nul
et différent du partenaire de la société — `stock.move.line` n'est jamais
garbage-collecté comme les quants à zéro, ce qui rend cette classification
persistante. Aucun champ nouveau, aucune dépendance nouvelle : les deux
sources s'appuient sur des modèles et champs déjà existants.
"""
from odoo import _, api, models


class StockQuant(models.Model):
    _inherit = "stock.quant"

    @api.model
    def _get_client_zone_location_ids(self):
        """Emplacements considérés comme chambres client : union de (a) tout
        emplacement interne qui héberge *actuellement* au moins un quant dont
        l'owner diffère du partenaire de la société, et (b) tout emplacement
        interne ayant *un jour* reçu une ligne de mouvement terminée portant
        un tel owner (marchandise détenue pour un tiers). La source (b)
        garantit que la classification survit à un dépeuplement complet de la
        chambre suivi du garbage-collection natif des quants à zéro
        (`stock.quant._unlink_zero_quants()`) — voir F1, TASK-063 cycle 1.
        """
        company_partners = self.env["res.company"].sudo().search([]).partner_id

        # (a) Instantané vivant : quants actuellement possédés par un tiers.
        owned_quants = self.search(
            [
                ("owner_id", "!=", False),
                ("location_id.usage", "=", "internal"),
            ]
        )
        owned_quants = owned_quants.filtered(lambda q: q.owner_id not in company_partners)
        location_ids = set(owned_quants.location_id.ids)

        # (b) Historique persistant : stock.move.line n'est jamais purgé
        # comme les quants à zéro, donc une chambre déjà vidée reste classée.
        owned_move_lines = self.env["stock.move.line"].sudo().search(
            [
                ("owner_id", "!=", False),
                ("state", "=", "done"),
            ]
        )
        owned_move_lines = owned_move_lines.filtered(
            lambda ml: ml.owner_id not in company_partners
        )
        history_locations = (
            owned_move_lines.location_id | owned_move_lines.location_dest_id
        ).filtered(lambda loc: loc.usage == "internal")
        location_ids |= set(history_locations.ids)

        return list(location_ids)

    @api.model
    def get_client_zone_owner_gaps(self):
        """INV-077 : quants sans owner situés dans une chambre client.

        Vide en régime normal ; toute ligne renvoyée est une anomalie
        comptable (pas un avertissement cosmétique — cf. TASK-063).
        """
        location_ids = self._get_client_zone_location_ids()
        if not location_ids:
            return self.browse()
        return self.search(
            [
                ("location_id", "in", location_ids),
                ("owner_id", "=", False),
            ]
        )

    def action_open_client_zone_owner_gaps(self):
        """Ouvre le rapport de contrôle (vue liste des quants remontés)."""
        gaps = self.get_client_zone_owner_gaps()
        return {
            "type": "ir.actions.act_window",
            "name": _("Stock client sans propriétaire"),
            "res_model": "stock.quant",
            "view_mode": "list,form",
            # La liste par défaut des quants porte sample="1" : vide, elle
            # montrait des données d'exemple, de fausses anomalies (recette
            # client D.6, 06/11). La liste simple du cœur n'en a pas.
            "views": [
                (self.env.ref("stock.view_stock_quant_tree_simple").id, "list"),
                (False, "form"),
            ],
            "domain": [("id", "in", gaps.ids)],
            "help": _(
                "<p class='o_view_nocontent_smiling_face'>"
                "Aucun stock client sans propriétaire.</p>"
                "<p>Toute ligne affichée ici serait une anomalie comptable "
                "à corriger sans délai.</p>"
            ),
        }
