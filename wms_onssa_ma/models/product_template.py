# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import _, api, models
from odoo.exceptions import ValidationError


class ProductTemplate(models.Model):
    """Every article imported into Odoo must carry an ONSSA category.

    Placed here rather than in ``wms_zone_constraint`` because the requirement
    can only hold once the reference data exists — before that, it would block
    every product creation with nothing to choose from.

    L'exigence porte sur les **marchandises stockables**, pas sur les articles
    de service. Une catégorie de zone sanitaire qualifie de la marchandise
    entreposée : température, compatibilité de voisinage, dérogation. Une ligne
    de facturation nommée « Entreposage (STO) » ou « Manutention (HAND) » n'est
    entreposée nulle part et n'a aucune catégorie sanitaire à porter.

    Exprimée en `required=True`, la contrainte devenait un NOT NULL de colonne
    s'appliquant à tout `product.template`. Conséquence : n'importe quel module
    créant un produit de service en données XML — sans dépendre de `wms_onssa_ma`,
    donc sans pouvoir renseigner le champ — faisait échouer la construction du
    registre dès que `wms_onssa_ma` était installé. Le module s'installait seul et
    cassait en suite complète.

    La règle métier est donc portée par une contrainte Python bornée aux
    produits stockables, ce qui la rend à la fois plus juste et plus lisible :
    le message nomme le produit fautif au lieu d'une violation NOT NULL.
    """

    _inherit = "product.template"

    @api.model_create_multi
    def create(self, vals_list):
        """Toute marchandise stockable naît avec sa catégorie ONSSA.

        L'exigence porte sur l'entrée en base — « every article imported into
        Odoo must carry an ONSSA category ». La vérifier aussi à l'écriture la
        rendrait plus stricte que le `required=True` d'origine, qui n'était
        contrôlé qu'au flush : `wms_location_engine` vide délibérément la
        catégorie d'un produit existant pour éprouver son chemin « aucune
        catégorie sanitaire », un état que la donnée réelle connaît aussi
        (article importé avant ce module, catégorie archivée). Interdire cette
        transition ferait échouer le moteur sur un cas qu'il doit justement
        savoir traiter.

        Devenir stockable est en revanche une entrée de marchandise : ``write``
        l'exige aussi pour un article créé consommable puis rendu stockable.
        """
        products = super().create(vals_list)
        products._wms_check_onssa_category()
        return products

    def write(self, vals):
        becoming_storable = (
            self.filtered(lambda product: not product.is_storable)
            if vals.get("is_storable")
            else self.browse()
        )
        result = super().write(vals)
        becoming_storable._wms_check_onssa_category()
        return result

    def _wms_check_onssa_category(self):
        missing = self.filtered(
            lambda product: product.is_storable and not product.wms_zone_category_id
        )
        if missing:
            raise ValidationError(
                _(
                    "Catégorie ONSSA obligatoire sur toute marchandise "
                    "stockable. Produits sans catégorie : %(products)s",
                    products=", ".join(missing.mapped("display_name")),
                )
            )
