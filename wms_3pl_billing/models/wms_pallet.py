# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Accrochage facturable de la re-palettisation (FLOW-077).

La reconstitution de palette appartient à ``wms_pallet`` (TASK-052) : elle
n'est pas modifiée ici, seulement *lue*. Cette couche ne fait qu'y accrocher
une proposition d'événement facturable, et une proposition seulement — la règle
refacture une palette fournie par l'entrepôt « notamment » pour trois motifs, mais
une reconstitution décidée par l'entrepôt pour sa propre commodité ne se facture pas
au client. Seul un humain sait faire la différence.
"""
import logging

from odoo import _, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class WmsPallet(models.Model):
    _inherit = "wms.pallet"

    def _wms_repalletisation_motifs(self):
        """Motifs *détectables* sur cette palette, dans l'ordre de la liste des motifs.

        Deux des trois motifs se lisent sur la palette ; le troisième, non.
        « Plusieurs produits sur la palette » est structurellement impossible
        ici : ``wms.pallet.product_id`` est unique et requis, donc aucune
        palette du modèle ne peut le présenter. Le motif reste sélectionnable à
        la main sur l'événement, pour le cas où la palette physique arrive
        mélangée avant d'être enregistrée — le supprimer du référentiel
        rendrait ce cas inqualifiable sur la facture.
        """
        self.ensure_one()
        motifs = []
        lot_lines = self.lot_line_ids
        expiry_dates = {line.expiry_date for line in lot_lines if line.expiry_date}
        if len(lot_lines) > 1 or len(expiry_dates) > 1:
            motifs.append("multi_lot_dlc")
        contract = self._wms_service_billing_contract(raise_if_missing=False)
        if (
            self.dimension_id
            and contract
            and contract.wms_pallet_dimension_ids
            and self.dimension_id not in contract.wms_pallet_dimension_ids
        ):
            motifs.append("dimension_incompatible")
        return motifs

    def _wms_service_billing_contract(self, raise_if_missing=True):
        """Le contrat au titre duquel facturer une prestation sur cette palette.

        Refuse de deviner : sans contrat, ou avec plusieurs, la proposition
        s'arrête au lieu d'attacher la prestation au premier contrat venu.
        Facturer la bonne prestation au mauvais contrat est un litige, pas une
        approximation.
        """
        self.ensure_one()
        domain = [("partner_id", "=", self.owner_id.id), ("active", "=", True)]
        if self.company_id:
            domain.append(("company_id", "=", self.company_id.id))
        contracts = self.env["contract.contract"].search(domain)
        if len(contracts) == 1:
            return contracts
        if not raise_if_missing:
            return self.env["contract.contract"]
        if not contracts:
            raise UserError(
                _(
                    "Aucun contrat actif pour le client « %(client)s » : la "
                    "prestation ne peut être rattachée à aucun tarif.",
                    client=self.owner_id.display_name,
                )
            )
        raise UserError(
            _(
                "Le client « %(client)s » a %(count)s contrats actifs : "
                "saisissez la prestation depuis le contrat concerné plutôt "
                "que depuis la palette.",
                client=self.owner_id.display_name,
                count=len(contracts),
            )
        )

    def _wms_propose_service_events(self):
        """Proposer les prestations accessoires liées à une reconstitution.

        Idempotente : une palette déjà porteuse d'une proposition (ou d'une
        prestation confirmée) pour un service donné n'en reçoit pas une
        seconde. Sans cela, rouvrir la palette doublerait la facture.
        """
        Event = self.env["wms.service.event"]
        services = self.env["wms.service.catalog"].search(
            [("propose_on_repalletisation", "=", True)]
        )
        if not services:
            return Event
        proposed = Event
        for pallet in self:
            motifs = pallet._wms_repalletisation_motifs()
            if not motifs:
                continue
            contract = pallet._wms_service_billing_contract()
            for service in services:
                if Event.search_count(
                    [
                        ("pallet_id", "=", pallet.id),
                        ("catalog_id", "=", service.id),
                        ("state", "!=", "discarded"),
                    ]
                ):
                    continue
                proposed |= Event.create(
                    {
                        "catalog_id": service.id,
                        "contract_id": contract.id,
                        "pallet_id": pallet.id,
                        # La règle énonce un motif par reconstitution ; quand
                        # plusieurs sont réunis, le premier dans l'ordre de la
                        # liste est retenu et l'opérateur peut le corriger.
                        "motif": motifs[0],
                        "quantity": 1.0,
                        "state": "proposed",
                    }
                )
        _logger.info(
            "wms_3pl_billing: %s prestation(s) proposée(s) à la "
            "re-palettisation pour %s palette(s)",
            len(proposed),
            len(self),
        )
        return proposed

    def action_wms_propose_service_events(self):
        """Bouton : proposer, puis montrer ce qui est proposé."""
        proposed = self._wms_propose_service_events()
        action = self.env["ir.actions.act_window"]._for_xml_id(
            "wms_3pl_billing.action_wms_service_event"
        )
        action["domain"] = [("id", "in", proposed.ids)]
        action["context"] = {}
        return action
