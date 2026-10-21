# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Reconfiguration des règles d'audit appartenant à d'autres modules.

`auditlog.rule` impose `unique(model_id)` : au plus une règle par modèle
audité. Trois des six familles d'opérations critiques ont déjà leur
règle, livrée par un autre module, en `log_type='fast'` (aucune valeur avant)
et `state='draft'` (jamais abonnée, donc rien n'est journalisé).

Redéclarer ces enregistrements sous leurs external ids d'origine
transférerait leur propriété à ce module : l'ordre de mise à jour déciderait
alors de la configuration effective, et une désinstallation les laisserait
actifs sans moyen de rétablir l'état initial. La configuration est donc
appliquée ici, sans toucher aux métadonnées d'external id, et l'état d'origine
est conservé pour être rendu à la désinstallation.
"""
import json
import logging

from odoo.tools import SQL

from .models.auditlog_log import company_field_of

_logger = logging.getLogger(__name__)

#: Règles appartenant à un autre module, adoptées en configuration seulement.
ADOPTED_RULES = (
    "wms_3pl_billing.auditlog_rule_wms_pallet_valuation",
    "wms_picking_workflow.auditlog_rule_stock_picking",
    "wms_zone_constraint.auditlog_rule_wms_zone_derogation",
)

#: Paramètre portant l'état d'origine des règles adoptées.
BACKUP_PARAM = "wms_audit_config.adopted_rules_backup"

#: Configuration exigée : valeur avant/après, et règle réellement
#: abonnée. `full` est la seule valeur qui conserve la valeur d'avant.
MANAGED_VALUES = {
    "log_create": True,
    "log_write": True,
    "log_unlink": True,
    "log_type": "full",
    "state": "confirmed",
}


def post_init_hook(env):
    """Passer les règles adoptées en valeur avant/après, une fois abonnées."""
    params = env["ir.config_parameter"].sudo()
    backup = json.loads(params.get_str(BACKUP_PARAM) or "{}")
    for xml_id in ADOPTED_RULES:
        rule = env.ref(xml_id, raise_if_not_found=False)
        if not rule:
            _logger.warning(
                "wms_audit_config : règle d'audit %s introuvable ; la famille "
                "d'opérations correspondante reste non journalisée.",
                xml_id,
            )
            continue
        # Ne capturer l'état d'origine qu'au premier passage : une seconde
        # exécution du hook enregistrerait notre propre configuration.
        if xml_id not in backup:
            backup[xml_id] = {name: rule[name] for name in MANAGED_VALUES}
        rule.write(dict(MANAGED_VALUES))
    params.set_str(BACKUP_PARAM, json.dumps(backup))
    fill_log_company(env)


def fill_log_company(env):
    """Donner aux traces sans société celle de l'enregistrement audité.

    Rejoué sans effet : seules les traces sans société sont visées. Une trace
    dont l'enregistrement a disparu (suppression) ou ne porte aucune société
    reste sans société, donc partagée entre les sociétés.
    """
    # Les requêtes ci-dessous lisent la base : les écritures encore en cache
    # doivent y être.
    env.flush_all()
    env.cr.execute(
        SQL(
            "SELECT model_model, array_agg(DISTINCT res_id) FROM auditlog_log"
            " WHERE company_id IS NULL AND res_id > 0 AND model_model IS NOT NULL"
            " GROUP BY model_model"
        )
    )
    for model_name, res_ids in env.cr.fetchall():
        if not company_field_of(env, model_name):
            continue
        model = env[model_name].sudo().with_context(active_test=False)
        records = model.browse(res_ids).exists()
        by_company = {}
        for record in records:
            if record.company_id:
                by_company.setdefault(record.company_id.id, []).append(record.id)
        for company_id, ids in by_company.items():
            env.cr.execute(
                SQL(
                    "UPDATE auditlog_log SET company_id = %s"
                    " WHERE company_id IS NULL AND model_model = %s"
                    " AND res_id = ANY(%s)",
                    company_id,
                    model_name,
                    ids,
                )
            )
    env["auditlog.log"].invalidate_model(["company_id"])


def uninstall_hook(env):
    """Rendre aux règles adoptées leur état d'origine.

    Une règle qui ne porte plus exactement notre configuration a été modifiée
    entre-temps par quelqu'un d'autre : elle est laissée telle quelle plutôt
    qu'écrasée par une valeur devenue obsolète.
    """
    params = env["ir.config_parameter"].sudo()
    backup = json.loads(params.get_str(BACKUP_PARAM) or "{}")
    for xml_id, original in backup.items():
        rule = env.ref(xml_id, raise_if_not_found=False)
        if not rule:
            continue
        if any(rule[name] != value for name, value in MANAGED_VALUES.items()):
            _logger.info(
                "wms_audit_config : règle %s modifiée depuis son adoption ; "
                "état d'origine non rétabli.",
                xml_id,
            )
            continue
        rule.write(original)
    params.set_str(BACKUP_PARAM, False)
