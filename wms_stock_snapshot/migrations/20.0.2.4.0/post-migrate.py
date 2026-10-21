# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'alerte de seuil forfaitaire part au nom de la société qui alerte.

Le modèle de courriel, enregistrement noupdate, nommait ``user.company_id`` :
la société de l'utilisateur de la tâche planifiée, quelle que soit celle du
forfait. Il nomme désormais ``env.company``, que la tâche pose société par
société. Le script remplace cette seule expression dans l'objet et le corps,
toutes langues comprises, sans toucher au reste d'un texte peut-être retouché
sur la base. Rejouable : après le remplacement, l'expression ne s'y trouve plus.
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
               body_html = replace(tpl.body_html::text, 'user.company_id', 'env.company')::jsonb
          FROM ir_model_data imd
         WHERE imd.module = 'wms_stock_snapshot'
           AND imd.name = 'mail_template_threshold_alert'
           AND imd.model = 'mail.template'
           AND imd.res_id = tpl.id
           AND (
                tpl.subject::text LIKE '%%user.company_id%%'
             OR tpl.body_html::text LIKE '%%user.company_id%%'
           )
        """
    )
    _logger.info(
        "wms_stock_snapshot: threshold alert template now names the alerting "
        "company (%s row)",
        cr.rowcount,
    )
