# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""TASK-054 test suite.

Ordered per the task's Test Requirements: non-regression (INV-014/FLOW-011)
first, then the derogated path (FLOW-010/UAT-14), permissions/tag/alert,
corrective transfer (FLOW-012), the wizard, and finally the optional
wms_pallet integration (Test Requirement 7 — this module must stay
installable without wms_pallet; the pallet-specific tests below skip
cleanly, they never error, when it isn't installed).
"""
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user, tagged


# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
@tagged("at_install", "-post_install")
class TestZoneDerogationBase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The code is required once wms_onssa_ma is installed (post_install subclass).
        cls.cat_produce = cls.env["wms.zone.category"].create(
            {"name": "fresh_produce_d", "code": "FRESH_D"}
        )
        cls.cat_fish = cls.env["wms.zone.category"].create({"name": "fish_d", "code": "FISH_D"})
        cls.cat_produce.incompatible_category_ids = cls.cat_fish

        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.loc_root = warehouse.lot_stock_id

        cls.loc_zone_produce = cls.env["stock.location"].create(
            {
                "name": "Zone Produce (derogation)",
                "location_id": cls.loc_root.location_id.id,
                "usage": "internal",
                "is_zone": True,
                "wms_zone_category_id": cls.cat_produce.id,
            }
        )
        cls.loc_compatible = cls.env["stock.location"].create(
            {
                "name": "Zone Compatible (derogation)",
                "location_id": cls.loc_root.location_id.id,
                "usage": "internal",
                "is_zone": True,
                "wms_zone_category_id": cls.cat_fish.id,
            }
        )

        uom_unit = cls.env.ref("uom.product_uom_unit")
        tmpl_fish = cls.env["product.template"].create(
            {
                "name": "Fish Product (derogation)",
                "type": "consu",
                "uom_id": uom_unit.id,
                "wms_zone_category_id": cls.cat_fish.id,
            }
        )
        cls.product_fish = tmpl_fish.product_variant_id

        # Users — action groups assigned directly (not via wms_security's
        # profile catalogue) so each test controls exactly which of the two
        # rights (request / authorize) a user holds.
        cls.user_no_group = new_test_user(
            cls.env,
            login="wms_derog_no_group",
            groups="stock.group_stock_user",
        )
        cls.user_authorize = new_test_user(
            cls.env,
            login="wms_derog_authorize",
            groups="stock.group_stock_user,wms_security.group_derogation_authorize",
        )
        cls.user_request_only = new_test_user(
            cls.env,
            login="wms_derog_request_only",
            groups="stock.group_stock_user,wms_security.group_derogation_request",
        )
        cls.user_cariste = new_test_user(
            cls.env,
            login="wms_profile_cariste",
            groups="wms_security.group_cariste",
        )
        cls.user_coordinateur = new_test_user(
            cls.env,
            login="wms_profile_coordinateur",
            groups="wms_security.group_coordinateur_logistique",
        )
        cls.user_finance = new_test_user(
            cls.env,
            login="wms_profile_finance",
            groups="wms_security.group_finance",
        )

    def _fish_in_zone(self, qty=10.0):
        """A storable fish product with ``qty`` units already in the produce
        zone, as the stock a corrective transfer has to carry out."""
        product = self.env["product.template"].create(
            {
                "name": "Fish in the wrong zone (derogation)",
                "type": "consu",
                "is_storable": True,
                "uom_id": self.env.ref("uom.product_uom_unit").id,
                "wms_zone_category_id": self.cat_fish.id,
            }
        ).product_variant_id
        self.env["stock.quant"]._update_available_quantity(
            product, self.loc_zone_produce, qty
        )
        return product

    def _make_move(self, product, dest, env=None):
        Move = (env or self.env)["stock.move"]
        return Move.create(
            {
                "product_id": product.id,
                "product_uom_qty": 1.0,
                "uom_id": product.uom_id.id,
                "location_id": self.loc_root.id,
                "location_dest_id": dest.id,
            }
        )


class TestZoneDerogationNonRegression(TestZoneDerogationBase):
    """INV-014 / FLOW-011 — testés en premier : c'est l'invariant de
    non-régression sanitaire, le plus sévère de la tâche."""

    def test_01_inv014_no_derogation_raises_exactly_as_before(self):
        with self.assertRaises(ValidationError):
            self._make_move(self.product_fish, self.loc_zone_produce)

    def test_02_flow011_user_outside_group_hard_refusal_no_derogation_created(self):
        count_before = self.env["wms.zone.derogation"].sudo().search_count([])
        with self.assertRaises(ValidationError):
            self._make_move(
                self.product_fish,
                self.loc_zone_produce,
                env=self.env(user=self.user_no_group),
            )
        count_after = self.env["wms.zone.derogation"].sudo().search_count([])
        self.assertEqual(count_before, count_after)


class TestZoneDerogationFlow(TestZoneDerogationBase):
    def test_flow050_coordinateur_profile_success_and_unauthorized_error(self):
        """L'autorisation commence au Coordinateur (décision du 2026-10-03)."""
        env_coord = self.env(user=self.user_coordinateur)
        derogation = env_coord["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Arbitrage opérationnel tracé par le coordinateur.",
            }
        )
        self.assertEqual(derogation.state, "active")
        self.assertEqual(derogation.user_id, self.user_coordinateur)
        self.assertTrue(derogation.derogation_datetime)
        self.assertTrue(derogation.is_flagged)
        self.assertTrue(derogation.message_ids)
        self.assertTrue(
            self._make_move(self.product_fish, self.loc_zone_produce, env=env_coord)
        )

        with self.assertRaises(AccessError):
            self.env(user=self.user_no_group)["wms.zone.derogation"].create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "Tentative sans profil autorisé.",
                }
            )

    def test_operator_cannot_derogate_alone(self):
        """L'Opérateur demande, il n'autorise plus : sa demande reste en brouillon."""
        derog = self.env(user=self.user_cariste)["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Demande de l'opérateur seul.",
            }
        )
        self.assertEqual(derog.state, "draft")
        derog.with_user(self.user_coordinateur).action_confirm()
        self.assertEqual(derog.state, "active")

    def test_operator_cannot_self_activate_with_a_forged_context(self):
        """Le contexte vient de l'appelant RPC : il n'ouvre pas l'écriture interne."""
        derog = self.env(user=self.user_cariste)["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Demande que l'opérateur voudrait activer seul.",
            }
        )
        forged = derog.with_context(wms_zone_derogation_internal_write=True)
        with self.assertRaises(ValidationError):
            forged.write({"state": "active"})
        self.assertEqual(derog.state, "draft")

    def test_operator_request_is_confirmed_by_coordinateur(self):
        """À deux mains, la demande de l'Opérateur attend le Coordinateur."""
        self.env.company.wms_derogation_two_hands = True
        pending = self.env(user=self.user_cariste)["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Demande de l'opérateur.",
            }
        )
        self.assertEqual(pending.state, "draft")
        pending.with_user(self.user_coordinateur).action_confirm()
        self.assertEqual(pending.state, "active")

    def test_flow051_finance_reads_pending_but_cannot_create_or_authorize(self):
        self.env.company.wms_derogation_two_hands = True
        pending = self.env(user=self.user_request_only)["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Demande en attente consultable par Finance.",
            }
        )
        finance_pending = pending.with_user(self.user_finance)
        self.assertEqual(finance_pending.read(["state"])[0]["state"], "draft")
        with self.assertRaises(AccessError):
            finance_pending.action_confirm()
        with self.assertRaises(AccessError):
            self.env(user=self.user_finance)["wms.zone.derogation"].create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "Finance ne crée pas de dérogation.",
                }
            )

    def test_refusals_name_the_group_by_its_label(self):
        """Un refus nomme le groupe par son libellé, lu sur le groupe, jamais
        par son nom technique (rejeu client B.5 du 04/11/2026)."""
        request = self.env.ref("wms_security.group_derogation_request")
        authorize = self.env.ref("wms_security.group_derogation_authorize")
        with self.assertRaises(AccessError) as created:
            self.env(user=self.user_no_group)["wms.zone.derogation"].create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "Tentative sans profil autorisé.",
                }
            )
        pending = self.env(user=self.user_request_only)["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Demande à confirmer par un autre profil.",
            }
        )
        with self.assertRaises(AccessError) as confirmed:
            pending.with_user(self.user_finance).action_confirm()
        created_text = str(created.exception)
        self.assertIn(request.name, created_text)
        self.assertIn(authorize.name, created_text)
        self.assertIn(authorize.name, str(confirmed.exception))
        for text in (created_text, str(confirmed.exception)):
            self.assertNotIn("group_derogation", text)

    def test_10_flow010_authorized_user_creates_active_derogation_and_move_passes(self):
        env_auth = self.env(user=self.user_authorize)
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Rupture chambre standard, arbitrage validé avec le client.",
            }
        )
        self.assertEqual(derog.state, "active")
        self.assertEqual(derog.user_id, self.user_authorize)
        self.assertTrue(derog.derogation_datetime)
        move = self._make_move(self.product_fish, self.loc_zone_produce, env=env_auth)
        self.assertTrue(move)

    def test_11_flow010_missing_justification_refused_inv015(self):
        env_auth = self.env(user=self.user_authorize)
        with self.assertRaises(ValidationError):
            env_auth["wms.zone.derogation"].create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "   ",
                }
            )

    def test_12_user_outside_group_cannot_create_derogation(self):
        env_no_group = self.env(user=self.user_no_group)
        with self.assertRaises(AccessError):
            env_no_group["wms.zone.derogation"].create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "Tentative non habilitée.",
                }
            )

    def test_13_request_only_files_a_draft_under_nominal_regime(self):
        """Arbitrage du 2026-10-03 : la demande seule n'est plus refusée, elle
        attend la confirmation d'un autre porteur de l'autorisation."""
        self.env.company.wms_derogation_two_hands = False
        env_req = self.env(user=self.user_request_only)
        derog = env_req["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Demande seule, sans droit d'autoriser.",
            }
        )
        self.assertEqual(derog.state, "draft")
        with self.assertRaises(ValidationError):
            self._make_move(self.product_fish, self.loc_zone_produce)
        derog.with_user(self.user_authorize).action_confirm()
        self.assertEqual(derog.state, "active")

    def test_14_inv017_derogation_specific_to_its_own_couple_only(self):
        env_auth = self.env(user=self.user_authorize)
        env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_compatible.id,
                "justification": "Dérogation sur un autre couple, ne doit rien ouvrir ailleurs.",
            }
        )
        with self.assertRaises(ValidationError):
            self._make_move(self.product_fish, self.loc_zone_produce)

    def test_15_compatible_move_passes_without_wizard_or_derogation(self):
        move = self._make_move(self.product_fish, self.loc_compatible)
        self.assertTrue(move)
        self.assertFalse(
            self.env["wms.zone.derogation"].sudo().search(
                [
                    ("product_id", "=", self.product_fish.id),
                    ("location_id", "=", self.loc_compatible.id),
                ]
            )
        )


