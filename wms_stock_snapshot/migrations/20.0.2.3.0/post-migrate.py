# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La DLC alertée devient une note par société, et le courriel de l'alerte DLC
nomme la société qui alerte.

1. ``stock.lot.wms_dlc_alerted_expiry`` (une date par lot) est remplacé par
   ``stock.lot.wms_dlc_alerts`` (une note par société) : un lot sans société,
   en stock chez deux sociétés, n'était alerté que pour l'une. La date notée
   est reprise pour la société du lot ; pour un lot partagé, pour les sociétés
   dont un utilisateur porte une activité d'alerte DLC sur le lot (ouverte ou
   traitée), à défaut pour celles de ses palettes. Une base venue d'avant
   20.0.2.2.0 n'a pas l'ancienne colonne : la date est alors l'échéance de la
   dernière activité d'alerte du lot, comme le faisait 20.0.2.2.0.
2. L'objet et le corps du modèle ``mail_template_dlc_alert`` (noupdate) sont
   rechargés depuis le fichier de données : ils disaient la société de
   l'utilisateur de la tâche planifiée. Ses autres champs restent tels quels.

Rejouable : un lot déjà noté est laissé, et recharger deux fois écrit la même
valeur.
"""

from lxml import etree

from odoo import SUPERUSER_ID, api, fields
from odoo.tools import file_open
from odoo.tools.convert import xml_import

DATA_FILE = "wms_stock_snapshot/data/mail_templates.xml"
XMLID = "mail_template_dlc_alert"
OLD_COLUMN = "wms_dlc_alerted_expiry"


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    _backfill_alerts(env)
    _reload_template(env)


def _alert_activities(env, lot_ids=None):
    Snapshot = env["wms.stock.snapshot"]
    alert_types = env["mail.activity.type"].with_context(active_test=False).search(
        [("name", "in", [Snapshot.ALERTE_DLC, Snapshot.ALERTE_DLC_HERITE])]
    )
    if not alert_types:
        return env["mail.activity"]
    domain = [
        ("res_model", "=", "stock.lot"),
        ("activity_type_id", "in", alert_types.ids),
        ("date_deadline", "!=", False),
    ]
    if lot_ids is not None:
        domain.append(("res_id", "in", list(lot_ids)))
    return env["mail.activity"].with_context(active_test=False).search(domain)


def _old_expiries(env):
    """La date notée par lot : l'ancienne colonne si elle existe, sinon (base
    venue d'avant 20.0.2.2.0) l'échéance de la dernière activité d'alerte."""
    cr = env.cr
    cr.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'stock_lot' AND column_name = %s",
        [OLD_COLUMN],
    )
    if cr.fetchone():
        cr.execute(
            "SELECT id, wms_dlc_alerted_expiry FROM stock_lot "
            "WHERE wms_dlc_alerted_expiry IS NOT NULL"
        )
        return dict(cr.fetchall())
    latest = {}
    for activity in _alert_activities(env):
        current = latest.get(activity.res_id)
        if not current or activity.date_deadline > current:
            latest[activity.res_id] = activity.date_deadline
    return latest


def _alerted_companies(env, lot, activities):
    """Les sociétés pour lesquelles le lot a été alerté.

    Celle du lot ; pour un lot partagé, celles des utilisateurs qui portent une
    activité d'alerte sur le lot (réduites à celles de ses palettes quand elles
    s'y trouvent : un utilisateur autorisé partout n'alerte pas pour toutes) ;
    sans activité, celles de ses palettes.
    """
    if lot.company_id:
        return lot.company_id
    pallet_companies = (
        env["wms.pallet.lot"].search([("lot_id", "=", lot.id)]).pallet_id.company_id
    )
    holders = activities.filtered(lambda activity: activity.res_id == lot.id).user_id
    if holders:
        return (holders.company_ids & pallet_companies) or holders.company_ids
    return pallet_companies


def _backfill_alerts(env):
    expiries = _old_expiries(env)
    if not expiries:
        return
    lots = env["stock.lot"].browse(expiries).exists()
    lots = lots.filtered(lambda lot: not lot.wms_dlc_alerts)
    activities = _alert_activities(env, lots.ids)
    for lot in lots:
        expiry = fields.Date.to_string(expiries[lot.id])
        companies = _alerted_companies(env, lot, activities)
        if companies:
            lot._wms_dlc_write_alerts(
                {
                    str(company.id): {"expiry": expiry, "activity": False}
                    for company in companies
                }
            )


def _reload_template(env):
    data = env["ir.model.data"].search(
        [("module", "=", "wms_stock_snapshot"), ("name", "=", XMLID)]
    )
    if not data:
        return
    with file_open(DATA_FILE, "rb") as fp:
        source = etree.parse(fp).find(f".//record[@id='{XMLID}']")
    # L'objet et le corps seuls : nom et suppression automatique, peut-être
    # retouchés sur la base, restent tels quels.
    root = etree.Element("odoo")
    record = etree.SubElement(root, "record", id=XMLID, model="mail.template")
    for name in ("subject", "body_html"):
        record.append(source.find(f"field[@name='{name}']"))
    # Le chargeur saute un enregistrement noupdate en mise à jour : on lève le
    # drapeau le temps de recharger ces champs, puis on le repose.
    data.noupdate = False
    xml_import(env, "wms_stock_snapshot", {}, "update", xml_filename=DATA_FILE).parse(root)
    data.noupdate = True
