# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .wms_service_catalog import WMS_REPALLETISATION_MOTIFS

# Seul cet état rend un événement facturable. Nommé une fois, lu partout, pour
# qu'aucun appelant n'invente sa propre définition de « facturable ».
WMS_BILLABLE_SERVICE_STATE = "confirmed"


class WmsServiceEvent(models.Model):
    """Une prestation accessoire effectivement rendue (INV-112).

    « Un service est un événement saisi, jamais un calcul » : aucun mouvement
    de stock ne peut attester qu'un filmage a eu lieu, et l'inférer produirait
    de la facturation fantôme. L'événement porte donc les trois attributs
    qu'INV-112 exige d'une ligne de service facturée — une date, un client, un
    auteur — et rien ne peut le créer sans eux.

    Le rattachement à une palette ou à un picking est possible mais jamais
    obligatoire : « Travail week-end » et « Accès au portail client » n'ont
    aucun objet de stock.
    """

    _name = "wms.service.event"
    _description = "Accessory Service Event"
    _order = "date desc, id desc"

    catalog_id = fields.Many2one(
        comodel_name="wms.service.catalog",
        string="Service",
        required=True,
        ondelete="restrict",
        index=True,
    )
    contract_id = fields.Many2one(
        comodel_name="contract.contract",
        string="Contract",
        required=True,
        ondelete="restrict",
        index=True,
        help="Contrat au titre duquel la prestation a été rendue. Requis : "
        "une prestation facturée doit se rattacher au contrat qui la tarife, "
        "et deviner le contrat d'un client qui en a plusieurs reviendrait à "
        "facturer au hasard.",
    )
    partner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client",
        related="contract_id.partner_id",
        store=True,
        index=True,
        readonly=True,
        help="Client de la prestation. Dérivé du contrat et non saisi : deux "
        "sources pour un même fait finiraient par diverger.",
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        related="contract_id.company_id",
        store=True,
        index=True,
        readonly=True,
    )
    date = fields.Date(
        string="Service Date",
        required=True,
        index=True,
        default=fields.Date.context_today,
        help="Date de la prestation. C'est elle, et non la date de saisie, qui "
        "range la prestation dans une période de facturation.",
    )
    quantity = fields.Float(
        string="Quantity",
        required=True,
        default=1.0,
        digits=(12, 2),
        help="Quantité dans l'unité portée par le catalogue (palettes, heures, "
        "étiquettes, interventions).",
    )
    user_id = fields.Many2one(
        comodel_name="res.users",
        string="Author",
        required=True,
        index=True,
        default=lambda self: self.env.user,
        help="Auteur de la prestation. Les prestations accessoires sont le seul poste "
        "entièrement déclaratif : sans auteur, ni l'oubli ni l'abus ne sont "
        "imputables.",
    )
    pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        string="Pallet",
        ondelete="set null",
        index=True,
    )
    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Picking",
        ondelete="set null",
        index=True,
    )
    motif = fields.Selection(
        selection=WMS_REPALLETISATION_MOTIFS,
        string="Re-palletisation motive",
        help="Motif de la reconstitution quand la prestation en découle. "
        "Renseigné automatiquement par la proposition, saisissable à la "
        "main sinon.",
    )
    note = fields.Text(string="Note")
    state = fields.Selection(
        selection=[
            ("proposed", "Proposed"),
            ("confirmed", "Confirmed"),
            ("discarded", "Discarded"),
        ],
        default=WMS_BILLABLE_SERVICE_STATE,
        required=True,
        index=True,
        copy=False,
        help="Seul l'état « Confirmé » est facturable. Une saisie manuelle "
        "naît confirmée — la saisie EST la déclaration de l'opérateur, et "
        "exiger un second geste ferait perdre des prestations rendues, ce "
        "qu'il faut précisément éviter. Une proposition automatique naît "
        "« Proposed » : elle n'engage que la machine, et l'opérateur "
        "confirme ou écarte.",
    )

    _quantity_not_negative = models.Constraint(
        "CHECK(quantity >= 0)",
        "La quantité d'une prestation accessoire ne peut pas être négative : "
        "un avoir se passe par une note de crédit, pas par un service à "
        "quantité négative.",
    )

    @api.depends("catalog_id", "date", "partner_id")
    def _compute_display_name(self):
        for event in self:
            parts = [event.catalog_id.name or _("Service")]
            if event.date:
                parts.append(fields.Date.to_string(event.date))
            if event.partner_id:
                parts.append(event.partner_id.display_name)
            event.display_name = " — ".join(parts)

    def action_confirm(self):
        """Confirmer une proposition : elle devient facturable (FLOW-077)."""
        invalid = self.filtered(lambda event: event.state == "discarded")
        if invalid:
            raise UserError(
                _(
                    "Une prestation écartée ne peut pas être confirmée ; "
                    "saisissez-en une nouvelle si elle a bien été rendue."
                )
            )
        self.write({"state": WMS_BILLABLE_SERVICE_STATE})

    def action_discard(self):
        """Écarter une prestation : elle ne sera jamais facturée (FLOW-077)."""
        self.write({"state": "discarded"})
