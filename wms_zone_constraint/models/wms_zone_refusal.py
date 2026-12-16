# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Trace des mouvements refusés en zone interdite, et leur relevé quotidien.

Le refus (``stock.move._wms_check_zone_pair``) annule toute la transaction de
l'opérateur : un message, une activité ou un courriel écrits avec elle
disparaissent avec elle. La trace s'écrit donc dans sa propre transaction, par
un nouveau curseur du registre, validée avant que le refus ne remonte.

Elle ne porte que des valeurs simples : des noms, et en entiers sans clé
étrangère les ids d'enregistrements validés avant la tentative (utilisateur,
article, emplacements), comme ``res.device.log.user_id`` dans le cœur. Une clé
vers une ligne que la transaction refusée a créée (un mouvement, une ligne, un
utilisateur créé avec elle) ferait attendre l'écriture séparée sur une ligne
qu'elle ne voit pas, puis viserait une ligne disparue.
"""
import logging

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.fields import Command
from odoo.tools import format_datetime

_logger = logging.getLogger(__name__)

# Les colonnes du relevé, dans l'ordre : quand, qui, quoi, d'où, vers où, pourquoi.
_DIGEST_COLUMNS = (
    "refusal_date",
    "user_name",
    "product_name",
    "lot_name",
    "pallet_name",
    "location_name",
    "location_dest_name",
    "picking_name",
    "reason",
)


class WmsZoneRefusal(models.Model):
    _name = "wms.zone.refusal"
    _description = "Refused Zone Move"
    _order = "refusal_date desc, id desc"
    _rec_name = "product_name"

    RECIPIENTS_PARAM = "wms_zone_constraint.refusal_recipient_ids"

    refusal_date = fields.Datetime(string="Refused On", required=True)
    # Ces entiers sont des identifiants, sans clé étrangère (voir plus haut) :
    # les additionner n'a pas de sens, le pivot ne les offre pas en mesure.
    user_id = fields.Integer(string="User ID", aggregator=None)
    user_name = fields.Char(string="User")
    product_id = fields.Integer(string="Product ID", aggregator=None)
    product_name = fields.Char()
    lot_name = fields.Char(string="Lot")
    pallet_name = fields.Char(
        string="Pallet",
        help="Pallet reference, or the package name when the package is not a pallet.",
    )
    location_id = fields.Integer(string="Source Location ID", aggregator=None)
    location_name = fields.Char(string="Source Location")
    location_dest_id = fields.Integer(
        string="Destination Location ID", aggregator=None
    )
    location_dest_name = fields.Char(string="Destination Location")
    picking_name = fields.Char(string="Transfer")
    company_id = fields.Integer(
        string="Company ID",
        aggregator=None,
        help="Company of the refused move: each company sees only its own refusals.",
    )
    reason = fields.Text(help="The refusal message shown to the user.")
    notified = fields.Boolean(
        help="Set once the attempt has been sent in the daily digest: "
        "each attempt is sent once.",
    )

    @api.model
    def _wms_log_refusal(self, values):
        """Écrit un refus dans sa propre transaction et rend l'id de la trace.

        Le bloc ``with`` valide la transaction séparée en sortant, donc avant que
        l'appelant ne relève le refus. L'écriture se fait en superutilisateur :
        personne n'a le droit de créer une trace, et ``create_uid`` vise ainsi
        une ligne validée de longue date, jamais un utilisateur que la
        transaction refusée viendrait de créer.
        """
        with self.env.registry.cursor() as cr:
            # Une trace n'attend pas un verrou : une montée de version qui tient
            # la table, dans le processus même de l'opérateur, le bloquerait sans
            # fin. Au-delà, l'écriture échoue et le refus remonte seul.
            cr.execute("SET LOCAL lock_timeout = '2s'")
            env = api.Environment(cr, api.SUPERUSER_ID, {})
            return env[self._name].create(values).id

    @api.model
    def _wms_internal_partners(self, partners):
        """Les contacts d'utilisateurs internes actifs, et d'eux seuls.

        Le relevé nomme les marchandises de plusieurs clients : il ne part ni à
        un contact externe, ni à un contact sans utilisateur, ni à un contact
        qu'un utilisateur du portail partage avec un utilisateur interne.
        """
        return partners.filtered(
            lambda partner: partner.user_ids
            and not any(user.share for user in partner.user_ids)
        )

    @api.model
    def _wms_refusal_configured_recipients(self):
        """Les destinataires du réglage, réduits aux contacts internes.

        Un contact externe trouvé dans la valeur enregistrée (posée à la main, ou
        dont l'utilisateur a changé depuis) est écarté et journalisé.
        """
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_str(self.RECIPIENTS_PARAM, "")
            or ""
        )
        tokens = raw.replace(";", ",").split(",")
        ids = [int(tok) for tok in tokens if tok.strip().isdigit()]
        partners = self.env["res.partner"].browse(ids).exists()
        internal = self._wms_internal_partners(partners)
        rejected = partners - internal
        if rejected:
            _logger.warning(
                "wms_zone_constraint: forbidden zone refusals not sent to %s, "
                "who are not internal users",
                ", ".join(rejected.mapped("display_name")),
            )
        return internal

    @api.model
    def _wms_refusal_company_partners(self, partners):
        """Ceux des contacts dont tous les utilisateurs actifs sont autorisés
        sur la société courante (``env.company``) : seuls à lire le relevé de
        ses refus ; un contact partagé avec un utilisateur d'une autre société
        en est exclu. Les autres sont journalisés."""
        company = self.env.company
        allowed = partners.sudo().with_context(active_test=True).filtered(
            lambda partner: partner.user_ids
            and all(company in user.company_ids for user in partner.user_ids)
        )
        allowed = partners.browse(allowed.ids)
        if partners - allowed:
            _logger.info(
                "wms_zone_constraint: refusal digest of %s not sent to %s, who "
                "are not allowed on this company",
                company.name,
                ", ".join((partners - allowed).sudo().mapped("display_name")),
            )
        return allowed

    @api.model
    def _wms_refusal_recipients(self):
        """Les destinataires du relevé de la société courante : ceux du réglage
        autorisés sur elle ; à défaut, le contact de la société."""
        configured = self._wms_refusal_configured_recipients()
        return self._wms_refusal_company_partners(configured) or self.env.company.partner_id

    @api.model
    def _cron_wms_refusal_digest(self):
        """Relevé quotidien : chaque refus non encore signalé part une fois.

        Une tâche planifiée voit les refus de toutes les sociétés : un relevé
        par société, sous cette société, à ses seuls destinataires. Un refus
        sans société (trace ancienne) part avec la société de la tâche ; celui
        d'une société qui n'existe plus ne part chez aucune autre : il reste
        non signalé, et journalisé. Rend les ``mail.mail`` créés, vides quand
        rien n'est neuf.
        """
        refusals = self.search([("notified", "=", False)], order="refusal_date, id")
        company_by_id = {
            company.id: company
            for company in self.env["res.company"]
            .browse(set(refusals.mapped("company_id")) - {0})
            .exists()
        }
        company_by_id[0] = self.env.company
        orphans = refusals.filtered(
            lambda refusal: (refusal.company_id or 0) not in company_by_id
        )
        if orphans:
            _logger.warning(
                "wms_zone_constraint: %d forbidden zone refusal(s) of a company "
                "that no longer exists (ids %s) are sent to no other company",
                len(orphans),
                sorted(set(orphans.mapped("company_id"))),
            )
        by_company = (refusals - orphans).grouped(
            lambda refusal: company_by_id[refusal.company_id or 0]
        )
        mails = self.env["mail.mail"]
        for company, company_refusals in by_company.items():
            mails |= self.with_company(company)._wms_refusal_digest(company_refusals)
        return mails

    @api.model
    def _wms_refusal_digest(self, refusals):
        """Le relevé des refus ``refusals``, tous de la société courante.

        Le relevé part dans la tâche même, et ses refus ne sont marqués
        « signalés » que si le courriel est parti : un envoi en échec les garde
        pour le relevé suivant, et le courriel en échec reste dans la file, avec
        sa cause.
        """
        recipients = self._wms_refusal_recipients()
        mail = (
            self.env["mail.mail"]
            .sudo()
            .create(
                {
                    "subject": _(
                        "Moves refused into a forbidden zone: %s", len(refusals)
                    ),
                    # Les heures dans le fuseau du premier destinataire ; sans
                    # utilisateur, celui de l'utilisateur du cron, sinon UTC.
                    "body_html": refusals._wms_digest_body(recipients.user_ids[:1].tz),
                    "recipient_ids": [Command.set(recipients.ids)],
                    "auto_delete": False,
                }
            )
        )
        mail.send(raise_exception=False)
        if mail.state == "sent":
            # Personne n'écrit sur ce journal : seul le relevé le marque.
            refusals.sudo().write({"notified": True})
        return mail

    def _wms_digest_body(self, tz):
        """Un tableau, une ligne par refus, sous les libellés des champs."""
        labels = self.fields_get(_DIGEST_COLUMNS, ["string"])
        header = Markup("").join(
            Markup("<th>%s</th>") % labels[name]["string"] for name in _DIGEST_COLUMNS
        )
        rows = Markup("").join(refusal._wms_digest_row(tz) for refusal in self)
        return Markup(
            '<p>%s</p><table border="1" cellpadding="4">'
            "<thead><tr>%s</tr></thead><tbody>%s</tbody></table>"
        ) % (
            _(
                "These moves were refused because the product's storage category "
                "is incompatible with the destination zone. Each attempt is "
                "reported once."
            ),
            header,
            rows,
        )

    def _wms_digest_row(self, tz):
        self.ensure_one()
        cells = [format_datetime(self.env, self.refusal_date, tz=tz)]
        cells += [self[name] or "" for name in _DIGEST_COLUMNS[1:]]
        return Markup("<tr>%s</tr>") % Markup("").join(
            Markup("<td>%s</td>") % cell for cell in cells
        )
