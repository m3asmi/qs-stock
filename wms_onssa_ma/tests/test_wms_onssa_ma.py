# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from contextlib import suppress

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged

#: Les cinq types d'agrément ONSSA nationaux. Les numéros d'agrément sont les
#: données d'un entrepôt : ceux de l'exploitant sont vérifiés par la recette du déploiement.
MASTERS = (
    "PAOA_POS_NEG",
    "PEC_CONGELES",
    "VEGETAUX_FRAIS",
    "VEGETAUX_SURGELES",
    "ALIMENTAIRE_AMBIANT",
)


# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
@tagged("at_install", "-post_install")
class TestWmsOnssa(TransactionCase):
    """Référentiel ONSSA — matrice de compatibilité et nomenclature."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Category = cls.env["wms.zone.category"]

    def _master(self, code):
        return self.Category.search([("code", "=", code)], limit=1)

    # ------------------------------------------------------------------
    # 1. Les 5 catégories maîtres (INV-010)
    # ------------------------------------------------------------------
    def test_five_master_categories_are_marked(self):
        for code in MASTERS:
            master = self._master(code)
            self.assertTrue(master, f"Catégorie maître {code} absente")
            self.assertTrue(master.onssa_master, f"{code} est un agrément principal")
            self.assertFalse(master.parent_id, "Une maître n'a pas de parent")
            self.assertFalse(
                master._wms_is_unclassified(),
                f"{code} est classée par sa case, sans numéro d'agrément",
            )

    def test_exactly_five_onssa_masters(self):
        """Cinq agréments ONSSA, ni plus ni moins.

        Le compte porte sur les catégories **marquées agrément principal**,
        non sur toutes les catégories sans parent : une base réelle contient
        des catégories héritées de `wms_zone_constraint`, qui n'ont pas de
        parent sans être pour autant des agréments.
        """
        masters = self.Category.search([
            ("parent_id", "=", False),
            ("onssa_master", "=", True),
        ])
        self.assertEqual(len(masters), 5)

    def test_unclassified_categories_are_incompatible_with_everything(self):
        """Une catégorie non classée doit tout refuser, jamais tout accepter.

        Sans parent, elle est traitée comme un agrément maître. Avec une liste
        d'incompatibilités vide, elle deviendrait un sixième agrément compatible
        avec les cinq autres — du poisson congelé en chambre ambiante, sans
        refus ni alerte. La règle veut une matrice conservatrice.
        """
        legacy = self.Category.create({"name": "Héritée", "code": "LEGACY_TEST"})
        for code in MASTERS:
            self.assertTrue(
                legacy.is_incompatible_with(self._master(code)),
                f"Une catégorie non classée doit refuser {code}",
            )
            self.assertTrue(self._master(code).is_incompatible_with(legacy))

    def test_classifying_a_legacy_category_lifts_the_isolation(self):
        legacy = self.Category.create({"name": "Héritée 2", "code": "LEGACY_TEST2"})
        legacy.parent_id = self._master("ALIMENTAIRE_AMBIANT")
        self.assertFalse(
            legacy.is_incompatible_with(self._master("ALIMENTAIRE_AMBIANT")),
            "Classée, elle suit désormais les règles de son agrément",
        )

    # ------------------------------------------------------------------
    # 2. Les 26 sous-catégories (INV-011)
    # ------------------------------------------------------------------
    def _annex(self):
        """Les catégories de l'annexe, celles des données de ce module. Une
        couche client peut ajouter les siennes sous un agrément maître (MKZ :
        stockage positif et négatif sous PAOA_POS_NEG) : elles ne font pas
        partie de l'annexe."""
        rows = self.env["ir.model.data"].search(
            [("module", "=", "wms_onssa_ma"), ("model", "=", "wms.zone.category")]
        )
        return self.Category.browse(rows.mapped("res_id"))

    def test_twenty_six_subcategories_all_attached(self):
        subs = self._annex().filtered("parent_id")
        self.assertEqual(len(subs), 26)
        for sub in subs:
            self.assertIn(
                sub.parent_id.code,
                MASTERS,
                f"{sub.code} rattachée à une catégorie qui n'est pas maître",
            )

    def test_subcategory_counts_per_master(self):
        expected = {
            "PAOA_POS_NEG": 7,
            "PEC_CONGELES": 5,
            "VEGETAUX_FRAIS": 4,
            "VEGETAUX_SURGELES": 5,
            "ALIMENTAIRE_AMBIANT": 5,
        }
        annex = self._annex()
        for code, count in expected.items():
            subs = annex & self.Category.search([("parent_id", "=", self._master(code).id)])
            self.assertEqual(len(subs), count, f"{code} attend {count} sous-catégories")

    def test_subcategory_codes_follow_the_annex(self):
        for code in ("PAOA-01", "PEC-01", "VF-01", "VS-01", "AMB-05"):
            self.assertTrue(
                self.Category.search([("code", "=", code)], limit=1),
                f"Sous-catégorie {code} absente de l'annexe chargée",
            )

    # ------------------------------------------------------------------
    # 3. Matrice de compatibilité, symétrique (INV-012)
    # ------------------------------------------------------------------
    def test_masters_are_mutually_incompatible(self):
        """La matrice de compatibilité n'accorde qu'un seul ✅ par famille.

        Elle est « volontairement conservatrice » : aucune famille ne partage
        de chambre avec une autre, même à température compatible.
        """
        codes = list(MASTERS)
        for i, left in enumerate(codes):
            for right in codes[i + 1:]:
                a, b = self._master(left), self._master(right)
                self.assertTrue(
                    a.is_incompatible_with(b),
                    f"{left} et {right} devraient être incompatibles",
                )
                self.assertTrue(
                    b.is_incompatible_with(a),
                    "L'incompatibilité doit être symétrique",
                )

    def test_a_master_is_compatible_with_itself(self):
        paoa = self._master("PAOA_POS_NEG")
        self.assertFalse(
            paoa.is_incompatible_with(paoa),
            "Une catégorie n'est jamais incompatible avec elle-même — "
            "sinon la matrice devient un refus généralisé",
        )

    def test_incompatibility_escalates_from_subcategory_to_master(self):
        """Un article porte une sous-catégorie ; la règle vit au niveau maître."""
        poisson = self.Category.search([("code", "=", "PEC-01")], limit=1)
        fruits = self.Category.search([("code", "=", "VF-01")], limit=1)
        self.assertTrue(poisson and fruits)
        self.assertTrue(
            poisson.is_incompatible_with(fruits),
            "PEC-01 et VF-01 relèvent de deux agréments distincts",
        )
        self.assertTrue(fruits.is_incompatible_with(poisson))

    def test_subcategories_of_the_same_master_are_compatible(self):
        a = self.Category.search([("code", "=", "AMB-01")], limit=1)
        b = self.Category.search([("code", "=", "AMB-02")], limit=1)
        self.assertFalse(
            a.is_incompatible_with(b),
            "Deux sous-catégories d'un même agrément partagent la même chambre",
        )

    def test_a_fine_grained_incompatibility_is_honoured(self):
        """Une règle déclarée sur les sous-catégories doit s'appliquer.

        L'escalade au maître ne doit pas la neutraliser : le champ est éditable
        sur les 26 sous-catégories, et un contrôle réputé actif qui ne l'est pas
        est pire qu'un contrôle absent.
        """
        a = self.Category.search([("code", "=", "AMB-01")], limit=1)
        b = self.Category.search([("code", "=", "AMB-02")], limit=1)
        a.incompatible_category_ids = [(4, b.id)]
        self.assertTrue(a.is_incompatible_with(b))
        self.assertTrue(b.is_incompatible_with(a), "Et symétriquement")

    def test_opposite_temperature_regimes_conflict_under_one_approval(self):
        """Les sept sous-catégories PAOA partagent un agrément, pas une chambre.

        Fromages en positif et viandes congelées en négatif relèvent du même
        agrément : escalader au maître seul les déclarait compatibles, ce qui
        autorisait un fromage en chambre négative.
        """
        positive = self.Category.create({
            "name": "Fromages", "code": "TEST_POS",
            "parent_id": self._master("PAOA_POS_NEG").id,
            "temperature_regime": "positive",
        })
        negative = self.Category.create({
            "name": "Viandes congelées", "code": "TEST_NEG",
            "parent_id": self._master("PAOA_POS_NEG").id,
            "temperature_regime": "negative",
        })
        self.assertTrue(positive.is_incompatible_with(negative))
        self.assertTrue(negative.is_incompatible_with(positive))

    def test_both_regime_accommodates_positive_and_negative(self):
        flexible = self.Category.create({
            "name": "Polyvalent", "code": "TEST_BOTH",
            "parent_id": self._master("PAOA_POS_NEG").id,
            "temperature_regime": "both",
        })
        positive = self.Category.create({
            "name": "Frais", "code": "TEST_POS2",
            "parent_id": self._master("PAOA_POS_NEG").id,
            "temperature_regime": "positive",
        })
        self.assertFalse(flexible.is_incompatible_with(positive))

    def test_ambient_never_shares_a_controlled_chamber(self):
        ambient = self.Category.create({
            "name": "Épicerie", "code": "TEST_AMB",
            "parent_id": self._master("PAOA_POS_NEG").id,
            "temperature_regime": "ambient",
        })
        flexible = self.Category.create({
            "name": "Polyvalent 2", "code": "TEST_BOTH2",
            "parent_id": self._master("PAOA_POS_NEG").id,
            "temperature_regime": "both",
        })
        self.assertTrue(ambient.is_incompatible_with(flexible))

    def test_missing_temperature_is_not_a_conflict(self):
        """Une donnée absente n'est pas un refus à elle seule."""
        unknown = self.Category.create({
            "name": "Sans régime", "code": "TEST_NONE",
            "parent_id": self._master("PAOA_POS_NEG").id,
        })
        sibling = self.Category.search([("code", "=", "PAOA-01")], limit=1)
        self.assertFalse(unknown.is_incompatible_with(sibling))

    # ------------------------------------------------------------------
    # 4. Catégorie obligatoire sur l'article (INV-013, FLOW-007)
    # ------------------------------------------------------------------
    def test_product_requires_a_category(self):
        with self.assertRaises(Exception):
            with self.env.cr.savepoint():
                self.env["product.template"].create(
                    {"name": "Article sans catégorie", "is_storable": True}
                )

    def test_product_with_category_is_accepted(self):
        product = self.env["product.template"].create({
            "name": "Sardine congelée",
            "is_storable": True,
            "wms_zone_category_id": self.Category.search(
                [("code", "=", "PEC-01")], limit=1
            ).id,
        })
        self.assertTrue(product.exists())

    # ------------------------------------------------------------------
    # Régressions et cas limites
    # ------------------------------------------------------------------
    def test_no_article_is_left_without_a_category(self):
        """Compte les orphelins **après avoir créé des articles**.

        La version précédente comptait dans une base qui n'en contient aucun :
        elle passait à vide et aurait été verte même sans le module. Ici on
        crée d'abord, ce qui rend le zéro significatif.

        Sans données de démonstration, aucun article stockable des données ne
        manque de catégorie : le test tente donc aussi d'en créer un sans
        catégorie. Refusé, il n'existe pas ; si le refus disparaissait, il
        serait créé et compté comme orphelin.
        """
        created = self.env["product.template"].create({
            "name": "Article de contrôle",
            "is_storable": True,
            "wms_zone_category_id": self._master("ALIMENTAIRE_AMBIANT").id,
        })
        unrefused = self.env["product.template"]
        with suppress(ValidationError), self.env.cr.savepoint():
            unrefused = self.env["product.template"].create(
                {"name": "Article de contrôle sans catégorie", "is_storable": True}
            )
        # Le périmètre : les articles du test et ceux des données de wms et de
        # mkz. Un décompte global dépendrait des autres modules installés :
        # avec l10n_ma, leurs articles n'ont pas à porter de catégorie ONSSA.
        data = self.env["ir.model.data"].search([
            ("model", "in", ("product.template", "product.product")),
            "|", ("module", "=like", "wms\\_%"), ("module", "=like", "mkz\\_%"),
        ])
        scope = (
            created
            | unrefused
            | self.env["product.template"].browse(
                data.filtered(lambda row: row.model == "product.template").mapped("res_id")
            )
            | self.env["product.product"].browse(
                data.filtered(lambda row: row.model == "product.product").mapped("res_id")
            ).product_tmpl_id
        ).with_context(active_test=False).exists()
        self.assertIn(created, scope, "Le décompte doit porter sur une population non vide")
        # La règle du module ne vise que la marchandise stockable : les services
        # de facturation de wms_3pl_billing n'ont pas d'agrément.
        orphans = scope.filtered(
            lambda template: template.is_storable and not template.wms_zone_category_id
        )
        self.assertFalse(
            orphans, f"Aucun article ne doit rester sans catégorie : {orphans.mapped('name')}"
        )

    def test_required_fields_are_enforced_by_the_database(self):
        """Vérifie la contrainte en base, pas sa déclaration.

        Un champ `required` dont la colonne reste nullable est exactement le
        défaut qu'Odoo signale par « Missing not-null constraint » puis oublie :
        le modèle annonce une garantie que PostgreSQL n'applique pas. Le cas se
        produit dès qu'une valeur nulle subsiste au moment de la passe de
        schéma, donc sur toute base migrée — c'est pourquoi la reprise est un
        pre_init_hook et non un post_init_hook.
        """
        # `product_template.wms_zone_category_id` ne figure plus ici : le champ
        # n'est plus *declare* obligatoire, donc l'ecart que ce test traque —
        # une declaration que PostgreSQL n'applique pas — ne peut plus exister
        # pour lui. Un NOT NULL de colonne s'appliquait a tout produit, services
        # de facturation compris, et faisait echouer la construction du registre
        # des qu'un module creait un produit de service en donnees XML. La regle
        # de categorie est desormais portee a la creation, pour les seules
        # marchandises stockables, et couverte par
        # `test_storable_product_requires_a_category` /
        # `test_service_product_needs_no_category`.
        for table, column in (("wms_zone_category", "code"),):
            self.env.cr.execute(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_name = %s AND column_name = %s",
                (table, column),
            )
            row = self.env.cr.fetchone()
            self.assertEqual(
                row and row[0], "NO",
                f"{table}.{column} est déclarée obligatoire mais reste nullable "
                "en base",
            )

    def test_code_is_unique(self):
        with self.assertRaises(Exception):
            with self.env.cr.savepoint():
                self.Category.create({"name": "Doublon", "code": "PEC_CONGELES"})

    def test_temperature_regime_is_set_on_every_master(self):
        for code in MASTERS:
            self.assertTrue(
                self._master(code).temperature_regime,
                f"{code} sans régime de température — le moteur d'emplacement "
                "en dépend",
            )

    def test_archived_subcategory_keeps_its_parent(self):
        sub = self.Category.search([("code", "=", "AMB-05")], limit=1)
        sub.active = False
        self.assertTrue(sub.parent_id, "L'archivage ne casse pas le rattachement")

    # ------------------------------------------------------------------
    # 5. Portée de l'obligation de catégorie : stockable seulement
    # ------------------------------------------------------------------
    def test_storable_product_requires_a_category(self):
        """Une marchandise stockable sans catégorie est refusée, par create
        comme par l'écran de l'article.

        Lots activés, comme dans un entrepôt qui suit ses lots, l'écran ne
        montre plus la bascule « stockable » mais le choix du suivi
        (store_by), qui rend l'article stockable par son inverse : c'est ce
        chemin que l'écran prend ici. La bascule seule envoie is_storable à
        create, le chemin du premier bloc.
        """
        with self.assertRaises(ValidationError):
            with self.env.cr.savepoint():
                self.env["product.template"].create(
                    {"name": "Marchandise sans categorie", "is_storable": True}
                )
        self.env.user.group_ids = [
            Command.link(self.env.ref("stock.group_production_lot").id)
        ]
        form = Form(self.env["product.template"])
        form.name = "Marchandise sans categorie, par l'ecran"
        # La fiche exige la référence interne en société 3PL (wms_security,
        # CDC v3 §12.1) : la catégorie seule doit manquer.
        form.default_code = "ONSSA-SANS-CATEGORIE"
        form.store_by = "quantity"
        with self.assertRaises(ValidationError):
            with self.env.cr.savepoint():
                form.save()

    def test_service_product_needs_no_category(self):
        """Un article de service n'est entrepose nulle part.

        Une categorie de zone sanitaire qualifie de la marchandise : sa
        temperature, son voisinage, sa derogation. Une ligne de facturation
        comme « Entreposage (STO) » n'en a aucune a porter.

        Exprimee en `required=True`, l'obligation devenait un NOT NULL de
        colonne : tout module creant un produit de service en donnees XML,
        sans dependre de wms_onssa_ma donc sans pouvoir renseigner le champ,
        faisait echouer la construction du registre des que wms_onssa_ma etait
        installe — il s'installait seul et cassait en suite complete.
        """
        service = self.env["product.template"].create(
            {"name": "Entreposage (STO) QA", "type": "service"}
        )
        self.assertFalse(service.is_storable)
        self.assertFalse(service.wms_zone_category_id)