class TestZoneDerogationTwoHands(TestZoneDerogationBase):
    def test_20_two_hands_request_creates_draft_not_active(self):
        self.env.company.wms_derogation_two_hands = True
        env_req = self.env(user=self.user_request_only)
        derog = env_req["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Régime à deux mains : demande initiale.",
            }
        )
        self.assertEqual(derog.state, "draft")
        with self.assertRaises(ValidationError):
            self._make_move(self.product_fish, self.loc_zone_produce)

    def test_21_inv083_confirmer_must_differ_from_requester(self):
        self.env.company.wms_derogation_two_hands = True
        env_auth = self.env(user=self.user_authorize)
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Cumule les deux droits, ne doit pas s'auto-confirmer.",
            }
        )
        with self.assertRaises(ValidationError):
            derog.with_user(self.user_authorize).action_confirm()

    def test_22_inv083_distinct_confirmer_activates(self):
        self.env.company.wms_derogation_two_hands = True
        env_req = self.env(user=self.user_request_only)
        derog = env_req["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Demande initiale, confirmation par un tiers distinct.",
            }
        )
        derog.with_user(self.user_authorize).action_confirm()
        self.assertEqual(derog.state, "active")
        self.assertEqual(derog.confirmed_by_id, self.user_authorize)
        move = self._make_move(self.product_fish, self.loc_zone_produce)
        self.assertTrue(move)

    def test_23_inv084_justification_still_required_under_two_hands(self):
        self.env.company.wms_derogation_two_hands = True
        env_req = self.env(user=self.user_request_only)
        with self.assertRaises(ValidationError):
            env_req["wms.zone.derogation"].create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "",
                }
            )


