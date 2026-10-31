# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Audit Config",
    "version": "20.0.2.2.0",
    "author": "Qamar Soft",
    "summary": (
        "Business-day boundary (00:00) and before/after audit trail on critical operations."
    ),
    "category": "Warehouse",
    # Le métier exige deux choses distinctes : une convention de clôture à 00:00 qui
    # conditionne l'arithmétique de facturation (INV-135), et un journal
    # valeur avant/après sur les opérations critiques (INV-136).
    #
    # auditlog.rule porte une contrainte SQL unique(model_id) : au plus UNE
    # règle par modèle audité. Trois des six familles d'opérations critiques
    # sont déjà pourvues d'une règle, livrée par un autre module, en
    # log_type='fast' (pas de valeur avant) et state='draft' (inactive) :
    #
    #   wms_3pl_billing      -> wms.pallet          (valeur déclarée)
    #   wms_picking_workflow -> stock.picking       (validation réception)
    #   wms_zone_constraint  -> wms.zone.derogation (dérogation sanitaire)
    #
    # Ce module ne redéclare PAS ces enregistrements sous leurs external ids
    # d'origine : cela transférerait à wms_audit_config la propriété de données
    # appartenant à trois autres modules, sans restauration fiable et avec un
    # résultat dépendant de l'ordre de mise à jour. Il possède en données
    # (noupdate="0") uniquement les trois modèles restants, et reconfigure les
    # trois règles préexistantes via post_init_hook, de façon idempotente ;
    # uninstall_hook rétablit leurs valeurs d'origine.
    #
    # Les trois fichiers fournisseurs sont en noupdate="1" : une mise à jour
    # ordinaire de ces modules ne réécrit pas leurs règles, et la
    # configuration posée ici survit. Le seul cas de perte est une
    # réinstallation (désinstallation puis installation) d'un fournisseur, qui
    # recrée sa règle en draft/fast ; il faut alors remettre à jour
    # wms_audit_config pour rejouer post_init_hook.
    "depends": [
        "account",
        "auditlog",
        "contract",
        "product_expiry",
        "stock",
        "wms_3pl_billing",
        "wms_forfait_overrun",
        "wms_picking_workflow",
        "wms_stock_snapshot",
        "wms_zone_constraint",
    ],
    "data": [
        "data/auditlog_rules.xml",
        "views/wms_audit_log_views.xml",
        "views/res_company_views.xml",
        'security/ir.access.csv',
    ],
    "post_init_hook": "post_init_hook",
    "uninstall_hook": "uninstall_hook",
    "installable": True,
    "license": "AGPL-3",
}
