# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Dépassement reporté pour un trou dans la série d'Occupation.

Décision du 11 octobre 2026 : une heure manquante ne bloque plus la facture.
Elle part avec le forfait et sans le dépassement du mois ; ce report en garde
la trace, par contrat et par période, jusqu'à ce que la série soit complétée
(``wms.occupancy.record.action_backfill_occupancy``). Le dépassement du mois
se facture alors sur la facture suivante, sur sa propre ligne au nom du mois.

Écrit seulement par la facturation, en superutilisateur : le responsable
administratif le lit, personne ne le modifie.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_date, format_datetime

# Passage d'état accordé à une seule écriture, posé par ``_wms_write_state``.
# Il vit dans le cache du curseur, sous un objet qu'aucun appel RPC ne peut
# nommer, et non dans le contexte : base_automation lance ses actions après
# l'écriture, avec le contexte de l'appelant, qui le leur transmettrait.
_STATE_GRANT = object()


class WmsOverrunDeferral(models.Model):
    _name = "wms.overrun.deferral"
    _description = "Dépassement reporté (trou dans la série d'Occupation)"
    _order = "date_start desc, id desc"
    _rec_name = "contract_id"
    _check_company_auto = True

    contract_id = fields.Many2one(
        comodel_name="contract.contract",
        check_company=True,
        string="Contrat",
        required=True,
        index=True,
        readonly=True,
        ondelete="cascade",
    )
    owner_id = fields.Many2one(
        comodel_name="res.partner", string="Client", required=True, readonly=True
    )
    company_id = fields.Many2one(
        comodel_name="res.company", required=True, index=True, readonly=True
    )
    date_start = fields.Date(string="Début de la période", required=True, readonly=True)
    date_end = fields.Date(string="Fin de la période", required=True, readonly=True)
    first_missing = fields.Datetime(string="Première heure manquante", readonly=True)
    missing_count = fields.Integer(string="Heures manquantes", readonly=True)
    state = fields.Selection(
        selection=[("open", "Ouvert"), ("regularised", "Régularisé")],
        string="Statut",
        default="open",
        required=True,
        readonly=True,
        index=True,
    )
    regularised_on = fields.Date(
        string="Facturé avec le mois du",
        readonly=True,
        help="Premier jour du mois dont la facture porte ce dépassement.",
    )
    risk_coverage_rate = fields.Float(
        string="Taux de couverture du risque (%)",
        digits=(10, 4),
        readonly=True,
        help="Taux du contrat au mois reporté : la couverture du risque sur "
        "dépassement de ce mois se facture à ce taux, même s'il a changé depuis.",
    )
    risk_billable = fields.Boolean(
        string="RISK-OVR due",
        readonly=True,
        help="Le contrat facturait la couverture du risque sur dépassement le "
        "mois reporté : le mois ne se clôt qu'une fois elle aussi facturée.",
    )
    invoice_line_ids = fields.Many2many(
        comodel_name="account.move.line",
        check_company=True,
        relation="wms_overrun_deferral_invoice_line_rel",
        column1="deferral_id",
        column2="invoice_line_id",
        string="Lignes de facture",
        readonly=True,
        copy=False,
        help="Lignes de dépassement et de RISK-OVR qui ont facturé ce mois : "
        "sa propre facture refaite, ou la régularisation. Preuves financières.",
    )
    billed_overrun = fields.Float(
        string="Dépassement facturé",
        digits=(16, 2),
        compute="_compute_billed",
        help="Quantité des lignes de dépassement reliées (dirhams avant prix "
        "unitaire et taxes), factures annulées exclues. La régularisation "
        "facture la différence avec le dû.",
    )
    billed_insurance = fields.Float(
        string="RISK-OVR facturée",
        digits=(16, 2),
        compute="_compute_billed",
        help="Quantité des lignes RISK-OVR reliées, factures annulées exclues.",
    )
    volume = fields.Integer(
        string="Dépassement dû",
        readonly=True,
        help="Volume recalculé sur la série complète, à la régularisation.",
    )

    _contract_period_uniq = models.Constraint(
        "UNIQUE(contract_id, date_start)",
        "Un contrat n'a qu'un report par période.",
    )

    @api.depends(
        "invoice_line_ids.move_id.state",
        "invoice_line_ids.quantity",
        "invoice_line_ids.wms_forfait_portion",
    )
    def _compute_billed(self):
        # En quantités de ligne : l'unité même où le dû est calculé et où la
        # ligne de régularisation le porte. Prix unitaire et taxes s'y
        # appliquent ensuite ; les comparer en montants ne clôturerait jamais
        # un mois au prix non unitaire ou à la taxe incluse.
        for deferral in self:
            live = deferral.invoice_line_ids.filtered(
                lambda line: line.move_id.state != "cancel"
            )
            deferral.billed_overrun = sum(
                live.filtered(
                    lambda line: line.wms_forfait_portion == "overrun"
                ).mapped("quantity")
            )
            deferral.billed_insurance = sum(
                live.filtered(
                    lambda line: line.wms_billing_code == "RISK-OVR"
                ).mapped("quantity")
            )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("state", "open") != "open":
                raise self._wms_state_error()
            # Set explicitly, so no default applies: neither a context
            # default_state key, which the caller of the month-end billing
            # may carry, nor a personal ir.default.
            vals["state"] = "open"
        return super().create(vals_list)

    def write(self, vals):
        if "state" in vals:
            # Who may not write at all is refused as such, first.
            self.check_access("write")
            # Consumed here, before super(): an automated action run after
            # this write finds no grant left.
            grant = self.env.cr.cache.pop(_STATE_GRANT, None)
            if grant != (frozenset(self.ids), vals["state"]):
                raise self._wms_state_error()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_regularised(self):
        if self.filtered(lambda deferral: deferral.state != "open"):
            raise UserError(
                _(
                    "Un dépassement reporté régularisé est une preuve de "
                    "facturation : il ne se supprime pas."
                )
            )

    def _wms_state_error(self):
        return UserError(
            _(
                "L'état d'un dépassement reporté ne change que par la "
                "facturation : régularisé à la facture qui le règle, rouvert "
                "à l'annulation de celle-ci."
            )
        )

    def _wms_write_state(self, vals):
        """Seule voie d'un changement d'état : la facturation."""
        self.env.cr.cache[_STATE_GRANT] = (frozenset(self.ids), vals["state"])
        try:
            return self.write(vals)
        finally:
            self.env.cr.cache.pop(_STATE_GRANT, None)

    def _wms_settle(self, volume, month):
        """Clore le mois : dépassement et couverture dus sont facturés."""
        self._wms_write_state(
            {"state": "regularised", "regularised_on": month, "volume": volume}
        )

    def _wms_reopen(self):
        """Une facture qui le réglait est annulée ou supprimée : le mois se
        recalcule et se refacture, moins ce que les factures restantes
        portent."""
        self.filtered(
            lambda deferral: deferral.state == "regularised"
        )._wms_write_state({"state": "open", "regularised_on": False})

    def _wms_defer(self, owner_id, contract_id, date_start, date_end, missing):
        """Noter le mois ouvert, facturé sans dépassement ni RISK-OVR (aucune
        ligne reliée), ou le signaler à nouveau."""
        deferral = self.search(
            [("contract_id", "=", contract_id), ("date_start", "=", date_start)],
            limit=1,
        )
        if deferral:
            deferral._wms_flag(missing)
            return deferral
        contract = self.env["contract.contract"].browse(contract_id)
        return self.create(
            {
                "contract_id": contract_id,
                "owner_id": owner_id,
                "company_id": contract.company_id.id or self.env.company.id,
                "date_start": date_start,
                "date_end": date_end,
                "first_missing": missing[0],
                "missing_count": len(missing),
                "risk_coverage_rate": contract.wms_risk_coverage_rate,
                "risk_billable": any(
                    line.qty_type == "wms_overrun_insurance" and not line.is_canceled
                    for line in contract.contract_line_ids
                ),
            }
        )

    def _wms_flag(self, missing):
        self.write({"first_missing": missing[0], "missing_count": len(missing)})

    def _wms_series_complete(self):
        """La série de la période reportée est-elle désormais complète ?"""
        self.ensure_one()
        # Les jours métier de la société, ceux de la facture du mois.
        start, end = self.env["wms.billing.stock.basis"]._wms_period_bounds(
            self.date_start, self.date_end, self.company_id
        )
        return not self.env["wms.occupancy.record"]._check_series_continuity(
            self.owner_id.id, start, end, contract_id=self.contract_id.id
        )

    def _wms_notification_rows(self, lang):
        # L'heure manquante se lit à l'heure de la société qui reçoit l'avis,
        # dans sa langue ; UTC seulement si aucun fuseau n'est renseigné.
        return [
            {
                "contract": deferral.contract_id.display_name,
                "client": deferral.owner_id.display_name,
                "month": format_date(
                    self.env, deferral.date_start, lang_code=lang, date_format="MMMM y"
                ),
                "first_missing": format_datetime(
                    self.env,
                    deferral.first_missing,
                    tz=deferral.company_id.partner_id.tz or "UTC",
                    dt_format="short",
                    lang_code=lang,
                ),
                "missing_count": deferral.missing_count,
            }
            for deferral in self
        ]
