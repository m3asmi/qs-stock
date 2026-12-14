# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged


def _wms_category_vals(env):
    """Catégorie ONSSA, uniquement là où le champ existe.

    Le champ vient de wms_zone_constraint et devient obligatoire avec wms_onssa_ma ;
    aucun des deux n'est une dépendance de ce module, d'où la double garde.
    """
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref(
        "wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False
    )
    return {"wms_zone_category_id": category.id} if category else {}


# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
@tagged("at_install", "-post_install")
class TestWmsReceptionValuation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        # Ensure a known rate
        cls.company.wms_taux_assurance = 0.17
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.picking_type_in = cls.env["stock.picking.type"].search(
            [
                ("warehouse_id", "=", cls.warehouse.id),
                ("code", "=", "incoming"),
            ],
            limit=1,
        )
        cls.picking_type_out = cls.env["stock.picking.type"].search(
            [
                ("warehouse_id", "=", cls.warehouse.id),
                ("code", "=", "outgoing"),
            ],
            limit=1,
        )
        # Create a storable product explicitly so the test is DB-independent
        cls.product = cls.env["product.product"].create(
            {
                "name": "Test Product",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        # 3PL : réceptions et livraisons appartiennent à un client propriétaire.
        cls.owner = cls.env["res.partner"].create({"name": "Client Valorisation"})

    def _create_incoming_picking(self, valeur_declaree=100.0):
        """Create an incoming picking with given declared value."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_in.id,
                "owner_id": self.owner.id,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.stock_location.id,
                "wms_valeur_declaree": valeur_declaree,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier_location.id,
                            "location_dest_id": self.stock_location.id,
                        },
                    )
                ],
            }
        )
        return picking

    def _create_outgoing_picking(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "owner_id": self.owner.id,
                "location_id": self.stock_location.id,
                "location_dest_id": self.customer_location.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.stock_location.id,
                            "location_dest_id": self.customer_location.id,
                        },
                    )
                ],
            }
        )
        return picking

    def test_compute_montant_assurance(self):
        """wms_montant_assurance = valeur_declaree * taux / 100"""
        picking = self._create_incoming_picking(valeur_declaree=1000.0)
        # taux = 0.17 → montant = 1000 * 0.17 / 100 = 1.70
        self.assertAlmostEqual(picking.wms_montant_assurance, 1.70, places=4)

    def test_compute_montant_assurance_small_value(self):
        """When declared value is small positive, assurance scales accordingly."""
        picking = self._create_incoming_picking(valeur_declaree=200.0)
        # taux = 0.17 → montant = 200 * 0.17 / 100 = 0.34
        self.assertAlmostEqual(picking.wms_montant_assurance, 0.34, places=4)

    def test_compute_reflects_rate_change(self):
        """Changing company rate updates computed field."""
        picking = self._create_incoming_picking(valeur_declaree=2000.0)
        self.company.wms_taux_assurance = 1.0
        picking.invalidate_recordset()
        self.assertAlmostEqual(picking.wms_montant_assurance, 20.0, places=4)
        self.company.wms_taux_assurance = 0.17

    def test_create_receipt_default_value_allowed(self):
        """Creating an incoming picking with default wms_valeur_declaree=0 must succeed
        (draft state)."""
        # After fix: draft pickings are exempt from the constraint
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_in.id,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.stock_location.id,
                "wms_valeur_declaree": 0.0,
            }
        )
        self.assertEqual(picking.state, "draft")

    def test_validate_incoming_requires_declared_value(self):
        """Writing valeur_declaree=0 on a confirmed (non-draft) incoming raises ValidationError."""
        picking = self._create_incoming_picking(valeur_declaree=500.0)
        # Move out of draft so constraint fires
        picking.action_confirm()
        with self.assertRaises(ValidationError):
            picking.wms_valeur_declaree = 0.0

    def test_confirm_incoming_requires_declared_value(self):
        """Confirmer une réception à valeur nulle est refusé (INV-089).

        Le refus est porté par `action_confirm()`, qui garde le passage
        brouillon → confirmé. `state` ne figure volontairement plus dans
        `@api.constrains` (voir `_check_wms_valeur_declaree`) : la règle y
        était rejouée à chaque recalcul d'état et une réception héritée sans
        valeur suffisait à interrompre le planificateur de stock global.
        Le garde-fou de `button_validate()` (UserError) reste la défense en
        profondeur, et la contrainte couvre toujours l'écriture directe d'une
        valeur nulle sur une réception déjà confirmée.
        """
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_in.id,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.stock_location.id,
                "wms_valeur_declaree": 0.0,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier_location.id,
                            "location_dest_id": self.stock_location.id,
                        },
                    )
                ],
            }
        )
        with self.assertRaises(ValidationError) as caught:
            picking.action_confirm()
        self.assertIn("valeur déclarée", str(caught.exception))

    def test_validate_incoming_with_declared_value_succeeds(self):
        """button_validate on incoming picking with valeur_declaree>0 does not raise."""
        picking = self._create_incoming_picking(valeur_declaree=500.0)
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.quantity = 1.0
            ml.owner_id = self.owner
        try:
            picking.button_validate()
        except UserError as e:
            self.fail("button_validate raised UserError unexpectedly: %s" % e)

    def test_outgoing_picking_no_constraint(self):
        """button_validate on outgoing picking with valeur_declaree=0 does not raise."""
        # First receive some stock
        incoming = self._create_incoming_picking(valeur_declaree=100.0)
        incoming.action_confirm()
        incoming.action_assign()
        for ml in incoming.move_line_ids:
            ml.quantity = 1.0
            ml.owner_id = self.owner
        incoming.button_validate()

        # Now create outgoing
        picking = self._create_outgoing_picking()
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.quantity = 1.0
        # valeur_declaree is 0 (default) — should NOT raise
        try:
            picking.button_validate()
        except UserError as e:
            self.fail("Outgoing picking raised UserError unexpectedly: %s" % e)

    def test_legacy_zero_value_does_not_break_state_recompute(self):
        """Une réception héritée sans valeur déclarée ne casse pas le recalcul d'état.

        Le champ est devenu calculé/stocké en 19.0.2.0.0 sans backfill : sur une
        base existante, la colonne reste NULL pour les réceptions déjà sorties du
        brouillon. Tant que `state` figurait dans `@api.constrains`, chaque
        recalcul d'état de ces lignes relevait une ValidationError — et comme le
        planificateur de stock recalcule l'état de tous les mouvements dans une
        seule transaction, une seule ligne interrompait le planificateur pour la
        base entière.
        """
        picking = self._create_incoming_picking(valeur_declaree=500.0)
        picking.action_confirm()

        # Reproduire la forme héritée : colonne NULL sur une réception confirmée.
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE stock_picking SET wms_valeur_declaree = NULL WHERE id = %s",
            (picking.id,),
        )
        picking.invalidate_recordset()
        self.assertNotEqual(picking.state, "draft")
        self.assertFalse(picking.wms_valeur_declaree)

        # Ce que fait le planificateur : réserver, puis recalculer l'état.
        picking.move_ids.sudo()._action_assign()
        picking.move_ids._recompute_state()
        self.env.flush_all()

        # Et la validation d'état elle-même, que l'ORM déclenche après le calcul.
        picking._validate_fields(["state"])

    def test_install_on_existing_receptions_keeps_them_as_they_are(self):
        """Installer le module sur une base qui a des réceptions validées réussit.

        À l'installation, Odoo crée la colonne de la valeur déclarée et initialise
        ses valeurs vides (``Field._init_column_data``) ; sans ``init_storage``, il
        les calcule toutes, puis vérifie la contrainte de valeur positive sur
        chaque réception calculée : une réception validée avant l'installation,
        sans valeur, faisait échouer l'installation (recette client, niveau 1 b).
        """
        picking = self._validated_incoming()
        # Reproduire la réception d'avant l'installation : colonne vide.
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE stock_picking SET wms_valeur_declaree = NULL WHERE id = %s",
            (picking.id,),
        )
        picking.invalidate_recordset()

        # Ce qu'Odoo exécute quand l'installation crée la colonne.
        pickings = self.env["stock.picking"]
        pickings._fields["wms_valeur_declaree"]._init_column_data(pickings)
        self.env.flush_all()

        picking.invalidate_recordset()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.wms_valeur_declaree)

    # Le taux par défaut 0,17 est la donnée de l'exploitant : test_default_taux_assurance
    # est dans la recette du déploiement.

    # ── Écart 13, corollaire réception : la porte de wms_valeur_declaree ──
    # Même traitement que sur wms.pallet : gelée à la validation, sauf profil
    # habilité, et tracée (tracking=True). Elle vaut pour toute réception
    # validée ; ces cas-ci sont ceux sans palette liée (réceptions historiques
    # migrées, flux non palettisés), le cas avec palettes étant couvert par
    # wms_3pl_billing, qui seul sait en fabriquer.

    def _validated_incoming(self, valeur_declaree=500.0):
        picking = self._create_incoming_picking(valeur_declaree=valeur_declaree)
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.quantity = 1.0
            ml.owner_id = self.owner
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        return picking

    def test_unauthorized_write_after_validation_is_refused(self):
        picking = self._validated_incoming()
        self.assertFalse(picking.wms_pallet_ids)
        stranger = self.env["res.users"].create(
            {
                "name": "Magasinier",
                "login": "wms_reception_gate_stranger@example.com",
                "group_ids": [(6, 0, [self.env.ref("stock.group_stock_user").id])],
            }
        )
        with self.assertRaises(UserError) as caught:
            picking.with_user(stranger).write({"wms_valeur_declaree": 1.0})
        self.assertIn("validée", str(caught.exception))

    def test_finance_without_dg_cannot_change_validated_reception_value(self):
        picking = self._validated_incoming()
        finance = self.env["res.users"].create({
            "name": "Finance without DG",
            "login": "wms_reception_finance_no_dg@example.com",
            "group_ids": [(6, 0, [
                self.env.ref("stock.group_stock_user").id,
                self.env.ref("wms_security.group_finance").id,
            ])],
        })
        self.assertTrue(finance.has_group("wms_security.group_tariff_validate"))
        self.assertFalse(finance.has_group(
            "wms_security.group_declared_value_after_validation"
        ))

        with self.assertRaisesRegex(UserError, "Valeur déclarée après validation"):
            picking.with_user(finance).write({"wms_valeur_declaree": 750.0})
        self.assertEqual(picking.wms_valeur_declaree, 500.0)

    def test_authorized_group_can_write_after_validation(self):
        picking = self._validated_incoming()
        authorized = self.env["res.users"].create(
            {
                "name": "Droit valeur déclarée",
                "login": "wms_reception_gate_authorized@example.com",
                "group_ids": [
                    (
                        6,
                        0,
                        [
                            self.env.ref("stock.group_stock_user").id,
                            self.env.ref(
                                "wms_security.group_declared_value_after_validation"
                            ).id,
                        ],
                    )
                ],
            }
        )
        picking.with_user(authorized).write({"wms_valeur_declaree": 750.0})
        self.assertAlmostEqual(picking.wms_valeur_declaree, 750.0, places=2)

    def test_write_before_validation_still_free(self):
        """La fenêtre avant validation reste libre (réceptions historiques,
        flux non palettisés — TASK-055)."""
        picking = self._create_incoming_picking(valeur_declaree=500.0)
        stranger = self.env["res.users"].create(
            {
                "name": "Magasinier avant validation",
                "login": "wms_reception_gate_predraft@example.com",
                "group_ids": [(6, 0, [self.env.ref("stock.group_stock_user").id])],
            }
        )
        picking.with_user(stranger).write({"wms_valeur_declaree": 600.0})
        self.assertAlmostEqual(picking.wms_valeur_declaree, 600.0, places=2)

    def test_authorized_write_after_validation_leaves_chatter_trace(self):
        """Preuve, pas supposition : compte les messages avant/après et
        vérifie que le champ modifié y figure."""
        picking = self._validated_incoming()
        authorized = self.env["res.users"].create(
            {
                "name": "Droit valeur déclarée (trace)",
                "login": "wms_reception_gate_trace@example.com",
                "group_ids": [
                    (
                        6,
                        0,
                        [
                            self.env.ref("stock.group_stock_user").id,
                            self.env.ref(
                                "wms_security.group_declared_value_after_validation"
                            ).id,
                        ],
                    )
                ],
            }
        )
        # `mail.thread.create()` appelle inconditionnellement `_track_discard()`
        # en fin de création, ce qui gèle (« None ») le suivi de cet
        # enregistrement jusqu'au prochain flush du curseur — sans quoi
        # l'écriture qu'on veut prouver ne serait jamais captée. `cr.flush()`
        # (et non `env.flush_all()`, qui ne vide pas la file `precommit`) purge
        # cet état avant l'écriture qu'on observe.
        self.env.cr.flush()
        message_count_before = len(picking.message_ids)
        picking.with_user(authorized).write({"wms_valeur_declaree": 900.0})
        self.env.cr.flush()
        picking.invalidate_recordset()
        messages_after = picking.message_ids
        self.assertGreater(
            len(messages_after),
            message_count_before,
            "Une modification autorisée doit laisser une trace dans le fil.",
        )
        # Odoo 20 écrit le suivi dans le corps du message (« ancien → nouveau
        # (Libellé) ») ; les enregistrements de valeurs suivies n'existent
        # qu'avec le module optionnel mail_tracking.
        label = (
            self.env["ir.model.fields"]
            ._get("stock.picking", "wms_valeur_declaree")
            .field_description
        )
        self.assertIn(
            f"<i>({label})</i>",
            "".join(str(body) for body in messages_after.mapped("body")),
            "Le champ modifié doit apparaître dans les valeurs suivies.",
        )