class TestZoneDerogationGuards(TestZoneDerogationBase):
    def test_30_inv016_user_id_and_datetime_frozen_after_creation(self):
        env_auth = self.env(user=self.user_authorize)
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Test gel des champs nominatifs.",
            }
        )
        with self.assertRaises(ValidationError):
            derog.write({"user_id": self.user_no_group.id})
        with self.assertRaises(ValidationError):
            derog.write({"derogation_datetime": derog.derogation_datetime})

    def test_30b_inv083_inv018_state_and_confirmed_fields_frozen_outside_actions(self):
        """Symétrique à test_30 (cycle de correction 1, F-1/F-2 du fix
        request) : le même style d'attaque — write() direct hors action —
        s'appliquait déjà à user_id/derogation_datetime ; il doit désormais
        échouer tout autant sur state/confirmed_by_id/confirmed_datetime,
        faute de quoi le régime à deux mains (INV-083) et le signalement
        (INV-018) se contournent trivialement par ORM/RPC."""
        # F-1 (INV-083) : un porteur du seul droit de demande ne peut pas
        # s'auto-activer sa propre dérogation par un write() direct, même
        # sous régime à deux mains — action_confirm() doit rester le seul
        # chemin vers l'état 'active'.
        self.env.company.wms_derogation_two_hands = True
        env_req = self.env(user=self.user_request_only)
        derog = env_req["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "F-1 : write() direct ne doit pas activer.",
            }
        )
        self.assertEqual(derog.state, "draft")
        with self.assertRaises(ValidationError):
            derog.with_user(self.user_request_only).write(
                {"state": "active", "confirmed_by_id": self.user_request_only.id}
            )
        derog.invalidate_recordset()
        self.assertEqual(derog.state, "draft")
        self.assertFalse(derog.confirmed_by_id)

        # F-2 (INV-018) : régulariser par write() direct, en contournant
        # action_plan_corrective_transfer(), doit lever plutôt que de faire
        # silencieusement disparaître le signalement (is_flagged) alors que
        # l'incompatibilité sanitaire d'origine n'a jamais été traitée.
        # Régime nominal (comme dans le scénario reproduit par le reviewer,
        # dp-reviews/TASK-054-review.md « Contournement 2 ») : on repasse la
        # société hors deux-mains pour que la création active directement.
        self.env.company.wms_derogation_two_hands = False
        env_auth = self.env(user=self.user_authorize)
        derog2 = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "F-2 : write() direct ne doit pas régulariser.",
            }
        )
        self.assertTrue(derog2.is_flagged)
        with self.assertRaises(ValidationError):
            derog2.write({"state": "regularized"})
        derog2.invalidate_recordset()
        self.assertEqual(derog2.state, "active")
        self.assertTrue(derog2.is_flagged)

    def test_30c_inv017_couple_fields_frozen_after_creation_privilege_escalation(self):
        """Cycle de correction 2 (F-3, dp-reviews/TASK-054-fix-request.md) :
        reproduit exactement le scénario adversarial de
        dp-reviews/TASK-054-security.md, section 3. La garde de write() (cycle 1)
        couvre state/confirmed_by_id/confirmed_datetime mais laissait
        passer product_id/location_id/pallet_ref — les trois champs qui
        *définissent le couple* (INV-017) — permettant à un porteur du
        seul group_derogation_request de détourner une dérogation active
        créée par un tiers vers un couple jamais justifié, sans jamais
        passer par create() ni action_confirm()."""
        env_auth = self.env(user=self.user_authorize)
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Justification légitime, revue UNIQUEMENT "
                "pour le couple (product_fish, loc_zone_produce).",
            }
        )
        self.assertEqual(derog.state, "active")

        uom_unit = self.env.ref("uom.product_uom_unit")
        tmpl_other = self.env["product.template"].create(
            {
                "name": "Other Product (F-3 hijack target)",
                "type": "consu",
                "uom_id": uom_unit.id,
            }
        )
        product_other = tmpl_other.product_variant_id
        loc_other = self.env["stock.location"].create(
            {
                "name": "Other Location (F-3 hijack target)",
                "location_id": self.loc_root.location_id.id,
                "usage": "internal",
            }
        )

        # request-only : jamais autorisé à créer une dérogation active
        # seul (test_13), ne doit pas non plus pouvoir en détourner une
        # existante par write() direct — c'est exactement le contournement
        # latéral décrit en section 2 du rapport de sécurité.
        derog_as_request_only = derog.with_user(self.user_request_only)
        with self.assertRaises(ValidationError):
            derog_as_request_only.write({"product_id": product_other.id})
        with self.assertRaises(ValidationError):
            derog_as_request_only.write({"location_id": loc_other.id})
        with self.assertRaises(ValidationError):
            derog_as_request_only.write(
                {"pallet_ref": f"wms.pallet,{derog.id}"}
            )

        # Pas d'écriture partielle : la dérogation d'origine reste intacte
        # après chaque échec, et continue de couvrir uniquement son couple
        # d'origine.
        derog.invalidate_recordset()
        self.assertEqual(derog.product_id, self.product_fish)
        self.assertEqual(derog.location_id, self.loc_zone_produce)
        self.assertFalse(derog.pallet_ref)
        move = self._make_move(self.product_fish, self.loc_zone_produce)
        self.assertTrue(move)

    def test_31_unlink_always_refused(self):
        env_auth = self.env(user=self.user_authorize)
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Test suppression refusée.",
            }
        )
        with self.assertRaises(ValidationError):
            derog.unlink()

    def test_32_cancel_state_is_the_sanctioned_removal_path(self):
        env_auth = self.env(user=self.user_authorize)
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Test annulation.",
            }
        )
        derog.action_cancel()
        self.assertEqual(derog.state, "cancelled")
        with self.assertRaises(ValidationError):
            self._make_move(self.product_fish, self.loc_zone_produce)

    def test_33_two_concurrent_active_derogations_same_couple_tolerated(self):
        env_auth = self.env(user=self.user_authorize)
        d1 = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Première dérogation concurrente.",
            }
        )
        d2 = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Seconde dérogation concurrente, même couple.",
            }
        )
        self.assertEqual(d1.state, "active")
        self.assertEqual(d2.state, "active")
        move = self._make_move(self.product_fish, self.loc_zone_produce)
        self.assertTrue(move)

    def test_34_user_removed_from_group_keeps_existing_derogation_valid(self):
        env_auth = self.env(user=self.user_authorize)
        env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Avant retrait du groupe.",
            }
        )
        request_group = self.env.ref("wms_security.group_derogation_request")
        authorize_group = self.env.ref("wms_security.group_derogation_authorize")
        self.user_authorize.write(
            {"group_ids": [(3, authorize_group.id), (3, request_group.id)]}
        )
        # Existing derogation still opens the couple even though its author
        # has since lost the right to create a new one.
        move = self._make_move(self.product_fish, self.loc_zone_produce)
        self.assertTrue(move)
        with self.assertRaises(AccessError):
            self.env(user=self.user_authorize)["wms.zone.derogation"].create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_compatible.id,
                    "justification": "Ne devrait plus être permis.",
                }
            )

    def test_35_location_recategorised_after_derogation_still_covered(self):
        """Cas limite : la chambre change de catégorie après coup — la
        dérogation reste active et continue d'ouvrir le (nouveau) couple
        incompatible, sans qu'il faille la recréer."""
        env_auth = self.env(user=self.user_authorize)
        env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_compatible.id,
                "justification": "Avant recatégorisation de la chambre.",
            }
        )
        self.loc_compatible.wms_zone_category_id = self.cat_produce  # now incompatible
        move = self._make_move(self.product_fish, self.loc_compatible)
        self.assertTrue(move)

    def test_36_no_pallet_raw_stock_move_unaffected(self):
        """Un mouvement sans palette suit exactement le même chemin
        produit+emplacement — cette suite entière n'utilise que des
        mouvements sans colis, ce test le documente explicitement."""
        with self.assertRaises(ValidationError):
            self._make_move(self.product_fish, self.loc_zone_produce)
        env_auth = self.env(user=self.user_authorize)
        env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Dérogation article seul, sans palette.",
            }
        )
        move = self._make_move(self.product_fish, self.loc_zone_produce)
        self.assertTrue(move)


