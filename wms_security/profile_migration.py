# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Réaffectation des utilisateurs des profils retirés le 2026-10-03.

Le passage à la logique Odoo (un privilège par domaine, des niveaux emboîtés)
retire deux profils : le réceptionniste, fusionné dans l'Opérateur, et la
Direction générale, qui devient une combinaison de niveaux. Odoo supprime en
fin de mise à jour un groupe dont l'identifiant a quitté les données, et ses
utilisateurs perdent alors tout ce qu'il leur conférait. Leurs nouveaux
groupes sont donc posés avant, tant que l'ancien groupe existe encore.
"""
import logging

from odoo.fields import Command

_logger = logging.getLogger(__name__)

# Profil retiré → groupes qui le remplacent, dans l'ordre de la décision.
# Un tuple dans la liste donne des choix par ordre de préférence : le premier
# présent en base est posé. Sans wms_3pl_billing, la Direction générale garde
# la validation des tarifs par le niveau Finance.
REMOVED_PROFILES = {
    "wms_security.group_receptionniste": ("wms_security.group_cariste",),
    "wms_security.group_direction_generale": (
        "wms_security.group_responsable_logistique",
        ("wms_3pl_billing.group_dg", "wms_security.group_finance"),
        "account.group_account_manager",
    ),
}


def reassign_removed_profiles(env, removed_profiles=None):
    """Ajouter à chaque utilisateur d'un profil retiré ses groupes de remplacement.

    Un groupe de remplacement absent de la base (module non installé) est
    sauté et signalé : la migration ne doit pas échouer sur une base qui
    n'installe pas la facturation.

    :return: nombre d'affectations d'utilisateur faites
    """
    removed_profiles = removed_profiles or REMOVED_PROFILES
    assigned = 0
    for old_xmlid, new_xmlids in removed_profiles.items():
        old_group = env.ref(old_xmlid, raise_if_not_found=False)
        if not old_group:
            continue
        # all_user_ids : membres directs et ceux qui tiennent le profil par un
        # autre groupe, que la suppression priverait tout autant.
        users = old_group.with_context(active_test=False).all_user_ids
        if not users:
            continue
        new_groups = env["res.groups"]
        for choice in new_xmlids:
            choices = (choice,) if isinstance(choice, str) else choice
            new_group = next(
                (
                    group
                    for xmlid in choices
                    if (group := env.ref(xmlid, raise_if_not_found=False))
                ),
                None,
            )
            if new_group:
                new_groups |= new_group
            else:
                _logger.warning(
                    "wms_security: %s absent, non affecté aux utilisateurs de %s",
                    " / ".join(choices),
                    old_xmlid,
                )
        if new_groups:
            users.write(
                {"group_ids": [Command.link(group.id) for group in new_groups]}
            )
            assigned += len(users)
        _logger.info(
            "wms_security: %s utilisateur(s) de %s reçoivent %s",
            len(users),
            old_xmlid,
            ", ".join(new_groups.mapped("name")),
        )
    return assigned
