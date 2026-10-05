# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import logging

_logger = logging.getLogger(__name__)

AMBIENT_XMLID = "cat_alimentaire_ambiant"
AMBIENT_NAME = "Produits alimentaires à température ambiante"
AMBIENT_CODE = "ALIMENTAIRE_AMBIANT"


def _legacy_categories(env):
    """Catégories déjà présentes avant l'arrivée du référentiel ONSSA.

    `wms_zone_constraint` est déployé depuis longtemps et son modèle de
    catégorie est libre : toute base réelle en contient. Elles n'ont ni code,
    ni agrément, ni parent.
    """
    return env["wms.zone.category"].with_context(active_test=False).search(
        [("code", "in", (False, ""))]
    )


def pre_init_hook(env):
    """Fill uncategorised articles BEFORE the schema pass, not after.

    Ordering is the whole point. ``wms_zone_category_id`` becomes required, and
    Odoo applies NOT NULL while loading the module — before any post_init hook
    runs. On a database holding legacy articles the column still has nulls at
    that moment, so Odoo logs "Missing not-null constraint" and moves on: the
    field is required in the ORM and unconstrained in PostgreSQL. The module
    would declare a guarantee the database does not hold — the same class of
    defect as an ignored _sql_constraints list.

    Running here instead means the column is already clean when the schema pass
    happens, so NOT NULL is applied on fresh and migrated databases alike.

    The fallback is ALIMENTAIRE_AMBIANT, the least constraining authorisation:
    a wrong guess can never silently authorise a cold-chain product into a warm
    chamber. Migrated articles are logged for review.
    """
    # Le champ `code` de ce module devient obligatoire. Les catégories déjà
    # présentes n'en ont pas : sans valeur ici, la passe de schéma refuse le
    # NOT NULL et le module déclare une garantie que la base n'applique pas —
    # exactement le défaut que ce hook existe pour empêcher, reproduit sur une
    # autre colonne.
    env.cr.execute(
        "ALTER TABLE wms_zone_category ADD COLUMN IF NOT EXISTS code varchar"
    )
    env.cr.execute(
        "UPDATE wms_zone_category SET code = 'LEGACY_' || id "
        "WHERE code IS NULL OR code = ''"
    )
    env.cr.execute(
        "SELECT count(*) FROM wms_zone_category WHERE code LIKE 'LEGACY_%'"
    )
    legacy_count = env.cr.fetchone()[0]
    if legacy_count:
        _logger.warning(
            "ONSSA: %s catégorie(s) préexistante(s) sans code ONSSA. Elles "
            "reçoivent un code LEGACY_<id> et sont rendues incompatibles avec "
            "les cinq agréments, en attendant classification. Voir le rapport "
            "de contrôle.",
            legacy_count,
        )

    orphans = env["product.template"].with_context(active_test=False).search(
        [("wms_zone_category_id", "=", False)]
    )
    if not orphans:
        return

    # The data file carries the same xmlid, so it updates this very record
    # instead of creating a second ambient category.
    category = env["wms.zone.category"].create({"name": AMBIENT_NAME})
    # `code` belongs to this module and does not exist yet, so the ORM cannot
    # set it. Left null, the schema pass would refuse NOT NULL on `code` for
    # exactly the same reason it would have refused it on the article field.
    # Creating the column here and filling it keeps both guarantees real.
    env.cr.execute(
        "ALTER TABLE wms_zone_category ADD COLUMN IF NOT EXISTS code varchar"
    )
    env.cr.execute(
        "UPDATE wms_zone_category SET code = %s WHERE id = %s",
        (AMBIENT_CODE, category.id),
    )
    env["ir.model.data"].create({
        "module": "wms_onssa_ma",
        "name": AMBIENT_XMLID,
        "model": "wms.zone.category",
        "res_id": category.id,
        "noupdate": True,
    })
    orphans.write({"wms_zone_category_id": category.id})
    _logger.warning(
        "ONSSA migration: %s article(s) had no category and were attached to "
        "%s. Review them — the fallback is a default, not a classification.",
        len(orphans), AMBIENT_NAME,
    )


def post_init_hook(env):
    """Signaler les catégories préexistantes que le référentiel ne classe pas.

    L'isolement lui-même n'est pas écrit ici : c'est une règle de décision
    portée par ``is_incompatible_with`` (voir ``_wms_is_unclassified``), de
    sorte que classer une catégorie lève l'isolement sans rien à nettoyer.

    Ce hook ne fait donc qu'une chose, mais elle compte : rendre ces catégories
    visibles à l'exploitant. Une catégorie non classée refuse tout, ce qui est
    la lecture conservatrice que veut la matrice — mais bloquer sans le dire
    produirait des refus incompréhensibles au quai.
    """
    legacy = env["wms.zone.category"]._wms_list_unclassified()
    if not legacy:
        return
    _logger.warning(
        "ONSSA: %s catégorie(s) non classée(s) — elles refusent tout tant "
        "qu'elles n'ont pas de parent : %s. Les classer pour lever le refus.",
        len(legacy), ", ".join(legacy.mapped("code")),
    )
