# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Zones réservées par contrat à un client.

« Ségrégation par client — Zone client A != zone client B (si requis) ». Le
« si requis » est la clé : la réservation est une clause de contrat, pas le
régime général. Ces tests vérifient les deux moitiés de la règle :

  — un client n'entre pas dans la zone d'un autre (filtre dur) ;
  — un client entre d'abord dans la zone qu'il paie (palier 0 du classement),
    sans quoi sa marchandise s'éparpille pendant que sa zone reste vide.

Et surtout la troisième : tant qu'aucune zone n'est réservée, rien ne change.
"""
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import neutral_zone_categories


@tagged("-at_install", "post_install")
class TestOwnerReservation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Engine = cls.env["wms.location.engine"]
        cls.Location = cls.env["stock.location"]

        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.stock_loc = warehouse.lot_stock_id
        cls.cat_frozen = neutral_zone_categories(cls.env)[0]
        cls.dim_euro = cls.env.ref("wms_pallet.pallet_dimension_euro")

        cls.alpha = cls.env["res.partner"].create({"name": "Client Alpha"})
        cls.beta = cls.env["res.partner"].create({"name": "Client Beta"})

        cls.product = cls.env["product.product"].create(
            {
                "name": "Crevettes congelées",
                "is_storable": True,
                "wms_zone_category_id": cls.cat_frozen.id,
                "abc_classification": "b",
            }
        )

        # La zone mutualisée est créée EN PREMIER, délibérément : le
        # départage final du classement se fait sur l'identifiant
        # d'emplacement (INV-049). Créer la zone réservée en second lui donne
        # l'identifiant le plus haut, donc le rang le plus défavorable à
        # égalité — ainsi un test qui la voit arriver première prouve que
        # c'est le palier 0 qui l'a fait remonter, et non l'ordre de création.
        cls.zone_shared = cls._make_zone("Zone MUT")
        cls.bin_shared = cls._make_bin("MUT-P01", cls.zone_shared)
        cls.zone_reserved = cls._make_zone("Zone RES")
        cls.bin_reserved = cls._make_bin("RES-P01", cls.zone_reserved)
        cls.env.flush_all()

        cls.pallet_alpha = cls._make_pallet(cls.alpha)
        cls.pallet_beta = cls._make_pallet(cls.beta)

    @classmethod
    def _make_zone(cls, name):
        zone = cls.Location.create(
            {
                "name": name,
                "usage": "internal",
                "location_id": cls.stock_loc.id,
                "is_zone": True,
            }
        )
        cls.env.flush_all()
        return zone

    @classmethod
    def _make_bin(cls, name, zone):
        return cls.Location.create(
            {
                "name": name,
                "usage": "internal",
                "location_id": zone.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "posy": 1,
            }
        )

    @classmethod
    def _make_pallet(cls, owner):
        return cls.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.cat_frozen.id,
                "dimension_id": cls.dim_euro.id,
                "carton_qty": 5,
            }
        )

    def _eligible(self, pallet):
        """Emplacements que les filtres durs laissent passer pour cette palette."""
        domain = self.Engine._wms_hard_filter_domain(pallet)
        return self.Location.search(domain)

    # ── Le régime par défaut : rien ne change ────────────────────────────

    def test_without_any_reservation_both_zones_stay_open(self):
        """Le champ est vide à la livraison : le moteur ne bouge pas."""
        for pallet in (self.pallet_alpha, self.pallet_beta):
            eligible = self._eligible(pallet)
            self.assertIn(self.bin_reserved, eligible)
            self.assertIn(self.bin_shared, eligible)

    # ── Le filtre dur ────────────────────────────────────────────────────

    def test_a_reserved_zone_is_closed_to_other_clients(self):
        self.zone_reserved.wms_reserved_owner_id = self.alpha
        self.env.flush_all()

        self.assertNotIn(
            self.bin_reserved,
            self._eligible(self.pallet_beta),
            "la zone que paie Alpha ne se propose pas à Beta",
        )
        self.assertIn(
            self.bin_shared,
            self._eligible(self.pallet_beta),
            "Beta garde accès aux zones mutualisées",
        )

    def test_a_reserved_zone_stays_open_to_its_own_client(self):
        self.zone_reserved.wms_reserved_owner_id = self.alpha
        self.env.flush_all()

        eligible = self._eligible(self.pallet_alpha)
        self.assertIn(self.bin_reserved, eligible)
        self.assertIn(self.bin_shared, eligible)

    def test_a_reservation_posed_on_the_bin_itself_holds(self):
        """La réservation se pose normalement sur la zone, mais pas toujours."""
        self.bin_reserved.wms_reserved_owner_id = self.alpha
        self.env.flush_all()

        self.assertNotIn(self.bin_reserved, self._eligible(self.pallet_beta))
        self.assertIn(self.bin_reserved, self._eligible(self.pallet_alpha))

    def test_a_pallet_without_owner_only_sees_shared_zones(self):
        """Sans propriétaire, aucune réservation ne peut être honorée."""
        self.zone_reserved.wms_reserved_owner_id = self.alpha
        self.env.flush_all()
        orphan = self.env["wms.pallet"].new(
            {
                "product_id": self.product.id,
                "sanitary_category_id": self.cat_frozen.id,
                "dimension_id": self.dim_euro.id,
                "carton_qty": 5,
            }
        )

        eligible = self.Location.search(
            self.Engine._wms_hard_filter_domain(orphan)
        )

        self.assertNotIn(self.bin_reserved, eligible)
        self.assertIn(self.bin_shared, eligible)

    def test_no_reservation_anywhere_adds_no_clause(self):
        """Le filtre ne coûte rien tant qu'aucune zone n'est réservée."""
        self.assertEqual(
            self.Engine._wms_owner_reservation_domain(self.pallet_alpha), []
        )

    def test_a_reservation_on_an_intermediate_level_holds(self):
        """Réserver un rayonnage doit porter, pas rester décoratif."""
        rack = self.Location.create(
            {
                "name": "Rayonnage RES-R1",
                "usage": "internal",
                "location_id": self.zone_reserved.id,
            }
        )
        deep_bin = self.Location.create(
            {
                "name": "RES-R1-P01",
                "usage": "internal",
                "location_id": rack.id,
                "wms_zone_category_id": self.cat_frozen.id,
                "posy": 2,
            }
        )
        self.env.flush_all()
        self.assertIn(deep_bin, self._eligible(self.pallet_beta))

        rack.wms_reserved_owner_id = self.alpha
        self.env.flush_all()

        self.assertNotIn(
            deep_bin,
            self._eligible(self.pallet_beta),
            "une réservation posée sur le rayonnage ferme ses alvéoles",
        )
        self.assertIn(deep_bin, self._eligible(self.pallet_alpha))
        self.assertTrue(
            self.Engine._wms_is_reserved_for(deep_bin, self.pallet_alpha),
            "et le classement la reconnaît aussi",
        )

    def test_a_contact_of_the_reserving_company_is_welcome(self):
        """Une zone réservée à la société accueille ses contacts."""
        contact = self.env["res.partner"].create(
            {"name": "Service réception Alpha", "parent_id": self.alpha.id}
        )
        pallet = self._make_pallet(contact)
        self.zone_reserved.wms_reserved_owner_id = self.alpha
        self.env.flush_all()

        self.assertIn(
            self.bin_reserved,
            self._eligible(pallet),
            "le filtre dur ne ferme pas la zone à son propre client",
        )
        self.assertTrue(self.Engine._wms_is_reserved_for(self.bin_reserved, pallet))

    def test_the_explanation_names_the_right_criterion(self):
        """La table des indices doit suivre la clé de tri, position par position.

        Ajouter un critère en tête du tuple sans décaler cette table fait
        nommer le mauvais critère dans chaque explication, sans rien casser
        d'autre — exactement le genre de faux qu'un guide reprend ensuite.
        L'explication est construite sur un jeu de candidats maîtrisé, pour
        que le test juge la correspondance et non la fenêtre de recherche.
        """
        # Beta stocke le même article dans la zone mutualisée : l'alvéole y
        # devient confondable pour Alpha (critère C4), et rien d'autre ne
        # distingue les deux candidats.
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.bin_shared.id,
                "quantity": 10.0,
                "owner_id": self.beta.id,
            }
        )
        self.env.flush_all()
        candidates = self.bin_shared | self.bin_reserved
        ranked = self.Engine._rank_candidates(candidates, self.pallet_alpha)
        self.assertEqual(
            ranked[0],
            self.bin_reserved,
            "prémisse : l'alvéole confondable est classée seconde",
        )

        explanation = self.Engine._wms_vs_top_explanation(
            self.bin_shared, ranked[0], self.pallet_alpha, ranked
        )

        self.assertIn(
            "éloignement inter-clients",
            explanation,
            "le critère nommé doit être celui qui a réellement départagé",
        )

    def test_a_reserved_bin_enters_the_candidate_window(self):
        """Une fenêtre alphabétique bornée ne doit pas faire manquer la zone payée.

        Sans recherche dédiée, une zone réservée dont le nom tombe tard dans
        l'alphabet n'entrerait jamais dans la fenêtre, et le palier 0 n'aurait
        rien à classer.
        """
        # Une zone réservée nommée de façon à passer après tout le reste.
        late_zone = self._make_zone("ZZZ Zone tardive")
        late_bin = self._make_bin("ZZZ-P01", late_zone)
        late_zone.wms_reserved_owner_id = self.alpha
        self.env.flush_all()

        suggested = self.Engine.suggest_locations(self.pallet_alpha, limit=1)

        self.assertEqual(
            suggested,
            late_bin,
            "la zone réservée à ce client se remplit avant les zones "
            "mutualisées, quel que soit son rang alphabétique",
        )

    def test_reserved_bins_are_exhausted_before_shared_ones(self):
        """Quatre alvéoles réservées rejetées ne cèdent pas la place au mutualisé.

        Avec ``limit=1``, la recherche des alvéoles réservées ne s'arrête pas
        à sa première fenêtre : la cinquième, compatible, passe avant une
        alvéole mutualisée compatible et plus tôt dans l'alphabet.
        """
        same_only = self.env["stock.storage.category"].create(
            {"name": "Même article seulement", "allow_new_product": "same"}
        )
        other_product = self.env["product.product"].create(
            {
                "name": "Autre article",
                "is_storable": True,
                "wms_zone_category_id": self.cat_frozen.id,
            }
        )
        late_zone = self._make_zone("ZZZ Zone tardive")
        late_bins = self.Location
        for index in range(1, 6):
            late_bins |= self._make_bin("ZZZ-P0%s" % index, late_zone)
        for rejected in late_bins[:4]:
            rejected.storage_category_id = same_only
            self.env["stock.quant"].create(
                {
                    "product_id": other_product.id,
                    "location_id": rejected.id,
                    "quantity": 1.0,
                }
            )
        late_zone.wms_reserved_owner_id = self.alpha
        self.env.flush_all()
        self.assertIn(self.bin_shared, self._eligible(self.pallet_alpha))

        suggested = self.Engine.suggest_locations(self.pallet_alpha, limit=1)

        self.assertEqual(suggested, late_bins[4])

    def test_the_reserved_search_costs_nothing_without_reservation(self):
        """Le cas général ne paie aucune requête de plus."""
        self.assertFalse(self.Engine._wms_reserved_roots(self.pallet_alpha))

    # ── La cohérence du paramétrage ──────────────────────────────────────

    def test_contradictory_reservations_are_refused_from_below(self):
        """Une zone Alpha ne peut pas contenir une alvéole Beta."""
        self.zone_reserved.wms_reserved_owner_id = self.alpha
        self.env.flush_all()

        with self.assertRaises(ValidationError):
            self.bin_reserved.wms_reserved_owner_id = self.beta

    def test_contradictory_reservations_are_refused_from_above(self):
        """La contradiction se crée aussi en réservant la zone après l'alvéole."""
        self.bin_reserved.wms_reserved_owner_id = self.beta
        self.env.flush_all()

        with self.assertRaises(ValidationError):
            self.zone_reserved.wms_reserved_owner_id = self.alpha

    def test_a_reservation_elsewhere_in_the_warehouse_is_not_a_conflict(self):
        """Deux branches distinctes peuvent viser deux clients différents."""
        self.zone_shared.wms_reserved_owner_id = self.beta
        self.zone_reserved.wms_reserved_owner_id = self.alpha
        self.env.flush_all()

        self.assertIn(self.bin_reserved, self._eligible(self.pallet_alpha))
        self.assertIn(self.bin_shared, self._eligible(self.pallet_beta))
        self.assertNotIn(self.bin_shared, self._eligible(self.pallet_alpha))

    def test_the_same_reservation_at_both_levels_is_allowed(self):
        self.zone_reserved.wms_reserved_owner_id = self.alpha
        self.bin_reserved.wms_reserved_owner_id = self.alpha
        self.env.flush_all()

        self.assertIn(self.bin_reserved, self._eligible(self.pallet_alpha))
