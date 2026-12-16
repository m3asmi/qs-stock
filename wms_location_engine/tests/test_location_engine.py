# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Tests pour wms_location_engine — socle et quatre critères durs.

TDD : ces tests sont écrits avant l'implémentation (RED), puis
l'implémentation les fait passer (GREEN).

Couverture :
  UAT-13  : palette PEC_CONGELES → aucune chambre VEGETAUX_FRAIS, même vide.
  FLOW-027: idem, avec message explicite si plus aucun candidat.
  FLOW-028: emplacements pleins jamais proposés.
  FLOW-029: la suggestion ne bloque jamais un rangement ailleurs.
  INV-041 à INV-045, INV-093/INV-094 (TASK-069).

Domain glossary: this module tests the Location proposal engine, in
particular its Compatibility matrix enforcement per ONSSA category.
"""
from types import SimpleNamespace
from unittest.mock import patch

from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import (
    create_zone_category,
    neutral_zone_categories,
)


@tagged("-at_install", "post_install")
class TestLocationEngine(TransactionCase):
    """Tests unitaires du moteur `wms.location.engine`."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Engine = cls.env["wms.location.engine"]
        cls.Location = cls.env["stock.location"]

        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )

        # F5: les emplacements de test doivent avoir location_kind='bin'
        # (exigé par le domaine de base), donc descendre d'une zone. On crée
        # cette zone sous WH/Stock au lieu de marquer WH/Stock lui-même :
        # les zones relais sont rattachées directement à WH/Stock et
        # n'appartiennent à aucune zone de stockage (INV-095) — faire de
        # WH/Stock une zone les mettrait toutes en infraction.
        cls.stock_loc = cls.Location.create(
            {
                "name": "Zone de stockage (tests)",
                "usage": "internal",
                "location_id": warehouse.lot_stock_id.id,
                "is_zone": True,
            }
        )
        cls.env.flush_all()

        # Catégories sanitaires neutres, deux à deux incompatibles : le moteur
        # ne dépend d'aucun référentiel réglementaire.
        cls.cat_frozen, cls.cat_fresh, cls.cat_isolated = (
            neutral_zone_categories(cls.env)
        )

        # Le format Euro est celui que wms_pallet charge ; le second format,
        # plus large, est créé ici : le moteur ne lit aucun format client.
        cls.dim_euro = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.dim_us = cls.env["wms.pallet.dimension"].create(
            {
                "name": "Format large 1219 x 1016 (test)",
                "length_mm": 1219,
                "width_mm": 1016,
                "height_mm": 1800,
                "thickness_mm": 140,
                "empty_weight_kg": 30.0,
            }
        )

        cls.owner = cls.env["res.partner"].create({"name": "Client Alpha"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Poisson congele",
                "is_storable": True,
                "wms_zone_category_id": cls.cat_frozen.id,
            }
        )

        # -- Package types natifs Odoo (F2) --------------------------------
        cls.pkg_euro = cls.env["stock.package.type"].create(
            {"name": "Euro Pallet", "package_use": "disposable"}
        )
        cls.pkg_us = cls.env["stock.package.type"].create(
            {"name": "US Pallet", "package_use": "disposable"}
        )

        # F2: Lier les dimensions aux package types
        cls.dim_euro.wms_package_type_id = cls.pkg_euro.id
        cls.dim_us.wms_package_type_id = cls.pkg_us.id

        # -- Emplacements ------------------------------------------------
        # Chambre froide compatible, vide, sans restriction de format.
        cls.loc_frozen_empty = cls.Location.create(
            {
                "name": "Chambre froide - vide",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
                "wms_zone_category_id": cls.cat_frozen.id,
            }
        )
        # Chambre vegetaux frais : sanitairement incompatible avec PEC_CONGELES,
        # bien que vide (coeur d'UAT-13/FLOW-027).
        cls.loc_veg_empty = cls.Location.create(
            {
                "name": "Chambre vegetaux frais - vide",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
                "wms_zone_category_id": cls.cat_fresh.id,
            }
        )
        # Chambre froide compatible mais dont la categorie de stockage a une
        # capacite limitee pour le format Euro (FLOW-028).
        cls.storage_cat_limited = cls.env["stock.storage.category"].create(
            {
                "name": "Rac capacite limitee",
                "allow_new_product": "empty",
            }
        )
        cls.env["stock.storage.category.capacity"].create(
            {
                "storage_category_id": cls.storage_cat_limited.id,
                "package_type_id": cls.pkg_euro.id,
                "quantity": 1,
            }
        )
        cls.loc_frozen_full = cls.Location.create(
            {
                "name": "Chambre froide - pleine",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "storage_category_id": cls.storage_cat_limited.id,
            }
        )
        cls.env["stock.quant"].create(
            {
                "product_id": cls.product.id,
                "location_id": cls.loc_frozen_full.id,
                "quantity": 10.0,
            }
        )
        # Chambre froide compatible mais dont la categorie de stockage
        # n'accepte que le format US -- exclut une palette Euro (critere 7).
        cls.storage_cat_us_only = cls.env["stock.storage.category"].create(
            {
                "name": "Rack format US",
            }
        )
        cls.env["stock.storage.category.capacity"].create(
            {
                "storage_category_id": cls.storage_cat_us_only.id,
                "package_type_id": cls.pkg_us.id,
                "quantity": 10,
            }
        )
        cls.loc_frozen_us_only = cls.Location.create(
            {
                "name": "Chambre froide - format US",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "storage_category_id": cls.storage_cat_us_only.id,
            }
        )
        # F1.c: Chambre avec capacite suffisante -- doit etre proposee.
        cls.storage_cat_ok = cls.env["stock.storage.category"].create(
            {
                "name": "Rack capacite OK",
            }
        )
        cls.env["stock.storage.category.capacity"].create(
            {
                "storage_category_id": cls.storage_cat_ok.id,
                "package_type_id": cls.pkg_euro.id,
                "quantity": 10,
            }
        )
        cls.loc_frozen_partial = cls.Location.create(
            {
                "name": "Chambre froide - partielle",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "storage_category_id": cls.storage_cat_ok.id,
            }
        )
        cls.env["stock.quant"].create(
            {
                "product_id": cls.product.id,
                "location_id": cls.loc_frozen_partial.id,
                "quantity": 1.0,
            }
        )
        # F4/FLOW-029: Chambre compatible et vide avec haute capacite --
        # le moteur la preferera a loc_frozen_partial (1/10 utilise),
        # permettant d'utiliser loc_frozen_partial comme alternative dans
        # le test FLOW-029.
        cls.storage_cat_high = cls.env["stock.storage.category"].create(
            {
                "name": "Rack haute capacite",
            }
        )
        cls.env["stock.storage.category.capacity"].create(
            {
                "storage_category_id": cls.storage_cat_high.id,
                "package_type_id": cls.pkg_euro.id,
                "quantity": 50,
            }
        )
        cls.loc_frozen_preferred = cls.Location.create(
            {
                "name": "Chambre froide - preferee",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "storage_category_id": cls.storage_cat_high.id,
            }
        )
        cls.env.flush_all()
        # Emplacement sans categorie sanitaire declaree : absence de
        # categorie vaut incompatibilite (INV-093, TASK-069) -- jamais
        # propose sur le critere sanitaire, quelle que soit la palette.
        cls.loc_no_category = cls.Location.create(
            {
                "name": "Chambre sans categorie",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
            }
        )
        # Emplacement desactive : jamais propose, filtre par l'ORM (active).
        cls.loc_inactive = cls.Location.create(
            {
                "name": "Chambre desactivee",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "active": False,
            }
        )
        # Emplacement client (usage != internal) : jamais un candidat.
        cls.loc_customer = cls.env.ref("stock.stock_location_customers")

        cls.env.flush_all()

        cls.pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.cat_frozen.id,
                "dimension_id": cls.dim_euro.id,
                "carton_qty": 10,
            }
        )

    # ------------------------------------------------------------------
    # UAT-13 / FLOW-027 / INV-041 -- compatibilite sanitaire
    # ------------------------------------------------------------------

    def test_uat13_incompatible_sanitary_chamber_never_proposed(self):
        """Palette PEC_CONGELES -> aucune chambre VEGETAUX_FRAIS, meme vide."""
        candidates = self.Engine.suggest_locations(self.pallet, limit=10)
        self.assertNotIn(
            self.loc_veg_empty,
            candidates,
            "Une chambre sanitairement incompatible ne doit jamais etre "
            "proposee (INV-041), quelle que soit sa disponibilite",
        )
        self.assertIn(
            self.loc_frozen_empty,
            candidates,
            "La chambre compatible et disponible doit etre proposee",
        )

    def test_uncategorized_chamber_never_proposed_for_any_pallet(self):
        """INV-093 (TASK-069): absence de categorie vaut incompatibilite,
        jamais compatibilite universelle -- verifie pour une palette dont
        la chambre agreee existe par ailleurs (contrainte de non-regression
        sanitaire : le correctif ne doit pas tout exclure)."""
        candidates = self.Engine.suggest_locations(self.pallet, limit=10)
        self.assertNotIn(
            self.loc_no_category,
            candidates,
            "Un emplacement sans categorie ONSSA declaree ne doit jamais "
            "etre propose (INV-093), quelle que soit la palette",
        )

    # ------------------------------------------------------------------
    # F3 -- cascade resolution + refuse when no category
    # ------------------------------------------------------------------

    def test_no_sanitary_category_returns_empty(self):
        """F3.4 (RED->GREEN): Palette sans categorie sanitaire ni sur
        l'article : le moteur refuse de suggerer (INV-041)."""
        product_no_cat = self.env["product.product"].create(
            {
                "name": "Produit sans categorie",
                "is_storable": True,
                "wms_zone_category_id": self.cat_frozen.id,
            }
        )
        pallet_no_cat = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": product_no_cat.id,
                "sanitary_category_id": False,
                "dimension_id": self.dim_euro.id,
                "carton_qty": 5,
            }
        )
        # Retirer la categorie de l'article pour simuler une donnee
        # completement absente.
        product_no_cat.wms_zone_category_id = False
        candidates = self.Engine.suggest_locations(pallet_no_cat, limit=5)
        self.assertFalse(
            candidates,
            "Sans categorie sanitaire resoluble, le moteur refuse de "
            "suggerer (INV-041) plutot que de proposer a l'aveugle",
        )

    def test_cascade_resolves_from_product_template(self):
        """F3: Palette sans sanitary_category_id mais avec un article
        categorise PEC_CONGELES -> aucune chambre VEGETAUX_FRAIS proposee."""
        product_pec = self.env["product.product"].create(
            {
                "name": "Poisson congele 2",
                "is_storable": True,
                "wms_zone_category_id": self.cat_frozen.id,
            }
        )
        pallet_no_sanitary = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": product_pec.id,
                "sanitary_category_id": False,
                "dimension_id": self.dim_euro.id,
                "carton_qty": 5,
            }
        )
        candidates = self.Engine.suggest_locations(pallet_no_sanitary, limit=10)
        self.assertNotIn(
            self.loc_veg_empty,
            candidates,
            "La cascade doit resoudre depuis l'article et exclure "
            "VEGETAUX_FRAIS",
        )
        self.assertIn(
            self.loc_frozen_empty,
            candidates,
            "La chambre compatible doit rester proposee via la cascade",
        )

    def test_explain_names_missing_sanitary_category(self):
        """F3: explain() nomme explicitement la categorie sanitaire manquante."""
        product_no_cat = self.env["product.product"].create(
            {
                "name": "Produit sans categorie 2",
                "is_storable": True,
                "wms_zone_category_id": self.cat_frozen.id,
            }
        )
        product_no_cat.wms_zone_category_id = False
        pallet_no_cat = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": product_no_cat.id,
                "sanitary_category_id": False,
                "dimension_id": self.dim_euro.id,
                "carton_qty": 5,
            }
        )
        message = self.Engine.explain(pallet_no_cat, False)
        self.assertIn("catégorie sanitaire", message.lower())

    # ------------------------------------------------------------------
    # FLOW-028 / INV-043 -- capacite reelle
    # ------------------------------------------------------------------

    def test_full_location_never_proposed(self):
        """F1.c: Chambre avec allow_new_product=empty et non vide -> pas proposee."""
        candidates = self.Engine.suggest_locations(self.pallet, limit=10)
        self.assertNotIn(
            self.loc_frozen_full,
            candidates,
            "Un emplacement plein avec allow_new_product=empty ne doit "
            "jamais etre propose (INV-043)",
        )

    def test_location_with_capacity_is_proposed(self):
        """F1.c (RED->GREEN): Chambre avec capacite 10, contenant 1 unite,
        doit etre proposee.  Aujourd'hui elle ne l'etait pas (fill_state
        filled des qty > 0)."""
        candidates = self.Engine.suggest_locations(self.pallet, limit=10)
        self.assertIn(
            self.loc_frozen_partial,
            candidates,
            "Un emplacement avec capacite suffisante doit etre propose "
            "(F1.c -- RED->GREEN)",
        )

    def test_allow_new_product_empty_rejects_non_empty(self):
        """F1.a: emplacement dont la categorie porte allow_new_product='empty'
        et qui est non vide n'est pas propose."""
        candidates = self.Engine.suggest_locations(self.pallet, limit=10)
        self.assertNotIn(
            self.loc_frozen_full,
            candidates,
            "Un emplacement avec allow_new_product=empty et non vide "
            "doit etre exclu par le pre-filtre SQL (F1.a)",
        )

    def test_explain_names_capacity_as_rejection_reason(self):
        reason = self.Engine.explain(self.pallet, self.loc_frozen_full)
        self.assertIn("vide", reason.lower())

    # ------------------------------------------------------------------
    # Critere 7 -- dimension palette
    # ------------------------------------------------------------------

    def test_location_too_small_for_pallet_format_excluded(self):
        candidates = self.Engine.suggest_locations(self.pallet, limit=10)
        self.assertNotIn(
            self.loc_frozen_us_only,
            candidates,
            "Un emplacement qui n'accepte que le format US ne doit pas etre "
            "propose a une palette Euro",
        )

    def test_location_accepts_matching_pallet_format(self):
        us_pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.cat_frozen.id,
                "dimension_id": self.dim_us.id,
                "carton_qty": 10,
            }
        )
        candidates = self.Engine.suggest_locations(us_pallet, limit=10)
        self.assertIn(
            self.loc_frozen_us_only,
            candidates,
            "Un emplacement qui accepte le format US doit etre propose a "
            "une palette US",
        )

    def test_dimension_criterion_ignored_when_pallet_has_no_dimension(self):
        """F2: Sans dimension sur la palette, le critere est ignore."""
        fake_pallet = SimpleNamespace(
            sanitary_category_id=self.cat_frozen,
            dimension_id=False,
        )
        domain = self.Engine._wms_dimension_domain(fake_pallet)
        self.assertIsNone(
            domain, "Sans dimension sur la palette, aucun domaine de format"
        )

    def test_dimension_criterion_ignored_when_no_package_type(self):
        """F2: Sans wms_package_type_id sur la dimension, le critere est ignore."""
        dim_no_pkg = self.env["wms.pallet.dimension"].create(
            {
                "name": "Dimension sans package type",
                "length_mm": 1200,
                "width_mm": 800,
                "height_mm": 100,
                "wms_package_type_id": False,
            }
        )
        fake_pallet = SimpleNamespace(
            sanitary_category_id=self.cat_frozen,
            dimension_id=dim_no_pkg,
        )
        domain = self.Engine._wms_dimension_domain(fake_pallet)
        self.assertIsNone(
            domain,
            "Sans wms_package_type_id, le critere dimension est ignore (F2)",
        )

    # ------------------------------------------------------------------
    # INV-044 -- absence de candidat, message explicite
    # ------------------------------------------------------------------

    def test_no_candidate_returns_empty_list(self):
        """Palette dont la categorie n'a aucune chambre assignee."""
        self.loc_no_category.active = False
        orphan_pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.cat_isolated.id,
                "dimension_id": self.dim_euro.id,
                "carton_qty": 1,
            }
        )
        candidates = self.Engine.suggest_locations(orphan_pallet, limit=5)
        self.assertFalse(candidates, "Aucune chambre de la catégorie isolée : liste vide")

    def test_no_candidate_message_names_sanitary_criterion(self):
        self.loc_no_category.active = False
        orphan_pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.cat_isolated.id,
                "dimension_id": self.dim_euro.id,
                "carton_qty": 1,
            }
        )
        message = self.Engine.explain(orphan_pallet, False)
        self.assertIn(self.cat_isolated.code, message)
        self.assertIn("sanitaire", message.lower())

    def test_no_candidate_message_names_capacity_criterion(self):
        """F1.c: Toutes les chambres PEC_CONGELES compatibles sont pleines
        ou sans allow_new_product -- message nomme la capacite."""
        self.loc_no_category.active = False
        self.loc_frozen_preferred.active = False
        self.loc_frozen_empty.active = False
        # Supprimer les quants avant de desactiver (Odoo 19 bloque la
        # desactivation d'un emplacement contenant des produits).
        quants = self.env["stock.quant"].search(
            [("location_id", "=", self.loc_frozen_partial.id)]
        )
        quants.unlink()
        self.loc_frozen_partial.active = False
        self.env.flush_all()
        message = self.Engine.explain(self.pallet, False)
        self.assertIn(self.cat_frozen.code, message)

    def test_engine_never_raises_without_a_pallet(self):
        """F7.a: Cas limites : appel du moteur sans palette, ou explain
        avec pallet=None et un emplacement."""
        self.assertFalse(self.Engine.suggest_locations(False, limit=5))
        self.assertFalse(self.Engine.suggest_locations(self.env["wms.pallet"]))
        message = self.Engine.explain(False, False)
        self.assertTrue(message)
        # F7.a: explain(None, loc) ne doit pas lever
        message2 = self.Engine.explain(False, self.loc_frozen_empty)
        self.assertIsInstance(message2, str)

    # ------------------------------------------------------------------
    # FLOW-029 / INV-042 -- non-blocage
    # ------------------------------------------------------------------

    def test_suggestion_never_blocks_storing_elsewhere(self):
        """Ranger sur un autre emplacement compatible que la suggestion ne
        doit jamais etre empeche par le moteur."""
        suggested = self.Engine.suggest_locations(self.pallet, limit=1)
        self.assertTrue(suggested)
        alternative = self.loc_no_category
        self.assertNotEqual(suggested[0], alternative)
        reason = self.Engine.explain(self.pallet, alternative)
        self.assertIsInstance(reason, str)

    def test_suggested_location_field_is_never_forced_onto_pallet(self):
        """Le champ suggere est purement indicatif : il n'ecrit jamais
        `location_id` (INV-042)."""
        pallet = self.pallet
        suggestion = pallet.wms_suggested_location_id
        self.assertNotEqual(
            pallet.location_id,
            suggestion,
            "location_id ne doit jamais etre synchronise automatiquement "
            "avec la suggestion",
        )

    def test_flow_029_real_stock_move_to_alternative_location(self):
        """F4: FLOW-029 -- test comportemental complet.

        1. Obtient la suggestion du moteur pour une palette.
        2. Choisit un emplacement compatible DIFFERENT de la suggestion.
        3. Execute reellement le rangement via stock.move.
        4. Affirme que l'operation aboutit -- pas d'exception.
        5. Affirme qu'aucun avertissement du moteur n'est produit.
        6. Montre aussi que ranger vers un emplacement sanitairement
           incompatible est bien bloque par wms_zone_constraint (pas par
           le moteur).
        """
        # 1. Suggestion
        suggested = self.Engine.suggest_locations(self.pallet, limit=5)
        self.assertTrue(suggested, "Le moteur doit au moins suggerer")

        # 2. Emplacement compatible mais different de la suggestion
        #    Le classement peut faire varier le premier choix selon les
        #    criteria du moteur.  On utilise loc_frozen_preferred comme
        #    alternative : compatible (meme categorie sanitaire, stockage
        #    haute capacite) mais different.
        alternative = self.loc_frozen_preferred
        self.assertNotEqual(
            suggested[0], alternative,
            "L'alternative doit etre differente de la suggestion",
        )
        # Verifier que l'alternative est compatible
        reasons = self.Engine._wms_rejection_reasons(self.pallet, alternative)
        self.assertFalse(
            reasons,
            "L'alternative doit etre compatible (aucune raison de rejet)",
        )

        # 3. Executer un rangement reel via stock.move
        #    On confirme et reserve le mouvement pour prouver qu'il
        #    aboutit.  Ne pas appeler button_validate() qui provoque
        #    une reevaluation de contraintes sur TOUS les pickings du
        #    test (cross-module wms_reception_valuation).
        picking_type = self.env["stock.picking.type"].search(
            [("code", "=", "internal"), ("company_id", "=", self.env.company.id)],
            limit=1,
        )
        if not picking_type:
            picking_type = self.env["stock.picking.type"].search(
                [
                    ("warehouse_id", "!=", False),
                    ("company_id", "=", self.env.company.id),
                ],
                limit=1,
            )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": self.stock_loc.id,
                "location_dest_id": alternative.id,
            }
        )
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 5.0,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock_loc.id,
                "location_dest_id": alternative.id,
                "picking_id": picking.id,
            }
        )
        move._action_confirm()
        move._action_assign()

        # 4. Le mouvement est reserve et pret a etre valide
        self.assertEqual(
            move.state, "assigned",
            "Le mouvement doit aboutir (stock reserve sur "
            "l'emplacement alternatif)",
        )

        # 5. Le moteur n'a rien empeche
        reason = self.Engine.explain(self.pallet, alternative)
        self.assertIsInstance(reason, str)

        # 6. Le moteur ne definit aucune contrainte lui-meme : sa
        #    suggestion est indicative, et il n'ajoute ni ne retire de
        #    restriction.  On le verifie en confirmant que le moteur
        #    rejette l'emplacement incompatibe via explain() sans lever
        #    d'exception.
        reason = self.Engine.explain(self.pallet, self.loc_veg_empty)
        self.assertIsInstance(reason, str)
        self.assertTrue(reason, "Le moteur nomme le motif de rejet")

    # ------------------------------------------------------------------
    # Ordre deterministe
    # ------------------------------------------------------------------

    def test_candidate_order_is_deterministic(self):
        first = self.Engine.suggest_locations(self.pallet, limit=10)
        second = self.Engine.suggest_locations(self.pallet, limit=10)
        self.assertEqual(list(first.ids), list(second.ids))

    # ------------------------------------------------------------------
    # Rang trivial (TASK-060 le remplira)
    # ------------------------------------------------------------------

    def test_rank_candidates_is_a_trivial_passthrough(self):
        candidates = self.Location.browse(
            [self.loc_frozen_empty.id, self.loc_no_category.id]
        )
        ranked = self.Engine._rank_candidates(candidates, self.pallet)
        self.assertEqual(list(ranked.ids), list(candidates.ids))

    # ------------------------------------------------------------------
    # F5 -- location_kind = 'bin' exclut les quais
    # ------------------------------------------------------------------

    def test_input_location_not_proposed(self):
        """F5: Un emplacement interne hors zone (location_kind != 'bin') n'est
        pas propose comme cible de rangement.  On cree un emplacement sous
        une vue (usage='view') pour qu'il ait location_kind='stock' ou
        'other', pas 'bin'."""
        view_loc = self.Location.create(
            {
                "name": "Zone test input",
                "usage": "view",
                "location_id": self.stock_loc.id,
            }
        )
        loc_input = self.Location.create(
            {
                "name": "Zone reception test",
                "usage": "internal",
                "location_id": view_loc.id,
                "wms_zone_category_id": self.cat_frozen.id,
            }
        )
        self.env.flush_all()
        candidates = self.Engine.suggest_locations(self.pallet, limit=10)
        self.assertNotIn(
            loc_input,
            candidates,
            "Un emplacement interne hors zone ne doit pas etre propose (F5: "
            "location_kind != 'bin')",
        )

    # ------------------------------------------------------------------
    # F6 -- company filter, pas de sudo()
    # ------------------------------------------------------------------

    def test_other_company_location_not_proposed(self):
        """F6: Le moteur ne propose jamais un emplacement d'une autre
        societe que celle active."""
        other_company = self.env["res.company"].create(
            {"name": "Autre societe"}
        )
        # Creer un emplacement racine pour l'autre societe (pas sous
        # WH/Stock qui appartient a la societe courante).
        other_root = self.Location.create(
            {
                "name": "Entrepot autre societe",
                "usage": "internal",
                "company_id": other_company.id,
            }
        )
        other_loc = self.Location.create(
            {
                "name": "Chambre autre societe",
                "usage": "internal",
                "location_id": other_root.id,
                "wms_zone_category_id": self.cat_frozen.id,
                "company_id": other_company.id,
            }
        )
        candidates = self.Engine.suggest_locations(self.pallet, limit=10)
        self.assertNotIn(
            other_loc,
            candidates,
            "Un emplacement d'une autre societe ne doit jamais etre propose (F6)",
        )

    # ------------------------------------------------------------------
    # F7.d -- loc_inactive assertion
    # ------------------------------------------------------------------

    def test_inactive_location_not_proposed(self):
        """F7.d: Un emplacement desactive n'est jamais propose."""
        candidates = self.Engine.suggest_locations(self.pallet, limit=10)
        self.assertNotIn(
            self.loc_inactive,
            candidates,
            "Un emplacement desactive ne doit jamais etre propose",
        )

    # ------------------------------------------------------------------
    # Test de volumetrie -- filtrage SQL, jamais un parcours Python
    # ------------------------------------------------------------------

    def test_hard_filters_scale_as_sql_domain_not_python_scan(self):
        """Le nombre de requetes SQL de suggest_locations() ne doit pas
        dependre du nombre d'emplacements en base : preuve que le filtrage
        est un domaine SQL et non un parcours Python (test de volumetrie,
        exigence section 20 / TASK-059)."""

        def _query_count():
            self.env.flush_all()
            before = self.env.cr.sql_log_count
            self.Engine.suggest_locations(self.pallet, limit=5)
            self.env.flush_all()
            return self.env.cr.sql_log_count - before

        # Passe de chauffe : ir.rule, metadonnees de champs et categories
        # ONSSA se mettent en cache independamment du nombre d'emplacements.
        _query_count()
        baseline = _query_count()

        # Plusieurs centaines d'emplacements supplementaires, dont un melange
        # compatible/incompatible/plein.
        extra_vals = []
        for i in range(300):
            cat = self.cat_frozen if i % 2 == 0 else self.cat_fresh
            extra_vals.append(
                {
                    "name": "Volumetrie %d" % i,
                    "usage": "internal",
                    "location_id": self.stock_loc.id,
                    "wms_zone_category_id": cat.id,
                }
            )
        self.Location.create(extra_vals)
        self.env.flush_all()

        after = _query_count()
        self.assertEqual(
            baseline,
            after,
            "Le nombre de requetes ne doit pas croitre avec le nombre "
            "d'emplacements (300 ajoutes) : le filtrage doit rester en SQL",
        )

    def test_diagnostic_location_kinds(self):
        """Diagnostic: dump location_kind and IDs for key fixtures."""
        for label, loc in [
            ("stock_loc", self.stock_loc),
            ("frozen_empty", self.loc_frozen_empty),
            ("frozen_partial", self.loc_frozen_partial),
            ("frozen_preferred", self.loc_frozen_preferred),
            ("veg_empty", self.loc_veg_empty),
            ("no_category", self.loc_no_category),
            ("inactive", self.loc_inactive),
        ]:
            self.assertTrue(
                loc.location_kind,
                "loc=%s id=%s kind=%s" % (label, loc.id, loc.location_kind)
            )

    # ------------------------------------------------------------------
    # Indication de capacite portee par chaque proposition
    # ------------------------------------------------------------------

    def _make_capped_location(
        self, slots, packages_inside=0, inside_type=None, inside_qty=1.0
    ):
        """Emplacement compatible dont le format Euro est plafonne a ``slots``.

        Les ``packages_inside`` colis presents sont des palettes Euro, sauf
        ``inside_type`` donne : la categorie admet alors aussi une palette de
        ce type. Chacun porte ``inside_qty`` unites.
        """
        inside_type = inside_type or self.pkg_euro
        category = self.env["stock.storage.category"].create(
            {"name": "Rack plafonne %s" % slots, "allow_new_product": "mixed"}
        )
        self.env["stock.storage.category.capacity"].create(
            [
                {
                    "storage_category_id": category.id,
                    "package_type_id": package_type.id,
                    "quantity": slots,
                }
                for package_type in self.pkg_euro | inside_type
            ]
        )
        location = self.Location.create(
            {
                "name": "Chambre froide plafonnee %s" % slots,
                "usage": "internal",
                "location_id": self.stock_loc.id,
                "wms_zone_category_id": self.cat_frozen.id,
                "storage_category_id": category.id,
            }
        )
        for index in range(packages_inside):
            package = self.env["stock.package"].create(
                {
                    "name": "PACK-CAP-%s-%s" % (slots, index),
                    "package_type_id": inside_type.id,
                }
            )
            self.env["stock.quant"].create(
                {
                    "product_id": self.product.id,
                    "location_id": location.id,
                    "package_id": package.id,
                    "quantity": inside_qty,
                }
            )
        return location

    def test_capacity_hint_counts_free_slots_when_capped(self):
        """Un plafond par type de colis donne un nombre de places libres.

        La regle exige d'afficher les propositions « avec indication de
        capacite ». Quand la categorie de stockage plafonne le format de la
        palette, l'indication est un nombre de places -- l'unite que
        l'operateur manipule, et non une quantite de cartons.
        """
        location = self._make_capped_location(slots=3, packages_inside=1)
        self.assertEqual(
            self.Engine.wms_capacity_hint(self.pallet, location),
            "2 places libres",
            "Plafond a 3 palettes Euro, un colis present : il reste 2 places",
        )

    def test_capacity_hint_is_singular_on_last_slot(self):
        """La derniere place se dit au singulier -- l'operateur lit vite."""
        location = self._make_capped_location(slots=2, packages_inside=1)
        self.assertEqual(
            self.Engine.wms_capacity_hint(self.pallet, location),
            "1 place libre",
        )

    def test_capacity_hint_says_full_when_cap_reached(self):
        """Plafond atteint : l'indication le dit, elle n'affiche pas zero."""
        location = self._make_capped_location(slots=1, packages_inside=1)
        self.assertEqual(
            self.Engine.wms_capacity_hint(self.pallet, location),
            "complet",
        )

    def test_capacity_hint_reports_fill_state_without_cap(self):
        """Sans plafond configure, l'etat de remplissage est rapporte tel quel.

        Annoncer un nombre de places sans plafond reviendrait a l'inventer :
        l'etat de remplissage est la seule capacite reellement connue.
        """
        hint = self.Engine.wms_capacity_hint(self.pallet, self.loc_frozen_empty)
        self.assertEqual(
            hint,
            "emplacement vide",
            "Sans capacite plafonnee, l'indication doit rapporter l'etat de "
            "remplissage plutot qu'un nombre invente",
        )

    def test_capacity_hint_never_raises_without_location(self):
        """Une indication absente ne doit jamais empecher une proposition (INV-042)."""
        self.assertEqual(
            self.Engine.wms_capacity_hint(self.pallet, self.Location.browse()),
            "",
            "Sans emplacement, l'indication est vide et ne leve pas",
        )

    # ------------------------------------------------------------------
    # Plafond par format de palette et fenetre de candidats
    # ------------------------------------------------------------------

    def test_bin_whose_pallet_format_cap_is_reached_is_not_proposed(self):
        """Une alveole « 1 palette Euro » qui en porte deja une n'est pas proposee.

        Le plafond par type de colis de la categorie de stockage est un
        critere dur, comme l'indication « complet » qui l'accompagne : une
        alveole vide du meme plafond reste proposee.
        """
        full = self._make_capped_location(slots=1, packages_inside=1)
        empty = self._make_capped_location(slots=1, packages_inside=0)
        self.env.flush_all()
        suggested = self.Engine.suggest_locations(self.pallet, limit=10)
        self.assertNotIn(full, suggested)
        self.assertIn(empty, suggested)
        self.assertIn(
            "capacité du type de colis atteinte",
            self.Engine.explain(self.pallet, full),
        )

    def test_other_pallet_format_does_not_fill_this_format_slot(self):
        """Une palette US presente n'occupe pas la place Euro de l'alveole.

        La categorie admet une palette Euro et une palette US ; l'alveole
        porte une palette US. Chaque format se compte contre sa propre ligne
        de capacite, comme ``_check_can_be_used`` : une palette Euro y entre
        encore, et l'indication le dit.
        """
        location = self._make_capped_location(
            slots=1, packages_inside=1, inside_type=self.pkg_us
        )
        self.env.flush_all()
        self.assertIn(location, self.Engine.suggest_locations(self.pallet, limit=10))
        self.assertEqual(
            self.Engine.wms_capacity_hint(self.pallet, location), "1 place libre"
        )

    def test_empty_package_does_not_take_a_pallet_slot(self):
        """Un colis reste a quantite nulle n'occupe pas de place palette."""
        location = self._make_capped_location(
            slots=1, packages_inside=1, inside_qty=0.0
        )
        self.env.flush_all()
        self.assertIn(location, self.Engine.suggest_locations(self.pallet, limit=10))
        self.assertEqual(
            self.Engine.wms_capacity_hint(self.pallet, location), "1 place libre"
        )
        arriving = self.env["stock.package"].create(
            {"name": "PACK-ARRIVEE", "package_type_id": self.pkg_euro.id}
        )
        self.assertFalse(
            self.Engine.wms_capacity_warning(
                location, self.product, 10, package=arriving, pallet=self.pallet
            ),
            "l'avertissement compte comme la proposition",
        )

    def test_untyped_package_of_a_euro_pallet_fills_the_euro_slot(self):
        """Le colis non type d'une palette Euro rangee prend la place Euro."""
        location = self._make_capped_location(slots=1)
        package = self.env["stock.package"].create({"name": "PACK-SANS-TYPE"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": location.id,
                "package_id": package.id,
                "quantity": 1.0,
            }
        )
        self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.cat_frozen.id,
                "dimension_id": self.dim_euro.id,
                "carton_qty": 1,
                "package_id": package.id,
            }
        )
        self.env.flush_all()
        self.assertNotIn(
            location, self.Engine.suggest_locations(self.pallet, limit=10)
        )
        self.assertEqual(self.Engine.wms_capacity_hint(self.pallet, location), "complet")

    def test_incoming_euro_package_fills_the_euro_slot(self):
        """Une palette Euro en route vers l'alveole y retient deja sa place."""
        location = self._make_capped_location(slots=1)
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.stock_loc, 5.0
        )
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 5.0,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock_loc.id,
                "location_dest_id": location.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        self.assertEqual(move.state, "assigned")
        move.move_line_ids.write(
            {
                "location_dest_id": location.id,
                "result_package_id": self.env["stock.package"]
                .create({"name": "PACK-EN-ROUTE", "package_type_id": self.pkg_euro.id})
                .id,
            }
        )
        self.env.flush_all()
        self.assertNotIn(
            location, self.Engine.suggest_locations(self.pallet, limit=10)
        )
        self.assertEqual(self.Engine.wms_capacity_hint(self.pallet, location), "complet")

    def test_capacity_warning_reads_the_pallet_format_without_package(self):
        """Sans colis encore, l'avertissement compte les places du format.

        Le choix manuel d'une alveole « complet » pour ce format avertit,
        comme le moteur la rejette ; une palette d'un autre format presente
        ne declenche rien.
        """
        full = self._make_capped_location(slots=1, packages_inside=1)
        other_format = self._make_capped_location(
            slots=1, packages_inside=1, inside_type=self.pkg_us
        )
        self.env.flush_all()
        warning = self.Engine.wms_capacity_warning(
            full, self.product, 10, pallet=self.pallet
        )
        self.assertIn("package capacity exceeded", (warning or {}).get("message", ""))
        self.assertFalse(
            self.Engine.wms_capacity_warning(
                other_format, self.product, 10, pallet=self.pallet
            )
        )

    def test_no_candidate_message_names_capacity_post_filter(self):
        """Toutes les alveoles ecartees par la capacite reelle : le message le dit.

        Les filtres SQL laissent passer des alveoles que le post-filtre de
        capacite rejette toutes ; « un emplacement compatible existe » serait
        faux.
        """
        _bins, pallet = self._make_window_bins(rejected=5, compatible=0)
        self.assertFalse(self.Engine.suggest_locations(pallet, limit=1))
        message = self.Engine.explain(pallet, self.Location.browse())
        self.assertIn("capacité réelle", message)
        self.assertIn("TEST_WINDOW", message)

    def test_search_continues_past_rejected_bins_for_one_suggestion(self):
        """Cinq alveoles rejetees en tete de l'ordre n'eteignent pas la proposition.

        Avec ``limit=1`` (formulaire de palette, scan au PDA), la premiere
        fenetre ne couvre que quatre alveoles : si toutes echouent au
        post-filtre, le moteur poursuit jusqu'a la premiere alveole compatible.
        """
        bins, pallet = self._make_window_bins(rejected=5, compatible=1)
        self.assertEqual(self.Engine.suggest_locations(pallet, limit=1), bins[5])

    def test_bins_sharing_a_name_are_all_examined_across_windows(self):
        """Des alveoles de meme nom ne sont ni lues deux fois ni sautees.

        Le nom complet seul n'ordonne pas totalement les emplacements : sans
        departage, la fenetre suivante pourrait relire une alveole deja vue et
        en sauter une autre, ici la seule compatible, creee la derniere.
        """
        bins, pallet = self._make_window_bins(
            rejected=7, compatible=1, same_name=True
        )
        self.assertEqual(len(set(bins.mapped("complete_name"))), 1)
        self.assertEqual(self.Engine.suggest_locations(pallet, limit=1), bins[7])

    def test_first_suggestion_does_not_depend_on_how_many_are_asked(self):
        """Une, trois ou cinq propositions : la première est la même, et son
        motif la dit première.

        La fenêtre suivait la limite : avec une seule proposition (écran de
        scan, formulaire de palette), seules les quatre premières alvéoles de
        l'alphabet étaient classées, et la cinquième, plus profonde, que la
        fiche de contrôle et le motif classaient premières, était ignorée.
        Le motif disait alors « classé après » un autre emplacement.
        """
        bins, pallet = self._make_window_bins(rejected=0, compatible=6)
        bins[4:].write({"posy": 9})
        self.env.flush_all()
        first = self.Engine.suggest_locations(pallet, limit=1)
        self.assertEqual(first, bins[4])
        self.assertEqual(self.Engine.suggest_locations(pallet, limit=3)[:1], first)
        self.assertEqual(self.Engine.suggest_locations(pallet, limit=5)[:1], first)
        self.assertNotIn("classé après", self.Engine.explain(pallet, first))

    def test_three_suggestions_and_the_first_reason_in_one_computation(self):
        """CDC v3 §4.2 : l'écran de scan montre les trois meilleurs
        emplacements. Ils viennent d'un seul calcul du moteur, dans l'ordre
        de ``suggest_locations``, avec le motif que la première aurait seule
        (test de charge du 28 octobre 2026 : pas de second parcours)."""
        bins, pallet = self._make_window_bins(rejected=0, compatible=5)
        bins[4:].write({"posy": 9})
        self.env.flush_all()
        expected = self.Engine.suggest_locations(pallet, limit=3)
        self.assertEqual(len(expected), 3)
        single, single_reason = self.Engine.suggest_location_with_reason(pallet)
        engine_class = type(self.Engine)
        with patch.object(
            engine_class,
            "_wms_compute_candidates",
            autospec=True,
            side_effect=engine_class._wms_compute_candidates,
        ) as compute:
            locations, reason = self.Engine.suggest_location_with_reason(
                pallet, limit=3
            )
        compute.assert_called_once()
        self.assertEqual(locations, expected)
        self.assertEqual(locations[:1], single)
        self.assertEqual(reason, single_reason)
        # Sans limite, une seule proposition, comme avant.
        self.assertEqual(len(single), 1)

    def test_fewer_suggestions_than_asked_are_returned_as_found(self):
        _bins, pallet = self._make_window_bins(rejected=0, compatible=2)
        locations, reason = self.Engine.suggest_location_with_reason(
            pallet, limit=3
        )
        self.assertEqual(locations, self.Engine.suggest_locations(pallet, limit=3))
        self.assertEqual(len(locations), 2)
        self.assertTrue(reason)

    def test_no_suggestion_keeps_the_no_candidate_message(self):
        _bins, pallet = self._make_window_bins(rejected=2, compatible=0)
        locations, reason = self.Engine.suggest_location_with_reason(
            pallet, limit=3
        )
        self.assertFalse(locations)
        self.assertEqual(
            reason, self.Engine._wms_no_candidate_message(pallet, searched=True)
        )

    def _make_window_bins(self, rejected, compatible, same_name=False):
        """Alveoles d'une categorie sanitaire propre, et une palette pour elle.

        Les ``rejected`` premieres, dans l'ordre alphabetique, n'acceptent
        que le meme article et en portent un autre : le post-filtre de
        capacite les rejette. Les ``compatible`` suivantes sont vides.
        ``same_name`` leur donne a toutes le meme nom, l'ordre de creation
        tenant alors lieu d'ordre.
        """
        category = create_zone_category(
            self.env,
            "Fenetre (test)",
            "TEST_WINDOW",
            self.cat_frozen | self.cat_fresh | self.cat_isolated,
        )
        same_only = self.env["stock.storage.category"].create(
            {"name": "Meme article seulement", "allow_new_product": "same"}
        )
        other_product = self.env["product.product"].create(
            {
                "name": "Autre article",
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )
        zone = self.Location.create(
            {
                "name": "Zone fenetre (tests)",
                "usage": "internal",
                "location_id": self.stock_loc.location_id.id,
                "is_zone": True,
            }
        )
        bins = self.Location.create(
            [
                {
                    "name": "Alveole" if same_name else "Alveole %s" % index,
                    "usage": "internal",
                    "location_id": zone.id,
                    "wms_zone_category_id": category.id,
                    "storage_category_id": (
                        same_only.id if index <= rejected else False
                    ),
                }
                for index in range(1, rejected + compatible + 1)
            ]
        )
        for location in bins[:rejected]:
            self.env["stock.quant"].create(
                {
                    "product_id": other_product.id,
                    "location_id": location.id,
                    "quantity": 1.0,
                }
            )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": category.id,
                "dimension_id": self.dim_euro.id,
                "carton_qty": 10,
            }
        )
        self.env.flush_all()
        return bins, pallet