class TestZoneDerogationCancelRights(TestZoneDerogationBase):
    """Cancelling an active derogation lifts its flag and its daily alert while
    the product stays in the incompatible zone: only a user allowed to authorise
    may do it, under the same two-hands regime as the authorisation."""

    def _create(self, user, justification):
        return self.env(user=user)["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": justification,
            }
        )

    def test_operator_cannot_cancel_an_active_derogation(self):
        derog = self._create(self.user_coordinateur, "Active, granted by the coordinator.")
        self.assertEqual(derog.state, "active")
        for operator in (self.user_cariste, self.user_request_only):
            as_operator = derog.with_user(operator)
            with self.assertRaises(AccessError):
                as_operator.action_cancel()
            with self.assertRaises(ValidationError):
                as_operator.write({"state": "cancelled"})
            self.assertFalse(as_operator.can_cancel)
        derog.invalidate_recordset()
        self.assertEqual(derog.state, "active")
        self.assertTrue(derog.is_flagged)

    def test_authorizer_cancels_an_active_derogation(self):
        derog = self._create(self.user_authorize, "Active, cancelled by another authoriser.")
        as_coordinator = derog.with_user(self.user_coordinateur)
        as_coordinator.action_cancel()
        self.assertEqual(derog.state, "cancelled")
        self.assertFalse(derog.is_flagged)
        active = self._create(self.user_authorize, "Still active, cancel shown to authoriser.")
        self.assertTrue(active.with_user(self.user_coordinateur).can_cancel)

    def test_two_hands_requester_cannot_cancel_the_derogation_he_requested(self):
        self.env.company.wms_derogation_two_hands = True
        derog = self._create(self.user_authorize, "Two hands: requested by an authoriser.")
        derog.with_user(self.user_coordinateur).action_confirm()
        self.assertEqual(derog.state, "active")
        as_requester = derog.with_user(self.user_authorize)
        with self.assertRaises(AccessError):
            as_requester.action_cancel()
        self.assertEqual(derog.state, "active")
        self.assertFalse(as_requester.can_cancel)
        derog.with_user(self.user_coordinateur).action_cancel()
        self.assertEqual(derog.state, "cancelled")

    def test_requester_cancels_his_own_draft_only(self):
        draft = self._create(self.user_cariste, "Draft the operator withdraws.")
        self.assertEqual(draft.state, "draft")
        with self.assertRaises(AccessError):
            draft.with_user(self.user_request_only).action_cancel()
        as_requester = draft.with_user(self.user_cariste)
        as_requester.action_cancel()
        self.assertEqual(draft.state, "cancelled")
        pending = self._create(self.user_cariste, "Draft whose cancel button the requester sees.")
        self.assertTrue(pending.with_user(self.user_cariste).can_cancel)
        self.assertFalse(pending.with_user(self.user_request_only).can_cancel)
        # An authoriser still turns down someone else's draft by cancelling it.
        other = self._create(self.user_request_only, "Draft the coordinator turns down.")
        other.with_user(self.user_coordinateur).action_cancel()
        self.assertEqual(other.state, "cancelled")


