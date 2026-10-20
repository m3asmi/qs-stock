# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

# Capacité serveur d'écrire l'état de l'alerte DLC : un objet, qu'un contexte
# venu du RPC (JSON) ne peut pas forger. Seul ``_wms_dlc_write_alerts`` la
# donne ; un utilisateur de stock, qui a le droit d'écrire un lot, ne peut donc
# pas noter « déjà alertée » la DLC d'une autre société pour la faire taire.
_DLC_ALERTS_CAPABILITY = object()
_DLC_ALERTS_CONTEXT_KEY = "_wms_dlc_alerts_capability"
_DLC_ALERTS_FIELD = "wms_dlc_alerts"


class StockLot(models.Model):
    _inherit = "stock.lot"

    # Posée par l'alerte DLC quand elle crée l'activité, par société : un lot
    # sans société (article partagé) est en stock chez plusieurs, et chacune
    # alerte le sien. L'échéance de l'activité se reporte, la DLC notée non :
    # une activité traitée n'est pas recréée tant que la DLC reste celle-ci.
    # ``{"<id société>": {"expiry": "AAAA-MM-JJ", "activity": <id ou false>}}``
    wms_dlc_alerts = fields.Json(
        string="Expiry Alerts",
        readonly=True,
        copy=False,
        help="Per company, the expiry date for which the expiry alert last "
        "scheduled an activity, and that activity.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        lots = super().create(vals_list)
        # Vérifié sur le lot créé, pas sur ``vals_list`` : une valeur par défaut
        # (contexte ``default_wms_dlc_alerts``, ou ``ir.default`` personnel
        # qu'un utilisateur interne peut poser) est ajoutée après cet appel.
        if any(lot.wms_dlc_alerts for lot in lots):
            self._wms_check_dlc_alerts_capability()
        return lots

    def write(self, vals):
        if _DLC_ALERTS_FIELD in vals:
            self._wms_check_dlc_alerts_capability()
        return super().write(vals)

    def _wms_check_dlc_alerts_capability(self):
        if self.env.context.get(_DLC_ALERTS_CONTEXT_KEY) is not _DLC_ALERTS_CAPABILITY:
            raise AccessError(
                _(
                    "L'état de l'alerte DLC d'un lot est écrit par l'alerte DLC "
                    "seule."
                )
            )

    def _wms_dlc_write_alerts(self, alerts):
        """Écrit l'état de l'alerte DLC : le seul chemin permis."""
        return self.with_context(
            **{_DLC_ALERTS_CONTEXT_KEY: _DLC_ALERTS_CAPABILITY}
        ).write({_DLC_ALERTS_FIELD: alerts})

    def _wms_dlc_alert_of(self, company):
        """L'alerte DLC notée pour ``company`` : ``expiry`` et ``activity``."""
        self.ensure_one()
        return dict((self.wms_dlc_alerts or {}).get(str(company.id)) or {})

    def _wms_dlc_note_alert(self, company, expiry, activity):
        """Note pour ``company`` la DLC alertée (date, ou chaîne déjà notée)
        et son activité."""
        self.ensure_one()
        alerts = dict(self.wms_dlc_alerts or {})
        alerts[str(company.id)] = {
            "expiry": fields.Date.to_string(fields.Date.to_date(expiry)),
            "activity": activity.id if activity else False,
        }
        self._wms_dlc_write_alerts(alerts)

    def _wms_dlc_open_activity(self, company, open_activities):
        """L'activité d'alerte ouverte de ``company`` sur ce lot, parmi
        ``open_activities``.

        ``mail.activity`` n'a pas de société : celle d'une activité est la
        société qui l'a notée. Une activité qu'aucune société n'a notée (posée
        avant la version 20.0.2.3.0) revient à la première société lue dont
        l'utilisateur assigné, s'il y en a un, est autorisé sur elle.
        """
        self.ensure_one()
        on_lot = open_activities.filtered(lambda activity: activity.res_id == self.id)
        recorded = self._wms_dlc_alert_of(company).get("activity")
        if recorded:
            return on_lot.filtered(lambda activity: activity.id == recorded)
        claimed = {
            alert.get("activity") for alert in (self.wms_dlc_alerts or {}).values()
        }
        return on_lot.filtered(
            lambda activity: activity.id not in claimed
            and (
                not activity.user_id
                or company in activity.user_id.sudo().company_ids
            )
        )[:1]
