# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La revue des zones relais prend une société.

1. Ajoutée par cette version, ``wms.relay.review.company_id`` a reçu à la mise
   à jour la société par défaut ; une revue d'avant pouvait mêler les zones de
   plusieurs sociétés. Chaque revue est partagée par la société des zones de
   ses lignes : elle garde le groupe le plus fourni (à égalité, la société de
   plus petit id) et prend sa société ; les lignes de chaque autre société
   passent dans une nouvelle revue de cette société, même date, même seuil,
   mêmes observations. Les lignes d'une zone sans société restent où elles
   sont ; une revue sans ligne garde la société reçue.
2. L'objet, l'expéditeur et le corps du modèle ``mail_template_relay_stagnation``
   (noupdate) sont rechargés depuis le fichier de données : ils disaient la
   société de l'utilisateur de la tâche planifiée. Ses autres champs restent.

Rejouable : une revue déjà d'une seule société n'est plus touchée.
"""

from lxml import etree

from odoo import SUPERUSER_ID, api
from odoo.tools import file_open
from odoo.tools.convert import xml_import

DATA_FILE = "wms_relay_zone/data/mail_templates.xml"
XMLID = "mail_template_relay_stagnation"


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    _split_reviews(env)
    _reload_template(env)


def _split_reviews(env):
    Review = env["wms.relay.review"]
    for review in Review.search([("line_ids", "!=", False)]):
        groups = review.line_ids.filtered(
            lambda line: line.location_id.company_id
        ).grouped(lambda line: line.location_id.company_id)
        if not groups:
            continue
        keeper = min(groups, key=lambda company: (-len(groups[company]), company.id))
        for company, lines in groups.items():
            if company == keeper:
                continue
            split = Review.with_company(company).create(
                {
                    "date": review.date,
                    "company_id": company.id,
                    "stagnation_threshold_days": review.stagnation_threshold_days,
                    "notes": review.notes,
                }
            )
            lines.write({"review_id": split.id})
        if review.company_id != keeper:
            review.company_id = keeper


def _reload_template(env):
    data = env["ir.model.data"].search(
        [("module", "=", "wms_relay_zone"), ("name", "=", XMLID)]
    )
    if not data:
        return
    with file_open(DATA_FILE, "rb") as fp:
        source = etree.parse(fp).find(f".//record[@id='{XMLID}']")
    # L'objet, l'expéditeur et le corps seuls : nom et suppression automatique,
    # peut-être retouchés sur la base, restent tels quels.
    root = etree.Element("odoo")
    record = etree.SubElement(root, "record", id=XMLID, model="mail.template")
    for name in ("subject", "email_from", "body_html"):
        record.append(source.find(f"field[@name='{name}']"))
    # Le chargeur saute un enregistrement noupdate en mise à jour : on lève le
    # drapeau le temps de recharger ces champs, puis on le repose.
    data.noupdate = False
    xml_import(env, "wms_relay_zone", {}, "update", xml_filename=DATA_FILE).parse(root)
    data.noupdate = True
