# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'objet du récapitulatif de fin de mois écrit 0 facture(s).

Le rendu en ligne d'Odoo n'écrit rien pour une valeur nulle : un mois sans
brouillon donnait « Fin de mois :  facture(s) brouillon ». Le modèle de
courriel, enregistrement noupdate, reçoit dans chaque langue le compte écrit
comme un nombre. Le reste d'un objet peut-être retouché sur la base n'est pas
touché. Rejouable : un objet qui n'a plus l'ancienne expression est laissé tel
quel.
"""
import logging

from psycopg2.extras import Json

_logger = logging.getLogger(__name__)

OLD = "{{ ctx.get('wms_invoice_count') }}"
NEW = "{{ '%d' % (ctx.get('wms_invoice_count') or 0) }}"


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        SELECT tpl.id, tpl.subject
          FROM mail_template tpl
          JOIN ir_model_data imd
            ON imd.res_id = tpl.id
           AND imd.model = 'mail.template'
           AND imd.module = 'wms_3pl_billing'
           AND imd.name = 'mail_template_month_end_review'
        """
    )
    updated = 0
    for template_id, subject in cr.fetchall():
        new_subject = {
            lang: text.replace(OLD, NEW) if text else text
            for lang, text in (subject or {}).items()
        }
        if new_subject != subject:
            cr.execute(
                "UPDATE mail_template SET subject = %s WHERE id = %s",
                (Json(new_subject), template_id),
            )
            updated += 1
    _logger.info(
        "wms_3pl_billing: month-end subject writes 0 invoice(s) (%s row)",
        updated,
    )