class TestZoneDerogationAlertCron(TestZoneDerogationBase):
    def test_40_daily_alert_creates_activity_on_active_derogation_inv018(self):
        env_auth = self.env(user=self.user_authorize)
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Doit apparaître dans l'alerte quotidienne (INV-018).",
            }
        )
        self.assertTrue(derog.is_flagged)
        self.env["wms.zone.derogation"].action_run_derogation_alert()
        activity = self.env["mail.activity"].search(
            [("res_model", "=", "wms.zone.derogation"), ("res_id", "=", derog.id)]
        )
        self.assertTrue(activity)
        # Idempotent: a second run does not duplicate the activity.
        self.env["wms.zone.derogation"].action_run_derogation_alert()
        activity_after = self.env["mail.activity"].search(
            [("res_model", "=", "wms.zone.derogation"), ("res_id", "=", derog.id)]
        )
        self.assertEqual(len(activity), len(activity_after))

    def test_40b_daily_alert_summary_gives_the_requester_day(self):
        """Activée le 30/11 à 20:00 UTC, la dérogation date du 01/12 pour un
        demandeur à Tokyo (UTC+9) : l'alerte qui lui est assignée donne son
        jour, quel que soit le fuseau du cron qui l'écrit."""
        requester = new_test_user(
            self.env,
            login="wms_derog_authorize_tokyo",
            groups="stock.group_stock_user,wms_security.group_derogation_authorize",
            tz="Asia/Tokyo",
        )
        with self.mock_datetime_and_now("2026-11-30 20:00:00"):
            derog = self.env(user=requester)["wms.zone.derogation"].create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "Jour du demandeur dans l'alerte (fin de mois).",
                }
            )
        self.assertEqual(derog.state, "active")
        self.env["wms.zone.derogation"].with_context(
            tz="UTC"
        ).action_run_derogation_alert()
        summary = self._alerts(derog).summary
        self.assertIn("2026-12-01", summary)
        self.assertNotIn("2026-11-30", summary)

    def _alerts(self, derog):
        return self.env["mail.activity"].search(
            [("res_model", "=", "wms.zone.derogation"), ("res_id", "=", derog.id)]
        )

    def test_41_regularized_and_confirmed_move_no_longer_alerted(self):
        env_auth = self.env(user=self.user_authorize)
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self._fish_in_zone().id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Sera régularisée avant le cron.",
            }
        )
        derog.corrective_dest_location_id = self.loc_compatible
        derog.action_plan_corrective_transfer()
        # Planned only: the goods are still in the wrong zone, the alert fires.
        self.assertEqual(derog.state, "active")
        self.env["wms.zone.derogation"].action_run_derogation_alert()
        self.assertTrue(self._alerts(derog))
        self._alerts(derog).unlink()
        derog.corrective_picking_id.button_validate()
        self.assertEqual(derog.state, "regularized")
        self.env["wms.zone.derogation"].action_run_derogation_alert()
        self.assertFalse(self._alerts(derog))


