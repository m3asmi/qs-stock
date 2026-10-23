# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import SUPERUSER_ID, api

# Le domaine livré avant 20.0.2.2.0, et celui qui le remplace : les paliers ne
# valent plus que pour les sociétés logistiques 3PL (res.company.wms_3pl).
_TIERS = {
    "tier_def_incoming_n2": (
        "[('picking_type_code', '=', 'incoming')]",
        "[('picking_type_code', '=', 'incoming'), ('company_id.wms_3pl', '=', True)]",
    ),
    "tier_def_incoming_n3": (
        "[('picking_type_code', '=', 'incoming'), ('wms_n3_requis', '=', True)]",
        "[('picking_type_code', '=', 'incoming'), ('company_id.wms_3pl', '=', True), "
        "('wms_n3_requis', '=', True)]",
    ),
    "tier_def_outgoing_n2": (
        "[('picking_type_code', '=', 'outgoing')]",
        "[('picking_type_code', '=', 'outgoing'), ('company_id.wms_3pl', '=', True)]",
    ),
}


def migrate(cr, version):
    """Les données des paliers sont ``noupdate`` : la mise à niveau ne les
    réécrit pas. Un palier dont le domaine est encore celui livré passe au
    nouveau, sans société ; un palier qu'un responsable a modifié reste tel
    quel.

    Les demandes d'approbation non approuvées de ces paliers, sur un bon non
    fait d'une société qui n'est pas 3PL, sont retirées : tant qu'elles
    existent, stock_picking_tier_validation refuse la validation du bon. Son
    verrou N3, lui, reste inscrit : hors société 3PL, il n'exige plus rien
    (``_compute_wms_n3_requis``).
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    migrated = env["tier.definition"]
    for name, (old_domain, new_domain) in _TIERS.items():
        tier = env.ref(f"wms_picking_workflow.{name}", raise_if_not_found=False)
        if tier and tier.definition_domain == old_domain:
            tier.write({"company_id": False, "definition_domain": new_domain})
            migrated |= tier
    if not migrated:
        return
    reviews = env["tier.review"].search(
        [
            ("definition_id", "in", migrated.ids),
            ("model", "=", "stock.picking"),
            ("status", "in", ("waiting", "pending", "rejected")),
        ]
    )
    pickings = env["stock.picking"].browse(reviews.mapped("res_id")).exists()
    released = pickings.filtered(
        lambda picking: not picking.company_id.wms_3pl
        and picking.state not in ("done", "cancel")
    )
    reviews.filtered(lambda review: review.res_id in released.ids).unlink()
