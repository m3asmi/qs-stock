# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le récapitulatif de fin de mois nomme chaque contrat en échec.

Il renvoyait au journal du serveur, que son lecteur ne lit pas. Le modèle de
courriel, enregistrement noupdate, change dans chaque langue de deux façons :

- le paragraphe d'erreur, repéré par sa condition (``wms_error_count``) et non
  par son texte, est remplacé par celui du fichier de données : aucune
  formulation, traduite à la main ou non, ne renvoie plus au journal ; un
  paragraphe traduit à la main redevient français ;
- le tableau des contrats en échec (``ctx['wms_error_rows']`` : contrat,
  client, mois, cause) est placé avant le tableau des factures — à défaut, à la
  fin du corps —, sauf si le corps parcourt déjà ces lignes ; une simple mention
  de la clé ne suffit pas.

Le reste d'un texte peut-être retouché sur la base n'est pas touché. Rejouable :
une seconde passe ne change plus rien.
"""
import logging
import re

from psycopg2.extras import Json

_logger = logging.getLogger(__name__)

ERROR_PARAGRAPH = re.compile(r"<p\b[^>]*wms_error_count[^>]*>.*?</p>", re.DOTALL)
PARAGRAPH = (
    "<p t-if=\"ctx.get('wms_error_count')\" style=\"color: #b03030;\">"
    "<strong t-out=\"ctx.get('wms_error_count')\"/> contrat(s) n'ont produit aucune "
    "facture : le traitement s'est arrêté sur eux. Tant que leur cause n'est pas "
    "levée, ces clients ne seront pas facturés pour la période.</p>"
)
TH = "text-align: left; padding: 4px 12px 4px 0; border-bottom: 1px solid #ccc;"
TD = "padding: 4px 12px 4px 0;"
TABLE = (
    "<table t-if=\"ctx.get('wms_error_rows')\" "
    'style="border-collapse: collapse; margin: 12px 0;">'
    f'<tr><th style="{TH}">Contrat en échec</th><th style="{TH}">Client</th>'
    f'<th style="{TH}">Mois</th>'
    '<th style="text-align: left; padding: 4px 0; border-bottom: 1px solid #ccc;">'
    "Cause</th></tr>"
    "<tr t-foreach=\"ctx.get('wms_error_rows') or []\" t-as=\"row\">"
    f"<td style=\"{TD}\" t-out=\"row['contract']\"/>"
    f"<td style=\"{TD}\" t-out=\"row['client']\"/>"
    f"<td style=\"{TD}\" t-out=\"row['month']\"/>"
    "<td style=\"padding: 4px 0;\" t-out=\"row['cause']\"/></tr></table>"
)
FAILED_TABLE = re.compile(r"t-foreach=[^>]*wms_error_rows")


def _with_failed_contracts(html):
    if not html:
        return html
    html = ERROR_PARAGRAPH.sub(lambda _match: PARAGRAPH, html)
    if FAILED_TABLE.search(html):
        return html
    index = html.find("<table")
    if index < 0:
        index = html.rfind("</div>")
    if index < 0:
        return html + TABLE
    return html[:index] + TABLE + html[index:]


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
        new_body = {
            lang: _with_failed_contracts(html) for lang, html in (body or {}).items()
        }
        if new_body != body:
            cr.execute(
                "UPDATE mail_template SET body_html = %s WHERE id = %s",
                (Json(new_body), template_id),
            )
            updated += 1
    _logger.info(
        "wms_3pl_billing: month-end template names each failed contract (%s row)",
        updated,
    )
