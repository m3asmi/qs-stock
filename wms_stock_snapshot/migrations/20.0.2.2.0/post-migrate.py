# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Note la DLC déjà alertée sur les lots, et recharge le corps du modèle de
courriel de l'alerte DLC, enregistrement noupdate.

Son corps disait la DLC de ``stock.lot`` et un seuil fixe de sept jours ; il
dit désormais la DLC alertée et le seuil réglé, passés par la tâche planifiée.
Seul le corps de ce modèle-ci est rechargé, depuis son fichier de données :
ses autres champs et le modèle de l'alerte de seuil, éventuellement retouchés
sur la base, restent tels quels.
Rejouable : recharger deux fois écrit la même valeur.
"""

from lxml import etree

from odoo import SUPERUSER_ID, api
from odoo.tools import file_open
from odoo.tools.convert import xml_import

DATA_FILE = "wms_stock_snapshot/data/mail_templates.xml"
XMLID = "mail_template_dlc_alert"


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    _backfill_alerted_expiry(env)
    _reload_body(env)


def _backfill_alerted_expiry(env):
    """Note sur chaque lot déjà alerté la DLC de sa dernière activité DLC.

    Avant cette version, l'échéance de l'activité était la DLC alertée. Sans
    cette reprise, une activité ouverte à la mise à jour puis traitée avant la
    première exécution de la tâche serait recréée. Ouvertes et traitées
    (archivées) comptent ; la plus récente par lot. Un lot déjà noté est laissé.

    Une base qui passe d'avant cette version à 20.0.2.3.0 ou au-delà n'a plus
    ce champ, remplacé par ``wms_dlc_alerts`` : la migration 20.0.2.3.0 fait
    alors cette reprise, société par société.
    """
    if "wms_dlc_alerted_expiry" not in env["stock.lot"]._fields:
        return
    Snapshot = env["wms.stock.snapshot"]
    alert_types = env["mail.activity.type"].with_context(active_test=False).search(
        [("name", "in", [Snapshot.ALERTE_DLC, Snapshot.ALERTE_DLC_HERITE])]
    )
    if not alert_types:
        return
    activities = env["mail.activity"].with_context(active_test=False).search(
        [
            ("res_model", "=", "stock.lot"),
            ("activity_type_id", "in", alert_types.ids),
            ("date_deadline", "!=", False),
        ]
    )
    latest = {}
    for activity in activities:
        current = latest.get(activity.res_id)
        if not current or activity.date_deadline > current:
            latest[activity.res_id] = activity.date_deadline
    lots = env["stock.lot"].browse(latest).exists()
    for lot in lots.filtered(lambda lot: not lot.wms_dlc_alerted_expiry):
        lot.wms_dlc_alerted_expiry = latest[lot.id]


def _reload_body(env):
    data = env["ir.model.data"].search(
        [("module", "=", "wms_stock_snapshot"), ("name", "=", XMLID)]
    )
    if not data:
        return
    with file_open(DATA_FILE, "rb") as fp:
        body = etree.parse(fp).find(f".//record[@id='{XMLID}']/field[@name='body_html']")
    # Le seul corps : nom, objet et suppression automatique, peut-être
    # retouchés sur la base, restent tels quels.
    root = etree.Element("odoo")
    record = etree.SubElement(root, "record", id=XMLID, model="mail.template")
    record.append(body)
    # Le chargeur saute un enregistrement noupdate en mise à jour : on lève le
    # drapeau le temps de recharger ce corps, puis on le repose.
    data.noupdate = False
    xml_import(env, "wms_stock_snapshot", {}, "update", xml_filename=DATA_FILE).parse(root)
    data.noupdate = True