class TestZoneDerogationCorrectiveTransfer(TestZoneDerogationBase):
    def test_50_flow012_corrective_transfer_regularizes_and_untags_on_done(self):
        env_auth = self.env(user=self.user_authorize)
        fish = self._fish_in_zone()
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "FLOW-012 : transfert correctif.",
            }
        )
        self.assertTrue(derog.is_flagged)
        derog.corrective_dest_location_id = self.loc_compatible
        action = derog.action_plan_corrective_transfer()
        # Planning alone neither regularizes nor clears the tag (FLOW-012).
        self.assertEqual(derog.state, "active")
        self.assertTrue(derog.is_flagged)
        picking = derog.corrective_picking_id
        self.assertTrue(picking)
        self.assertEqual(action["res_model"], "stock.picking")
        self.assertEqual(action["res_id"], picking.id)
        warehouse = self.loc_zone_produce.warehouse_id
        self.assertRecordValues(
            picking,
            [
                {
                    "picking_type_id": warehouse.int_type_id.id,
                    "location_id": self.loc_zone_produce.id,
                    "location_dest_id": self.loc_compatible.id,
                    "origin": derog.display_name,
                }
            ],
        )
        self.assertEqual(derog.corrective_move_id, picking.move_ids)
        # The whole stock under the derogated location, not a single unit.
        self.assertRecordValues(
            picking.move_ids,
            [{"product_id": fish.id, "product_uom_qty": 10.0, "quantity": 10.0}],
        )
        # A stock user without any derogation right (read only on the
        # derogation) validates: the regularization follows all the same.
        picking.with_user(self.user_no_group).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(derog.state, "regularized")
        derog.invalidate_recordset(["is_flagged"])
        self.assertFalse(derog.is_flagged)
        self.assertEqual(
            fish.with_context(location=self.loc_compatible.id).qty_available, 10.0
        )

    def test_51_corrective_transfer_rejects_incompatible_destination(self):
        env_auth = self.env(user=self.user_authorize)
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Chambre corrective refusée car elle-même incompatible.",
            }
        )
        derog.corrective_dest_location_id = self.loc_zone_produce
        with self.assertRaises(ValidationError):
            derog.action_plan_corrective_transfer()

    def test_52_open_corrective_transfer_blocks_a_second_one(self):
        env_auth = self.env(user=self.user_authorize)
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self._fish_in_zone().id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Un seul transfert correctif ouvert à la fois.",
                "corrective_dest_location_id": self.loc_compatible.id,
            }
        )
        derog.action_plan_corrective_transfer()
        first = derog.corrective_picking_id
        with self.assertRaises(ValidationError):
            derog.action_plan_corrective_transfer()
        first.action_cancel()
        derog.action_plan_corrective_transfer()
        self.assertNotEqual(derog.corrective_picking_id, first)
        self.assertEqual(derog.state, "active")

    def _derogation(self, product):
        return self.env(user=self.user_authorize)["wms.zone.derogation"].create(
            {
                "product_id": product.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Transfert correctif en plusieurs fois.",
                "corrective_dest_location_id": self.loc_compatible.id,
            }
        )

    def _planned_derogation(self):
        derog = self._derogation(self._fish_in_zone())
        derog.action_plan_corrective_transfer()
        return derog, derog.corrective_picking_id

    def _validate_four_of_ten(self, picking, cancel_backorder=False):
        """Ten units asked, four carried: the rest goes to a backorder, or is
        dropped with ``cancel_backorder``."""
        move = picking.move_ids
        self.assertEqual(move.product_uom_qty, 10.0)
        move.quantity = 4.0
        move.picked = True
        picking.with_context(cancel_backorder=cancel_backorder)._action_done()
        self.assertEqual(picking.state, "done")

    def _assert_still_active(self, derog):
        self.assertEqual(derog.state, "active")
        derog.invalidate_recordset(["is_flagged"])
        self.assertTrue(derog.is_flagged)

    def test_53_partial_validation_regularizes_only_with_its_backorder(self):
        derog, picking = self._planned_derogation()
        self._validate_four_of_ten(picking)
        backorder = picking.backorder_ids
        self.assertTrue(backorder)
        self._assert_still_active(derog)
        self.assertTrue(derog.corrective_transfer_open)
        with self.assertRaises(ValidationError):
            derog.action_plan_corrective_transfer()
        self.assertEqual(backorder.move_ids.quantity, 6.0)
        backorder.move_ids.picked = True
        backorder._action_done()
        self.assertEqual(derog.state, "regularized")

    def test_54_cancelled_backorder_leaves_the_derogation_active(self):
        derog, picking = self._planned_derogation()
        self._validate_four_of_ten(picking)
        picking.backorder_ids.action_cancel()
        self._assert_still_active(derog)
        # Done but incomplete: a new transfer may carry the rest.
        self.assertFalse(derog.corrective_transfer_open)
        derog.action_plan_corrective_transfer()
        self.assertNotEqual(derog.corrective_picking_id, picking)

    def test_55_rest_dropped_without_backorder_leaves_the_derogation_active(self):
        derog, picking = self._planned_derogation()
        self._validate_four_of_ten(picking, cancel_backorder=True)
        self.assertFalse(picking.backorder_ids)
        self._assert_still_active(derog)

    def test_56_cancelled_first_move_with_another_open_blocks_a_new_plan(self):
        derog, picking = self._planned_derogation()
        other = self.env["stock.move"].create(
            {
                "product_id": derog.product_id.id,
                "product_uom_qty": 1.0,
                "uom_id": derog.product_id.uom_id.id,
                "location_id": self.loc_zone_produce.id,
                "location_dest_id": self.loc_compatible.id,
                "picking_id": picking.id,
            }
        )
        other._action_confirm(merge=False)
        derog.corrective_move_id._action_cancel()
        self.assertEqual(derog.corrective_move_id.state, "cancel")
        self.assertNotIn(picking.state, ("done", "cancel"))
        with self.assertRaises(ValidationError):
            derog.action_plan_corrective_transfer()

    def test_57_no_stock_under_the_location_is_refused(self):
        derog = self._derogation(self.product_fish)  # not stored in stock
        with self.assertRaises(ValidationError):
            derog.action_plan_corrective_transfer()
        self.assertFalse(derog.corrective_move_id)

    def test_58_stock_reserved_by_another_transfer_is_refused(self):
        fish = self._fish_in_zone()
        other = self.env["stock.move"].create(
            {
                "product_id": fish.id,
                "product_uom_qty": 3.0,
                "uom_id": fish.uom_id.id,
                "location_id": self.loc_zone_produce.id,
                "location_dest_id": self.loc_compatible.id,
            }
        )
        other._action_confirm()
        other._action_assign()
        self.assertEqual(other.quantity, 3.0)
        derog = self._derogation(fish)
        with self.assertRaisesRegex(ValidationError, "reserved by another transfer"):
            derog.action_plan_corrective_transfer()
        self.assertFalse(derog.corrective_move_id)

    def test_59_goods_in_a_package_that_is_no_pallet_are_carried_out(self):
        """Goods of the product in a package that is no pallet are in the
        derogation's scope: taken out of their package and carried out, and
        the derogation is regularized only once they have left too."""
        fish = self._fish_in_zone()
        package = self.env["stock.package"].create({"name": "CARTON-DEROG-59"})
        self.env["stock.quant"]._update_available_quantity(
            fish, self.loc_zone_produce, 7.0, package_id=package
        )
        derog = self._derogation(fish)
        derog.action_plan_corrective_transfer()
        picking = derog.corrective_picking_id
        self.assertEqual(picking.move_ids.product_uom_qty, 17.0)
        self.assertEqual(
            sorted(picking.move_line_ids.mapped("quantity")), [7.0, 10.0]
        )
        picking.button_validate()

        self.assertEqual(derog.state, "regularized")
        self.assertFalse(package.quant_ids.filtered("quantity"))

    def test_60_cancelled_extra_move_does_not_hold_back_regularization(self):
        """A move cancelled on the corrective transfer does not keep the
        derogation active once its goods have left the zone."""
        derog = self._derogation(self._fish_in_zone())
        derog.action_plan_corrective_transfer()
        picking = derog.corrective_picking_id
        extra = self.env["stock.move"].create(
            {
                "product_id": self.product_fish.id,
                "product_uom_qty": 1.0,
                "uom_id": self.product_fish.uom_id.id,
                "location_id": picking.location_id.id,
                "location_dest_id": picking.location_dest_id.id,
                "picking_id": picking.id,
            }
        )
        extra._action_cancel()
        picking.button_validate()

        self.assertEqual(picking.state, "done")
        self.assertEqual(extra.state, "cancel")
        self.assertEqual(derog.state, "regularized")


