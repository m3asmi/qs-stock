# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import logging

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare

from ._evidence_capability import (
    has_evidence_write_capability,
    with_evidence_write_capability,
)
from .wms_service_catalog import WMS_REPALLETISATION_MOTIFS

_logger = logging.getLogger(__name__)

# Seul cet état rend un événement facturable. Nommé une fois, lu partout, pour
# qu'aucun appelant n'invente sa propre définition de « facturable ».
WMS_BILLABLE_SERVICE_STATE = "confirmed"

# Une prestation reste à facturer tant qu'aucune ligne d'une facture non
# annulée ne la porte : annuler la facture la rend à la facturation suivante.
WMS_UNBILLED_SERVICE_DOMAIN = [
    "|",
    ("invoice_line_id", "=", False),
    ("invoice_line_id.parent_state", "=", "cancel"),
]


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
    _inherit = ["mail.thread"]
    _description = "Accessory Service Event"
    _order = "date desc, id desc"
    _check_company_auto = True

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
        readonly=True,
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
        check_company=True,
    )
    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Picking",
        ondelete="set null",
        index=True,
        check_company=True,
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
        tracking=True,
        help="Seul l'état « Confirmé » est facturable. Une saisie manuelle "
        "naît confirmée — la saisie EST la déclaration de l'opérateur, et "
        "exiger un second geste ferait perdre des prestations rendues, ce "
        "qu'il faut précisément éviter. Une proposition automatique naît "
        "« Proposed » : elle n'engage que la machine, et l'opérateur "
        "confirme ou écarte.",
    )
    invoice_line_id = fields.Many2one(
        comodel_name="account.move.line",
        string="Invoice Line",
        readonly=True,
        copy=False,
        index=True,
        ondelete="set null",
        check_company=True,
        help="Invoice line that billed this service, set by billing only. "
        "While its invoice is not cancelled, the service is billed and can "
        "no longer be changed.",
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

    @api.model_create_multi
    def create(self, vals_list):
        # L'auteur est celui qui déclare, jamais repris du payload appelant
        # (INV-112) ; le serveur (sudo : reprise, traitement) garde la main.
        if not self.env.su:
            for vals in vals_list:
                if vals.get("user_id", self.env.uid) != self.env.uid:
                    raise AccessError(
                        _("A service is declared in its author's own name only.")
                    )
                vals["user_id"] = self.env.uid
        events = super().create(vals_list)
        # Vérifié après coup : un défaut de contexte (default_invoice_line_id)
        # remplit le champ sans passer par vals_list.
        if not has_evidence_write_capability(self) and events.filtered("invoice_line_id"):
            raise UserError(_("Only billing links a service to an invoice line."))
        for contract in events.contract_id:
            events._wms_check_contract_company(contract.id)
        events._wms_check_company_follows_contract()
        return events

    def write(self, vals):
        if "contract_id" in vals:
            self._wms_check_contract_company(vals["contract_id"])
        if (
            "user_id" in vals
            and not self.env.su
            and self.filtered(lambda event: event.user_id.id != vals["user_id"])
        ):
            raise AccessError(_("The author of a service never changes."))
        if not has_evidence_write_capability(self):
            if "invoice_line_id" in vals:
                raise UserError(_("Only billing links a service to an invoice line."))
            self._wms_check_not_billed()
        res = super().write(vals)
        if "company_id" in vals:
            self._wms_check_company_follows_contract()
        if "contract_id" in vals:
            # La société suit le contrat sans figurer dans ``vals`` : le contrôle
            # d'Odoo ne relirait pas la palette ni le bon déjà cités.
            self._check_company(["pallet_id", "picking_id", "invoice_line_id"])
        return res

    def unlink(self):
        self._wms_check_not_billed()
        return super().unlink()

    def _wms_check_contract_company(self, contract_id):
        """Une prestation suit la société de son contrat, qui la facture : la
        règle des sociétés ne filtre qu'avant l'écriture, la société du contrat
        visé se contrôle donc ici, comme pour un tarif."""
        if not self.env.su:
            self.env["wms.tariff.config"]._wms_check_contract_access(contract_id)

    def _wms_check_company_follows_contract(self):
        """La société d'une prestation est celle de son contrat. Le champ lié, en
        lecture seule, n'a pas d'inverse : une valeur écrite directement serait
        gardée telle quelle, d'où ce contrôle sur les prestations écrites."""
        if not self.env.su and self.sudo().filtered(
            lambda event: event.company_id != event.contract_id.company_id
        ):
            raise AccessError(_("The company of a service always follows its contract."))

    def _wms_billed(self):
        """Les prestations portées par une facture non annulée."""
        # sudo : l'opérateur qui saisit les prestations ne lit pas forcément
        # les factures ; seul l'état de la facture liée est lu.
        return self.filtered(
            lambda event: event.sudo().invoice_line_id.parent_state
            not in (False, "cancel")
        )

    def _wms_check_not_billed(self):
        billed = self._wms_billed()
        if billed:
            raise UserError(
                _(
                    "The service %(service)s is already invoiced and can no "
                    "longer be changed, discarded or deleted.",
                    service=billed[0].display_name,
                )
            )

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

    @api.model
    def _wms_link_invoiced_history(self):
        """Rattacher les prestations des périodes déjà facturées (mise à jour).

        Avant le lien, une facture couvrait les prestations confirmées de sa
        période sans les nommer. Chaque prestation confirmée non rattachée,
        datée dans la période d'une facture non annulée de son contrat, est
        réputée facturée par la ligne de cette facture qui tarife sa
        prestation : la première facturation après la mise à jour ne
        refacture pas l'historique. Une prestation sans ligne qui la tarife
        reste à facturer. Rejouable : seules les non rattachées sont lues.

        Une facture du bouton « Créer les factures » d'OCA n'a pas d'identité
        de période 3PL et OCA ne stocke pas la période sur la ligne : elle se
        retrouve par le calcul d'OCA lui-même, à rebours de la date de la
        facture, qui est la date de facturation de la ligne de contrat.
        """
        inv_lines = self.env["account.move.line"].search(
            [
                ("move_id.move_type", "=", "out_invoice"),
                ("parent_state", "!=", "cancel"),
                ("contract_line_id.qty_type", "=", "wms_service"),
                ("wms_origin_month", "=", False),
            ]
        )
        linked = self.browse()
        for inv_line in inv_lines:
            move = inv_line.move_id
            if move.x_wms_contract_id:
                period = (move.x_wms_period_start, move.x_wms_period_end)
            else:
                period = self._wms_oca_billed_period(
                    inv_line.contract_line_id, move.invoice_date
                )
            if period and all(period):
                linked |= self._wms_link_history_line(inv_line, *period)
        return linked

    @api.model
    def _wms_oca_billed_period(self, contract_line, invoice_date):
        """La période qu'OCA a facturée à ``invoice_date`` pour cette ligne
        (``contract.recurring.mixin.get_next_period_date_end``), ou ``None``."""
        if not invoice_date:
            return None
        rule, interval = contract_line.recurring_rule_type, contract_line.recurring_interval
        end = contract_line.get_next_period_date_end(
            contract_line.date_start,
            rule,
            interval,
            max_date_end=contract_line.date_end,
            next_invoice_date=invoice_date,
            recurring_invoicing_type=contract_line.recurring_invoicing_type,
            recurring_invoicing_offset=contract_line.recurring_invoicing_offset,
        )
        if not end:
            return None
        start = end + relativedelta(days=1) - contract_line.get_relative_delta(
            rule, interval
        )
        if contract_line.date_start:
            start = max(start, contract_line.date_start)
        return start, end

    @api.model
    def _wms_link_history_line(self, inv_line, period_start, period_end):
        events = self.search(
            [
                ("contract_id", "=", inv_line.contract_line_id.contract_id.id),
                ("catalog_id", "=", inv_line.contract_line_id.wms_service_catalog_id.id),
                ("state", "=", WMS_BILLABLE_SERVICE_STATE),
                ("date", ">=", period_start),
                ("date", "<=", period_end),
                ("invoice_line_id", "=", False),
            ]
        )
        if not events:
            return events
        if float_compare(
            sum(events.mapped("quantity")), inv_line.quantity, precision_digits=2
        ):
            # Confirmées après la facture : elle ne les comptait pas.
            _logger.warning(
                "wms_3pl_billing: invoice %s line %s billed %s, its period "
                "holds %s; services %s linked to it as billed",
                inv_line.move_id.display_name,
                inv_line.id,
                inv_line.quantity,
                sum(events.mapped("quantity")),
                events.ids,
            )
        with_evidence_write_capability(events).write({"invoice_line_id": inv_line.id})
        return events
