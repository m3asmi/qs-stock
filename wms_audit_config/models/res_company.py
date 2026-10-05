# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import datetime

import pytz

from odoo import fields, models
from odoo.addons.base.models.res_partner import _tz_get


class ResCompany(models.Model):
    """Frontière du jour métier (INV-135).

    Odoo stocke les horodatages en UTC naïf. Découper les journées sur cette
    valeur brute revient à clôturer à 00:00 UTC, ce qui n'est la minuit de
    personne : une réception à 23 h 50 et une autre à 00 h 10 se retrouveraient
    dans la même journée, et la `Règle fin de mois` décalerait toute la
    facturation d'un jour. La frontière est donc portée par une fonction unique
    et centrale, jamais recalculée localement par un module appelant.
    """

    _inherit = "res.company"

    wms_closing_tz = fields.Selection(
        _tz_get,
        string="Fuseau de clôture",
        help=(
            "Fuseau dans lequel les clôtures quotidiennes sont ramenées à 00:00. "
            "Laissé vide, il retombe sur le fuseau du partenaire de la "
            "société, puis sur celui de l'utilisateur courant."
        ),
    )

    def _wms_resolve_closing_tz(self):
        """Fuseau de clôture effectif.

        Un fuseau absent retombe sur celui de la société puis sur celui de
        l'utilisateur : jamais sur un UTC implicite qui passerait inaperçu.
        `UTC` reste le dernier recours explicite d'une base sans aucun fuseau
        renseigné nulle part.
        """
        self.ensure_one()
        return (
            self.wms_closing_tz
            or self.partner_id.tz
            or self.env.user.tz
            or "UTC"
        )

    def wms_business_day(self, timestamp):
        """Jour métier auquel appartient ``timestamp`` (INV-135).

        ``timestamp`` est un horodatage tel qu'Odoo le stocke (datetime naïf en
        UTC), un datetime porteur de fuseau, ou sa représentation texte. Une
        ``date`` est déjà un jour calendaire et ressort inchangée.
        """
        self.ensure_one()
        if isinstance(timestamp, str):
            timestamp = fields.Datetime.to_datetime(timestamp)
        if isinstance(timestamp, datetime.datetime):
            if timestamp.tzinfo is None:
                timestamp = pytz.utc.localize(timestamp)
            closing_tz = pytz.timezone(self._wms_resolve_closing_tz())
            return timestamp.astimezone(closing_tz).date()
        if isinstance(timestamp, datetime.date):
            return timestamp
        raise TypeError(
            "wms_business_day attend un datetime, une date ou leur "
            "représentation texte, pas %r" % type(timestamp).__name__
        )