class TestZoneDerogationCompany(TestZoneDerogationBase):
    """La société d'une dérogation se fixe à sa création, comme l'emplacement
    qu'elle couvre : la règle des sociétés ne filtre qu'avant l'écriture, et
    une dérogation active passée à une autre société sortait l'alerte
    sanitaire de la sienne."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société B dérogation"})
        cls.authorizer_a = new_test_user(
            cls.env,
            login="wms_derog_authorize_company_a",
            groups="stock.group_stock_user,wms_security.group_derogation_authorize",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
        )
        cls.authorizer_ab = new_test_user(
            cls.env,
            login="wms_derog_authorize_company_ab",
            groups="stock.group_stock_user,wms_security.group_derogation_authorize",
            company_id=cls.company_a.id,
            company_ids=[Command.set((cls.company_a | cls.company_b).ids)],
        )

    def _active(self):
        derog = self.env(user=self.authorizer_a)["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Société fixée à la création.",
            }
        )
        self.assertEqual((derog.state, derog.company_id), ("active", self.company_a))
        return derog

    def test_company_of_a_derogation_cannot_change(self):
        derog = self._active()
        with self.assertRaises(ValidationError):
            derog.with_user(self.authorizer_a).write({"company_id": self.company_b.id})
        # Pas plus pour qui travaille dans les deux sociétés.
        with self.assertRaises(ValidationError):
            derog.with_user(self.authorizer_ab).with_context(
                allowed_company_ids=(self.company_a | self.company_b).ids
            ).write({"company_id": self.company_b.id})
        derog.invalidate_recordset()
        self.assertEqual(derog.company_id, self.company_a)
        self.assertTrue(derog.is_flagged)

    def test_write_keeping_the_company_is_accepted(self):
        derog = self._active()
        # La justification se fige à la confirmation : le champ écrit avec la
        # société est la chambre corrective visée, modifiable sur une active.
        derog.with_user(self.authorizer_a).write(
            {
                "company_id": self.company_a.id,
                "corrective_dest_location_id": self.loc_compatible.id,
            }
        )
        self.assertEqual(derog.corrective_dest_location_id, self.loc_compatible)

    def test_superuser_keeps_the_company_of_the_location(self):
        # Créée par l'utilisateur, elle porte son environnement : reprise en
        # superutilisateur. L'emplacement, fixé à la création, reste dans la
        # société A : la dérogation ne passe pas dans la société B.
        derog = self._active().with_env(self.env)
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            derog.write({"company_id": self.company_b.id})
        derog.invalidate_recordset()
        self.assertEqual(derog.company_id, self.company_a)

    def _location_b(self):
        return self.env["stock.warehouse"].search(
            [("company_id", "=", self.company_b.id)], limit=1
        ).lot_stock_id

    def test_location_of_another_company_is_refused(self):
        """Même pour qui travaille dans les deux sociétés, une dérogation de la
        société A ne vise pas un emplacement de la société B."""
        env_ab = self.env(
            user=self.authorizer_ab,
            context=dict(
                self.env.context, allowed_company_ids=(self.company_a | self.company_b).ids
            ),
        )
        location_b = self._location_b()
        self.assertTrue(location_b)
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            env_ab["wms.zone.derogation"].create(
                {
                    "product_id": self.product_fish.id,
                    "location_id": location_b.id,
                    "company_id": self.company_a.id,
                    "justification": "Emplacement d'une autre société.",
                }
            )
        derog = self._active()
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            derog.with_env(env_ab).write({"corrective_dest_location_id": location_b.id})


class TestZoneDerogationWizard(TestZoneDerogationBase):
    def test_60_wizard_creates_derogation_and_warns_explicitly(self):
        env_auth = self.env(user=self.user_authorize)
        wizard = env_auth["wms.zone.derogation.wizard"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Créé via l'assistant.",
            }
        )
        self.assertTrue(wizard.warning_message)
        self.assertIn(self.cat_fish.name, wizard.warning_message)
        self.assertIn(self.cat_produce.name, wizard.warning_message)
        action = wizard.action_confirm()
        self.assertEqual(action["res_model"], "wms.zone.derogation")
        derog = self.env["wms.zone.derogation"].browse(action["res_id"])
        self.assertEqual(derog.state, "active")
        move = self._make_move(self.product_fish, self.loc_zone_produce)
        self.assertTrue(move)

    def test_61_wizard_without_justification_blocked_at_model_level(self):
        env_auth = self.env(user=self.user_authorize)
        wizard = env_auth["wms.zone.derogation.wizard"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": " ",
            }
        )
        with self.assertRaises(ValidationError):
            wizard.action_confirm()

    def test_63_wizard_warns_on_a_position_of_a_forbidden_zone(self):
        """Un emplacement sans catégorie d'une zone interdite avertit comme
        la zone : l'assistant lit les zones du contrôle du mouvement."""
        position = self.env["stock.location"].create(
            {
                "name": "Position (derogation)",
                "location_id": self.loc_zone_produce.id,
                "usage": "internal",
            }
        )
        compatible_position = self.env["stock.location"].create(
            {
                "name": "Position compatible (derogation)",
                "location_id": self.loc_compatible.id,
                "usage": "internal",
            }
        )
        self.assertFalse(position.wms_zone_category_id)
        Wizard = self.env(user=self.user_authorize)["wms.zone.derogation.wizard"]
        wizard = Wizard.create(
            {
                "product_id": self.product_fish.id,
                "location_id": position.id,
                "justification": "Position d'une zone interdite.",
            }
        )
        self.assertTrue(wizard.warning_message)
        self.assertIn(self.cat_fish.name, wizard.warning_message)
        self.assertIn(self.cat_produce.name, wizard.warning_message)
        self.assertIn(self.loc_zone_produce.display_name, wizard.warning_message)
        wizard.location_id = compatible_position
        self.assertFalse(wizard.warning_message)

    def test_64_derogation_is_named_by_its_couple_and_day(self):
        env_auth = self.env(user=self.user_authorize)
        derog = env_auth["wms.zone.derogation"].create(
            {
                "product_id": self.product_fish.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Nom lisible.",
            }
        )
        name = derog.display_name
        self.assertNotIn("wms.zone.derogation", name)
        self.assertIn(self.product_fish.display_name, name)
        self.assertIn(self.loc_zone_produce.display_name, name)
        day = fields.Datetime.context_timestamp(derog, derog.derogation_datetime)
        # Le jour au format de la langue du lecteur, pas en ISO (recette client
        # du 24 octobre 2026).
        self.env["res.lang"]._activate_lang("fr_FR")
        french = derog.with_context(lang="fr_FR").display_name
        self.assertTrue(french.endswith(" — " + day.strftime("%d/%m/%Y")), french)

    def test_62_wizard_button_gated_like_its_model(self):
        """Le bouton de l'assistant n'est offert qu'aux profils que l'ACL autorise.

        L'assistant s'ouvre depuis la liste des dérogations, plus depuis un
        menu. Sans filtre de groupe, le bouton s'afficherait pour tout
        utilisateur du stock et ne produirait qu'une erreur d'accès — un bouton
        visible doit mener quelque part.
        """
        action = self.env.ref("wms_zone_constraint.action_wms_zone_derogation_wizard")
        arch = self.env.ref(
            "wms_zone_constraint.view_wms_zone_derogation_list"
        )._get_combined_arch()
        buttons = [
            button
            for button in arch.xpath("//header/button[@type='action']")
            if button.get("name") == str(action.id)
        ]
        self.assertEqual(len(buttons), 1, "la liste n'offre pas l'assistant")
        button_groups = self.env["res.groups"].browse(
            self.env.ref(xmlid).id
            for xmlid in filter(None, (buttons[0].get("groups") or "").split(","))
        )
        self.assertTrue(
            button_groups,
            "le bouton de l'assistant est visible par tous alors que son ACL refuse",
        )
        acl_groups = (
            self.env["ir.access"]
            .search(
                [
                    ("model_id.model", "=", "wms.zone.derogation.wizard"),
                    ("for_read", "=", True),
                    ("kind", "=", "permission"),
                ]
            )
            .group_id
        )
        self.assertEqual(
            set(button_groups.ids),
            set(acl_groups.ids),
            "le filtre du bouton doit refléter exactement les profils de l'ACL",
        )


