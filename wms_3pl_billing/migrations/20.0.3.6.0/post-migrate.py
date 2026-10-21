# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le récapitulatif de fin de mois part au nom de la société qu'il résume.

Le modèle de courriel, enregistrement noupdate, nommait ``user.company_id`` :
la société de l'utilisateur de la tâche planifiée, quelle que soit celle des
factures. Il nomme désormais ``env.company``, que la fin de mois pose société
par société. Le script remplace cette seule expression dans l'objet,
l'expéditeur et le corps, toutes langues comprises, sans toucher au reste d'un
texte peut-être retouché sur la base. Rejouable : après le remplacement,
l'expression ne s'y trouve plus.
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
         WHERE imd.module = 'wms_3pl_billing'
           AND imd.name = 'mail_template_month_end_review'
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
        "wms_3pl_billing: month-end template now names the billed company (%s row)",
        cr.rowcount,
    )
