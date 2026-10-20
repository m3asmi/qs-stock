# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le rapport client mensuel part au nom de la société qui l'envoie.

Le modèle de courriel, enregistrement noupdate, nommait
``user.company_id`` : la société du superutilisateur sous lequel tourne la
tâche, quelle que soit la société du client. Il nomme désormais
``env.company``, que l'envoi pose société par société. Le script remplace
cette seule expression dans l'objet, l'expéditeur et le corps, toutes langues
comprises, sans toucher au reste d'un texte peut-être retouché sur la base.
Rejouable : après le remplacement, l'expression ne s'y trouve plus.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        UPDATE mail_template tpl
           SET subject = replace(tpl.subject::text, 'user.company_id', 'env.company')::jsonb,
               body_html = replace(tpl.body_html::text, 'user.company_id', 'env.company')::jsonb,
               email_from = replace(tpl.email_from, 'user.company_id', 'env.company')
          FROM ir_model_data imd
         WHERE imd.module = 'wms_reports'
           AND imd.name = 'mail_template_client_report'
           AND imd.model = 'mail.template'
           AND imd.res_id = tpl.id
           AND (
                tpl.subject::text LIKE '%%user.company_id%%'
             OR tpl.body_html::text LIKE '%%user.company_id%%'
             OR tpl.email_from LIKE '%%user.company_id%%'
           )
        """
    )
    _logger.info(
        "wms_reports: client report template now names the sending company (%s row)",
        cr.rowcount,
    )
