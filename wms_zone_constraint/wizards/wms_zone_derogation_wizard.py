# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class WmsZoneDerogationWizard(models.TransientModel):
    """Assistant de dérogation sanitaire.

    Affiche l'avertissement explicite nommant les deux catégories en
    conflit et exige la justification avant de créer la
    ``wms.zone.derogation``. Déclenché *par l'utilisateur* à la suite d'un
    refus (menu dédié — voir views/wms_zone_derogation_views.xml) : ce
    module n'intercepte pas l'exception ORM pour ouvrir l'assistant
    automatiquement, ce qui demanderait une surcouche JS hors du budget de
    simplicité de la tâche et non couverte par les Test Requirements
    (tous au niveau Python/ORM). Voir dp-reviews/TASK-054-exec.md pour la
    discussion de ce choix.
    """

    _name = "wms.zone.derogation.wizard"
    _check_company_auto = True
    _description = "Assistant de dérogation sanitaire"

    pallet_ref = fields.Reference(
        selection=[("wms.pallet", "Palette")],
        string="Palette",
        help="Laissez vide pour une dérogation portant sur l'article "
        "seul (mouvement sans palette).",
    )
    product_id = fields.Many2one(
        comodel_name="product.product",
        string="Article",
        help="Dérivé automatiquement de la palette si celle-ci est "
        "renseignée.",
    )
    location_id = fields.Many2one(
        comodel_name="stock.location",
        check_company=True,
        string="Emplacement visé",
        required=True,
    )
    warning_message = fields.Text(
        string="Avertissement",
        compute="_compute_warning_message",
    )
    justification = fields.Text(required=True)
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self.env.company,
    )

    @api.onchange("pallet_ref")
    def _onchange_pallet_ref(self):
        if self.pallet_ref:
            self.product_id = self.pallet_ref.product_id

    @api.depends("pallet_ref", "product_id", "location_id")
    def _compute_warning_message(self):
        Move = self.env["stock.move"]
        for wiz in self:
            product = wiz.pallet_ref.product_id if wiz.pallet_ref else wiz.product_id
            if not product or not wiz.location_id:
                wiz.warning_message = False
                continue
            # Mêmes zones et même catégorie que le contrôle du mouvement : la
            # destination, sa zone et sa chambre ; la palette prime l'article.
            # Un emplacement sans catégorie d'une chambre interdite avertit
            # comme la chambre (recette client).
            product_cat = Move._wms_sanitary_category(product, wiz.pallet_ref)
            zone = Move._wms_destination_zones(wiz.location_id).filtered(
                lambda loc, cat=product_cat: cat
                and loc.wms_zone_category_id.is_incompatible_with(cat)
            )[:1]
            if not zone:
                wiz.warning_message = False
                continue
            zone_cat = zone.wms_zone_category_id
            # Règle : « la flexibilité informatique ne doit pas être
            # interprétée comme une validation réglementaire » — le message
            # nomme les deux catégories et le dit explicitement.
            wiz.warning_message = _(
                "Attention : la catégorie « %(prod_cat)s » de %(product)s est "
                "déclarée incompatible avec la catégorie « %(zone_cat)s » de "
                "%(location)s. Cette dérogation ne constitue pas une "
                "validation réglementaire — elle trace un arbitrage "
                "opérationnel exceptionnel sous votre responsabilité.",
                prod_cat=product_cat.name,
                product=product.display_name,
                zone_cat=zone_cat.name,
                location=zone.display_name,
            )

    def action_confirm(self):
        self.ensure_one()
        if not self.pallet_ref and not self.product_id:
            raise ValidationError(
                _("Choisissez une palette ou, à défaut, un article.")
            )
        vals = {
            # Une référence s'écrit "modèle,id" : un enregistrement passé tel
            # quel est stocké comme "wms.pallet(4,)" (recette client).
            "pallet_ref": (
                f"{self.pallet_ref._name},{self.pallet_ref.id}"
                if self.pallet_ref
                else False
            ),
            "product_id": False if self.pallet_ref else self.product_id.id,
            "location_id": self.location_id.id,
            "justification": self.justification,
            "company_id": self.company_id.id,
        }
        derogation = self.env["wms.zone.derogation"].create(vals)
        return {
            "type": "ir.actions.act_window",
            "res_model": "wms.zone.derogation",
            "view_mode": "form",
            "res_id": derogation.id,
            "target": "current",
        }
