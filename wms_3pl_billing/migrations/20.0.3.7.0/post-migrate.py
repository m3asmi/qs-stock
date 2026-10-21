# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le récapitulatif de fin de mois nomme les mois rattrapés.

Une exécution manquée de la fin de mois se rattrape à la suivante, mois par
mois. Le modèle de courriel, enregistrement noupdate, reçoit le paragraphe qui
nomme ces mois (``ctx['wms_caught_up_months']``), dans chaque langue, placé
avant le tableau des factures — à défaut, à la fin du corps. Le reste d'un
texte peut-être retouché sur la base n'est pas touché. Rejouable : un corps qui
nomme déjà la clé est laissé tel quel.
"""
import logging

from psycopg2.extras import Json

_logger = logging.getLogger(__name__)

PARAGRAPH = (
    "<p t-if=\"ctx.get('wms_caught_up_months')\">"
    "Mois rattrapés, qu'une exécution manquée n'avait pas facturés : "
    "<strong t-out=\"ctx.get('wms_caught_up_months')\"/>.</p>"
)


def _with_paragraph(html):
    if not html or "wms_caught_up_months" in html:
        return html
    index = html.find("<table")
    if index < 0:
        index = html.rfind("</div>")
    if index < 0:
        return html + PARAGRAPH
    return html[:index] + PARAGRAPH + html[index:]


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        SELECT tpl.id, tpl.body_html
          FROM mail_template tpl
          JOIN ir_model_data imd
            ON imd.res_id = tpl.id
           AND imd.model = 'mail.template'
           AND imd.module = 'wms_3pl_billing'
           AND imd.name = 'mail_template_month_end_review'
        """
    )
    updated = 0
    for template_id, body in cr.fetchall():
        new_body = {lang: _with_paragraph(html) for lang, html in (body or {}).items()}
        if new_body != body:
            cr.execute(
                "UPDATE mail_template SET body_html = %s WHERE id = %s",
                (Json(new_body), template_id),
            )
            updated += 1
    _logger.info(
        "wms_3pl_billing: month-end template names the months caught up (%s row)",
        updated,
    )
