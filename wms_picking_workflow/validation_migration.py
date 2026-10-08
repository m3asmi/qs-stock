# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Des paliers conférés par les niveaux aux groupes de validation (2026-10-08).

Jusqu'ici, un niveau du privilège Exploitation conférait son palier — le Chef
d'équipe le N1, le Coordinateur le N2, le Responsable logistique le N3 —,
chaque palier impliquait celui du dessous, le porteur du N2 approuvait à la
place des paliers N1 et N2, et les expéditions passaient par les groupes N1 et
N2 des réceptions. Désormais, cinq groupes de validation s'attribuent sur la
fiche utilisateur, indépendamment du niveau : trois de réception (les anciens
N1, N2 et N3, qui gardent leurs identifiants) et deux de sortie.

La mise à jour garde à chacun exactement ce qu'il pouvait approuver. Elle lit,
sur les implications encore en place, qui approuvait une étape :

- en son nom : membre direct du groupe du palier, ou membre direct d'un niveau
  d'Exploitation qui l'implique directement — les seuls approbateurs
  qu'ajoutait l'ancien ``models/tier_review.py`` ;
- à la place : tout porteur du N2, implications comprises, sur les paliers N1
  et N2 de la réception comme de la sortie.

Chacun reçoit le groupe de chaque étape qu'il approuvait en son nom, en
réception et en sortie. Les porteurs du N2 reçoivent en outre le deuxième
contrôle de sortie, et celui de réception s'ils ne tiennent pas la validation
finale, qui approuve déjà à sa place. Les règles nouvelles — le deuxième
contrôle remplace le premier, la validation finale les deux autres, rien ne
remplace la validation finale — redonnent ainsi à chaque étape les mêmes
approbateurs, et la trace « à la place de » reste là où elle était.

Puis les implications de l'ancienne conception sont retirées, et les
définitions de sortie livrées passent aux groupes de sortie tant qu'elles
portent encore leur groupe de réception.
"""
import logging

from odoo.fields import Command

_logger = logging.getLogger(__name__)

FIRST = "wms_picking_workflow.group_n1_magasinier"
SECOND = "wms_picking_workflow.group_n2_chef_entrepot"
FINAL = "wms_picking_workflow.group_n3_resp_logistique"
SHIPPING_FIRST = "wms_picking_workflow.group_shipping_first_check"
SHIPPING_SECOND = "wms_picking_workflow.group_shipping_second_check"

# Définition de sortie livrée : le groupe de réception qu'elle portait, et le
# groupe de sortie qui le remplace.
SHIPPING_DEFINITIONS = {
    "wms_picking_workflow.tier_def_outgoing_n1": (FIRST, SHIPPING_FIRST),
    "wms_picking_workflow.tier_def_outgoing_n2": (SECOND, SHIPPING_SECOND),
}


def migrate_validation_groups(env):
    """Passer une base de la conception par niveaux aux groupes de validation.

    Rejouable : sans implication de l'ancienne conception en base, aucun
    groupe n'est donné, si bien qu'une attribution faite depuis par
    l'administrateur n'est jamais étendue.
    """
    # Les utilisateurs archivés aussi : réactivés, ils retrouvent leurs droits.
    env = env(context=dict(env.context, active_test=False))
    groups = {
        xmlid: env.ref(xmlid)
        for xmlid in (FIRST, SECOND, FINAL, SHIPPING_FIRST, SHIPPING_SECOND)
    }
    validation = env["res.groups"].union(groups.values())
    levels = env["res.groups"].search(
        [("privilege_id", "=", env.ref("wms_security.privilege_exploitation").id)]
    )
    links = {
        group: group.implied_ids & validation
        for group in levels | validation
        if group.implied_ids & validation
    }
    if links:
        # Lire qui approuvait quoi avant de défaire ce qui le disait.
        _grant_groups(groups, levels)
        for group, implied in links.items():
            group.write({"implied_ids": [Command.unlink(step.id) for step in implied]})
            _logger.info(
                "wms_picking_workflow: %s n'implique plus %s",
                group.name,
                ", ".join(implied.mapped("name")),
            )
    _switch_shipping_definitions(env, groups)


def _grant_groups(groups, levels):
    """Donner à chacun les groupes de ce qu'il approuvait (voir l'en-tête)."""

    def own_name(group):
        return group.user_ids | (group.implied_by_ids & levels).user_ids

    in_place = groups[SECOND].all_user_ids
    # Tous les ensembles sont lus avant la première écriture.
    grants = {
        groups[FIRST]: own_name(groups[FIRST]),
        groups[SECOND]: own_name(groups[SECOND]) | (in_place - own_name(groups[FINAL])),
        groups[FINAL]: own_name(groups[FINAL]),
        groups[SHIPPING_FIRST]: own_name(groups[FIRST]),
        groups[SHIPPING_SECOND]: in_place,
    }
    for group, users in grants.items():
        users.write({"group_ids": [Command.link(group.id)]})
        _logger.info(
            "wms_picking_workflow: %s utilisateur(s) reçoivent %s",
            len(users),
            group.name,
        )


def _switch_shipping_definitions(env, groups):
    """Une définition livrée passe au groupe de sortie tant qu'elle porte encore
    son groupe de réception ; un autre groupe est le choix d'un administrateur,
    et il est gardé."""
    for xmlid, (reception, shipping) in SHIPPING_DEFINITIONS.items():
        definition = env.ref(xmlid, raise_if_not_found=False)
        if not definition:
            continue  # supprimée par un administrateur
        if definition.reviewer_group_id == groups[reception]:
            definition.reviewer_group_id = groups[shipping]
        elif definition.reviewer_group_id != groups[shipping]:
            _logger.info(
                "wms_picking_workflow: %s garde le groupe %s, "
                "choisi par un administrateur",
                definition.name,
                definition.reviewer_group_id.name,
            )
