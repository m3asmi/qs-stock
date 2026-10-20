# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Retire du courriel des dépassements reportés son texte obsolète.

Le corps, enregistrement noupdate, citait une méthode technique comme marche à
suivre et annonçait l'heure manquante en UTC ; l'heure est désormais celle de
la société. Le corps n'est pas rechargé : il a pu être retouché, et
``body_html`` est traduit en JSONB, une valeur par langue. Le script retire
seulement, dans chaque langue où ils figurent, le nom de la méthode entre
parenthèses et la mention « (UTC) » ; tout le reste du texte, retouché ou non,
reste tel quel. Rejouable : après le retrait, ces textes ne s'y trouvent plus.
"""
import logging

_logger = logging.getLogger(__name__)

OBSOLETE = (
    "(wms.occupancy.record.action_backfill_occupancy)",
    " (UTC)",
)


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        UPDATE mail_template tpl
           SET body_html = (
                SELECT jsonb_object_agg(lang.key, to_jsonb(replace(replace(
                           lang.value, %(method)s, ''), %(utc)s, '')))
                  FROM jsonb_each_text(tpl.body_html) lang
               )
          FROM ir_model_data imd
         WHERE imd.module = 'wms_forfait_overrun'
           AND imd.name = 'mail_template_overrun_deferral'
           AND imd.model = 'mail.template'
           AND imd.res_id = tpl.id
           AND EXISTS (
                SELECT 1
                  FROM jsonb_each_text(tpl.body_html) lang
                 WHERE strpos(lang.value, %(method)s) > 0
                    OR strpos(lang.value, %(utc)s) > 0
               )
        """,
        {"method": OBSOLETE[0], "utc": OBSOLETE[1]},
    )
    _logger.info(
        "wms_forfait_overrun: obsolete text removed from the deferral mail body (%s row)",
        cr.rowcount,
    )
