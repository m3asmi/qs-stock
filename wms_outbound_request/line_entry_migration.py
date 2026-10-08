# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Du niveau au groupe de saisie pour l'ajout d'une ligne (2026-10-08).

Jusqu'ici, l'assistant « Add a Line » d'une demande de sortie s'ouvrait par
deux droits du module, l'un au niveau Coordinateur logistique, l'autre à
l'administrateur de l'inventaire, et son bouton suivait les mêmes groupes.
Désormais, un seul groupe l'ouvre, attribué sur la fiche utilisateur.

La mise à jour garde à chacun exactement son droit : le groupe va à ceux qui
tiennent l'un de ces deux groupes, implications comprises, et à personne
d'autre. Les deux anciens droits, que les données ne livrent plus, ne sont
supprimés par Odoo qu'à la fin de la mise à jour : au post-migrate, leur
présence dit que la base n'est pas encore passée au groupe. La migration les
supprime dès le groupe donné.
"""
import logging

from odoo.fields import Command

_logger = logging.getLogger(__name__)

GROUP = "wms_outbound_request.group_outbound_line_entry"
# Ceux qui pouvaient ajouter une ligne : le bouton et l'accès à l'assistant
# suivaient ces deux groupes.
FORMER_GROUPS = (
    "wms_security.group_coordinateur_logistique",
    "stock.group_stock_manager",
)
# Les droits de l'assistant qu'ils tenaient.
FORMER_ACCESS = (
    "wms_outbound_request.access_wms_outbound_line_add_coordinator",
    "wms_outbound_request.access_wms_outbound_line_add_manager",
)


def migrate_line_entry_group(env):
    """Donner le groupe de saisie à ceux qui pouvaient ajouter une ligne.

    Rejouable : sans les anciens droits en base, rien n'est donné, si bien
    qu'une attribution faite depuis par l'administrateur n'est ni défaite ni
    étendue.
    """
    # Les utilisateurs archivés aussi : réactivés, ils retrouvent leur droit.
    env = env(context=dict(env.context, active_test=False))
    former_access = env["ir.access"].union(
        access
        for xmlid in FORMER_ACCESS
        if (access := env.ref(xmlid, raise_if_not_found=False))
    )
    if not former_access:
        return
    former_groups = env["res.groups"].union(env.ref(xmlid) for xmlid in FORMER_GROUPS)
    # Une recherche lit la base, implications et archivés compris.
    users = env["res.users"].search([("all_group_ids", "in", former_groups.ids)])
    group = env.ref(GROUP)
    users.write({"group_ids": [Command.link(group.id)]})
    _logger.info(
        "wms_outbound_request: %s utilisateur(s) reçoivent %s",
        len(users),
        group.name,
    )
    former_access.unlink()
