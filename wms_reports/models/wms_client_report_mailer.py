# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Envoi automatique du rapport client par courriel.

La règle oppose l'état antérieur — « Excel envoyé manuellement » — à
l'objectif : « PDF automatique par email ». L'édition existait déjà
(`wms.report.stock.wizard`) ; ce qui manquait, c'est la main qui l'envoie.

**La tâche planifiée est livrée désactivée.** Elle écrit à des tiers — les
clients du dépositaire — et le jour où elle s'active doit être une décision,
pas un effet de bord d'installation. C'est la même convention que la
facturation de fin de mois (`wms_3pl_billing`).
"""
import logging

from odoo import _, api, fields, models

_logger = logging.getLogger(__name__)


class WmsClientReportMailer(models.AbstractModel):
    _name = "wms.client.report.mailer"
    _description = "Envoi automatique du rapport client"

    # Destinataires en copie (ids ``res.partner`` séparés par des virgules) :
    # l'exploitant veut souvent garder une trace de ce qui part chez le client.
    COPY_RECIPIENTS_PARAM = "wms_reports.client_report_copy_ids"

    @api.model
    def _wms_report_date(self, report_date=None):
        """Date du rapport envoyé : le jour de l'envoi.

        Ce serait plus utile d'arrêter le rapport à la fin du mois, pour que le
        client compare son stock et sa facture au même instant. Ce n'est pas
        possible aujourd'hui : l'édition de stock par client lit
        ``stock.quant``, qui ne porte que les quantités **courantes**. Le
        contexte ``to_date`` qu'elle pose n'est lu par aucun code du socle
        ``stock`` pour ce modèle — une date passée y produit donc le stock du
        jour, sans le dire.

        Tant que cette édition ne sait pas remonter le temps, ce courriel
        n'annonce pas un arrêté qu'il ne tient pas : il envoie le stock du
        jour, et le dit. L'écart est consigné au registre du guide.
        """
        if report_date:
            return fields.Date.to_date(report_date)
        return fields.Date.today()

    @api.model
    def _wms_owners_with_stock(self):
        """Clients propriétaires ayant du stock dans l'entrepôt.

        `wms.pallet.owner_id` en état `stored` : c'est la définition que le
        reste du dépôt utilise pour « client actif », et elle porte la
        ségrégation par client. Un client sans palette n'a pas de rapport à
        recevoir.
        """
        if "wms.pallet" not in self.env:
            return self.env["res.partner"]
        pallets = self.env["wms.pallet"].search(
            [
                ("state", "=", "stored"),
                ("company_id", "=", self.env.company.id),
            ]
        )
        return pallets.owner_id

    @api.model
    def _wms_copy_recipients(self):
        """Contacts internes mis en copie de chaque rapport client.

        Cette copie voit passer le stock de **tous** les clients, mois après
        mois. Un contact de portail écarté par erreur dans ce paramètre
        recevrait donc le stock de ses concurrents : les partenaires liés à un
        utilisateur externe sont retirés, et la liste retenue est journalisée à
        chaque exécution — un paramètre sans écran ni trace serait invérifiable.
        """
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_param(self.COPY_RECIPIENTS_PARAM, "")
            or ""
        )
        ids = [
            int(token)
            for token in raw.replace(";", ",").split(",")
            if token.strip().isdigit()
        ]
        partners = self.env["res.partner"].browse(ids).exists()
        internal = partners.filtered(
            lambda partner: not any(user.share for user in partner.user_ids)
        )
        rejected = partners - internal
        if rejected:
            _logger.warning(
                "wms_reports : copie du rapport client refusée à %s — "
                "un contact externe ne reçoit pas le stock des autres clients.",
                ", ".join(rejected.mapped("display_name")),
            )
        return internal

    @api.model
    def _wms_render_client_report(self, owner, report_date):
        """Rend la situation de stock d'un client et retourne la pièce jointe.

        En test, Odoo rend le HTML plutôt que d'appeler wkhtmltopdf : la pièce
        jointe suit ce que le rendu a réellement produit, plutôt que d'annoncer
        un PDF qui n'en est pas un.
        """
        wizard = self.env["wms.report.stock.wizard"].create(
            {"owner_id": owner.id, "date": report_date}
        )
        data = {
            "owner_id": owner.id,
            "owner_name": owner.name,
            "date": report_date.isoformat(),
        }
        # L'identifiant externe, et non ``report_name`` : l'édition PDF et
        # l'édition XLSX partagent le même ``report_name``, et la résolution
        # par ce nom prend la première venue. Nommer l'action lève l'ambiguïté.
        content, content_type = self.env["ir.actions.report"]._render_qweb_pdf(
            "wms_reports.action_report_wms_stock_by_client",
            res_ids=wizard.ids,
            data=data,
        )
        is_pdf = content_type == "pdf"
        filename = "%s-%s.%s" % (
            _("Situation de stock"),
            report_date.isoformat(),
            "pdf" if is_pdf else "html",
        )
        return self.env["ir.attachment"].create(
            {
                "name": filename,
                "type": "binary",
                "raw": content,
                "mimetype": "application/pdf" if is_pdf else "text/html",
                "res_model": "res.partner",
                "res_id": owner.id,
            }
        )

    @api.model
    def action_send_monthly_client_reports(self, report_date=None):
        """Point d'entrée de la tâche planifiée mensuelle.

        Un courriel par client ayant du stock, avec son édition en pièce
        jointe. Un client sans adresse de courriel est sauté et journalisé :
        l'envoi ne doit pas s'arrêter au premier contact incomplet, et un
        silence non journalisé serait pire que l'absence d'envoi.

        Chaque client est isolé dans son propre point de reprise, comme les
        contrats du traitement de fin de mois : sans cela, une donnée fautive
        chez un seul client annulerait l'envoi de tous les autres, y compris
        ceux déjà mis en file dans la même transaction.

        :return: nombre de courriels mis en file
        """
        report_date = self._wms_report_date(report_date)
        template = self.env.ref(
            "wms_reports.mail_template_client_report",
            raise_if_not_found=False,
        )
        if not template:
            _logger.warning(
                "wms_reports : modèle du rapport client introuvable, "
                "aucun envoi."
            )
            return 0
        copy_partners = self._wms_copy_recipients()
        if copy_partners:
            _logger.info(
                "wms_reports : rapport client mis en copie à %s.",
                ", ".join(copy_partners.mapped("display_name")),
            )
        copies = [(4, partner.id) for partner in copy_partners]
        sent = 0
        skipped = []
        failed = []
        for owner in self._wms_owners_with_stock():
            if not (owner.email or "").strip():
                skipped.append(owner.display_name)
                continue
            try:
                with self.env.cr.savepoint():
                    attachment = self._wms_render_client_report(
                        owner, report_date
                    )
                    template.with_context(
                        wms_report_date=report_date
                    ).send_mail(
                        owner.id,
                        email_values={
                            "recipient_ids": [(4, owner.id)] + copies,
                            "attachment_ids": [(4, attachment.id)],
                        },
                    )
            except Exception as error:  # noqa: BLE001 — un client ne bloque pas les autres
                failed.append(owner.display_name)
                _logger.error(
                    "wms_reports : rapport client de %s non envoyé (%s).",
                    owner.display_name,
                    error,
                )
                continue
            sent += 1
        if skipped:
            _logger.warning(
                "wms_reports : rapport client non envoyé, adresse de "
                "courriel absente — %s.",
                ", ".join(skipped),
            )
        _logger.info(
            "wms_reports : rapport client du %s envoyé à %d client(s), "
            "%d sans adresse, %d en échec.",
            report_date,
            sent,
            len(skipped),
            len(failed),
        )
        return sent