@tagged("post_install", "-at_install")
class TestZoneDerogationPalletOptional(TestZoneDerogationBase):
    """wms_pallet n'est pas une dépendance de ce module (voir le docstring
    d'architecture dans models/wms_zone_derogation.py) : ces tests
    s'auto-neutralisent proprement (skip, jamais erreur) si wms_pallet
    n'est pas installé dans la base de test — c'est la preuve vivante du
    Test Requirement n°7 (rester installable sans wms_pallet)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pallet = False
        if "wms.pallet" not in cls.env:
            return
        dimension = cls.env["wms.pallet.dimension"].search([], limit=1)
        if not dimension:
            dimension = cls.env["wms.pallet.dimension"].create(
                {
                    "name": "Test dim (derogation)",
                    "length_mm": 1200,
                    "width_mm": 800,
                    "height_mm": 1500,
                }
            )
        partner = cls.env["res.partner"].create({"name": "Client test dérogation"})
        cls.pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": partner.id,
                "product_id": cls.product_fish.id,
                "carton_qty": 10,
                "dimension_id": dimension.id,
            }
        )

    def test_70_pallet_specific_derogation_does_not_leak_to_product_level(self):
        if "wms.pallet" not in self.env:
            self.skipTest("wms_pallet not installed in this database")
        env_auth = self.env(user=self.user_authorize)
        env_auth["wms.zone.derogation"].create(
            {
                "pallet_ref": f"wms.pallet,{self.pallet.id}",
                "location_id": self.loc_zone_produce.id,
                "justification": "Dérogation spécifique à cette palette (INV-017).",
            }
        )
        # A raw (no-package) move for the SAME product is still refused: a
        # pallet-scoped derogation must never widen into a product-wide one.
        # The header passes provisionally (no pallet known there); the line,
        # created at reservation, has no pallet and is refused.
        move = self._make_move(self.product_fish, self.loc_zone_produce)
        with self.assertRaises(ValidationError):
            # With wms_picking_strategy installed, the confirmation itself
            # reserves, and the line is refused there.
            move._action_confirm()
            move._action_assign()

    def test_71_couple_constraint_rejects_both_pallet_and_product(self):
        if "wms.pallet" not in self.env:
            self.skipTest("wms_pallet not installed in this database")
        with self.assertRaises(Exception):
            self.env["wms.zone.derogation"].sudo().create(
                {
                    "pallet_ref": f"wms.pallet,{self.pallet.id}",
                    "product_id": self.product_fish.id,
                    "location_id": self.loc_zone_produce.id,
                    "justification": "Ne doit jamais porter les deux à la fois (INV-017).",
                }
            )

    def test_72_wizard_creates_a_pallet_derogation(self):
        """L'assistant renseigné d'une palette crée la dérogation de cette
        palette, sa référence stockée sous la forme « wms.pallet,<id> »."""
        if "wms.pallet" not in self.env:
            self.skipTest("wms_pallet not installed in this database")
        pallet_ref = f"wms.pallet,{self.pallet.id}"
        env_auth = self.env(user=self.user_authorize)
        wizard = env_auth["wms.zone.derogation.wizard"].create(
            {
                "pallet_ref": pallet_ref,
                "location_id": self.loc_zone_produce.id,
                "justification": "Dérogation d'une palette par l'assistant.",
            }
        )
        action = wizard.action_confirm()
        derog = self.env["wms.zone.derogation"].browse(action["res_id"])
        self.assertEqual(derog.state, "active")
        self.assertEqual(derog.pallet_ref, self.pallet)
        self.assertFalse(derog.product_id)
        self.assertEqual(
            self.env["wms.zone.derogation"].search([("pallet_ref", "=", pallet_ref)]),
            derog,
        )
        self.assertIn(self.pallet.display_name, derog.display_name)
