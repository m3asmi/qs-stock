# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""TASK-081 — Sélecteur Picking strategy sur le bon de sortie.

Couvre FLOW-086 (FEFO par défaut), FLOW-087 (lot imposé prime sur FEFO),
INV-125 (défaut FEFO) et INV-126 (palette entamée compatible servie avant une
palette pleine), plus les cas limites et régressions des Test Requirements de la tâche.
"""

from datetime import date

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged


# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
@tagged("at_install", "-post_install")
class TestWmsPickingStrategy(TransactionCase):
    @classmethod
    def _wms_disable_tier_validation(cls):
        """Neutraliser les paliers d'approbation posés sur les transferts.

        Même garde que ``wms_pallet``/``wms_3pl_billing`` : ce module ne
        dépend pas de ``wms_picking_workflow``, d'où la vérification de
        présence avant de toucher ``tier.definition``.
        """
        if "tier.definition" not in cls.env:
            return
        cls.env["tier.definition"].search(
            [("model_id.model", "=", "stock.picking")]
        ).unlink()

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_disable_tier_validation()
        cls.owner = cls.env["res.partner"].create({"name": "Client TASK-081"})
        cls.other_owner = cls.env["res.partner"].create(
            {"name": "Autre client TASK-081"}
        )
        category_vals = {"name": "PEC TASK-081"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_081"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.picking_type_out = cls.env.ref("stock.picking_type_out")
        cls.picking_type_in = cls.env.ref("stock.picking_type_in")
        cls.internal_picking_type = cls.env.ref("stock.picking_type_internal")
        cls.other_internal_loc = cls.env["stock.location"].create(
            {
                "name": "Chambre Entame TASK-081",
                "usage": "internal",
                "location_id": cls.stock.id,
            }
        )

    # ------------------------------------------------------------------
    # Fixtures partagées
    # ------------------------------------------------------------------
    def _product(self, name, tracking=False):
        vals = {"name": name, "is_storable": True, "tracking": tracking}
        if "wms_zone_category_id" in self.env["product.product"]._fields:
            vals["wms_zone_category_id"] = self.category.id
        return self.env["product.product"].create(vals)

    def _package_with_quant(self, product, quantity, lot=None, name=None, owner=None):
        package = self.env["stock.package"].create(
            {"name": name or "PACK-%s-%s" % (product.id, quantity)}
        )
        quant_vals = {
            "product_id": product.id,
            "location_id": self.stock.id,
            "quantity": quantity,
            "package_id": package.id,
            # 3PL : le stock appartient au client de la palette.
            "owner_id": (owner or self.owner).id,
        }
        if lot:
            quant_vals["lot_id"] = lot.id
        self.env["stock.quant"].create(quant_vals)
        return package

    def _pallet(self, product, package, carton_qty, owner=None, expiry_date=None, lot=None):
        vals = {
            "owner_id": (owner or self.owner).id,
            "product_id": product.id,
            "sanitary_category_id": self.category.id,
            "carton_qty": carton_qty,
            "dimension_id": self.dimension.id,
            "package_id": package.id,
        }
        if expiry_date is not None or lot is not None:
            line_vals = {"carton_qty": carton_qty}
            if expiry_date is not None:
                line_vals["expiry_date"] = expiry_date
            if lot is not None:
                line_vals["lot_id"] = lot.id
            vals["lot_line_ids"] = [(0, 0, line_vals)]
        pallet = self.env["wms.pallet"].create(vals)
        pallet.state = "stored"
        return pallet

    def _open_pallet_via_internal_transfer(self, product, quantity_out):
        """Ouvrir une palette par une vraie sortie, comme test_pallet_open.py.

        Une sortie via un transfert interne laisse les cartons quitter le
        colis de la palette (``result_package_id`` forcé à ``False``), ce qui
        déclenche le hook d'entame de ``wms_pallet`` — on observe le signal
        applicatif plutôt que d'écrire ``is_open``/``residual_carton_qty`` à
        la main.
        """
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.internal_picking_type.id,
                "location_id": self.stock.id,
                "location_dest_id": self.other_internal_loc.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": quantity_out,
                "location_id": self.stock.id,
                "location_dest_id": self.other_internal_loc.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.move_line_ids.write({"result_package_id": False})
        picking.with_context(skip_backorder=True).button_validate()
        return picking

    def _outbound_picking(
        self,
        product,
        quantity,
        mode=None,
        pallet=None,
        partner=None,
        restrict_lot=None,
        restrict_pallet=None,
    ):
        """Créer et confirmer un bon de sortie.

        ``stock.picking_type_out`` réserve « à la confirmation »
        (``reservation_method='at_confirm'``, réglage natif) : la
        réservation — donc l'orientation de ce module — se déclenche dès
        ``action_confirm()``, avant tout ``action_assign()`` explicite.
        ``restrict_lot`` doit donc être fourni ici, sur le mouvement, plutôt
        qu'écrit après coup.
        """
        vals = {
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": (partner or self.owner).id,
            "owner_id": (partner or self.owner).id,
        }
        if mode is not None:
            vals["wms_picking_strategy"] = mode
        if pallet is not None:
            vals["wms_picking_strategy_pallet_id"] = pallet.id
        picking = self.env["stock.picking"].create(vals)
        move_vals = {
            "picking_id": picking.id,
            "product_id": product.id,
            "uom_id": product.uom_id.id,
            "product_uom_qty": quantity,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
        }
        if restrict_lot is not None:
            move_vals["restrict_lot_id"] = restrict_lot.id
        if restrict_pallet is not None:
            move_vals["wms_restrict_pallet_id"] = restrict_pallet.id
        self.env["stock.move"].create(move_vals)
        picking.action_confirm()
        return picking

    # ------------------------------------------------------------------
    # INV-125 / FLOW-086 — FEFO s'applique sans rien demander
    # ------------------------------------------------------------------
    def test_default_mode_is_fefo(self):
        picking = self._outbound_picking(self._product("Article Défaut"), 1)
        self.assertEqual(
            picking.wms_picking_strategy, "fefo", "INV-125 : défaut FEFO"
        )

    def test_fefo_reserves_nearest_expiry_pallet_first(self):
        """FLOW-086 : deux palettes, DLC 15/12 et 20/01, sans mode explicite."""
        product = self._product("Article FEFO")
        near_package = self._package_with_quant(product, 40, name="PACK-FEFO-NEAR")
        near_pallet = self._pallet(
            product, near_package, 40, expiry_date=date(2026, 12, 15)
        )
        far_package = self._package_with_quant(product, 40, name="PACK-FEFO-FAR")
        self._pallet(product, far_package, 40, expiry_date=date(2027, 1, 20))

        picking = self._outbound_picking(product, 30)
        picking.action_assign()

        move = picking.move_ids
        self.assertEqual(move.state, "assigned")
        self.assertEqual(
            move.move_line_ids.package_id,
            near_pallet.package_id,
            "la palette à la DLC la plus proche (15/12) est réservée en premier",
        )

    def test_fefo_pallet_without_expiry_is_served_last(self):
        """Cas limite : une palette sans DLC ne peut pas être classée FEFO."""
        product = self._product("Article FEFO Sans DLC")
        undated_package = self._package_with_quant(
            product, 40, name="PACK-FEFO-UNDATED"
        )
        self._pallet(product, undated_package, 40)
        dated_package = self._package_with_quant(product, 40, name="PACK-FEFO-DATED")
        dated_pallet = self._pallet(
            product, dated_package, 40, expiry_date=date(2026, 6, 1)
        )

        picking = self._outbound_picking(product, 30)
        picking.action_assign()

        self.assertEqual(
            picking.move_ids.move_line_ids.package_id,
            dated_pallet.package_id,
            "la palette datée passe avant celle sans DLC",
        )

    # ------------------------------------------------------------------
    # FLOW-087 / UAT-09 — Le lot imposé prime sur FEFO
    # ------------------------------------------------------------------
    def test_lot_impose_overrides_fefo(self):
        product = self._product("Article Lot Impose", tracking="lot")
        lot_near = self.env["stock.lot"].create(
            {"name": "LOT-001", "product_id": product.id}
        )
        lot_far = self.env["stock.lot"].create(
            {"name": "LOT-002", "product_id": product.id}
        )
        near_package = self._package_with_quant(
            product, 30, lot=lot_near, name="PACK-LOT-001"
        )
        self._pallet(
            product, near_package, 30, expiry_date=date(2026, 11, 1), lot=lot_near
        )
        far_package = self._package_with_quant(
            product, 30, lot=lot_far, name="PACK-LOT-002"
        )
        self._pallet(
            product, far_package, 30, expiry_date=date(2027, 3, 1), lot=lot_far
        )

        picking = self._outbound_picking(
            product, 20, mode="lot_impose", restrict_lot=lot_far
        )

        self.assertEqual(picking.move_ids.state, "assigned")
        self.assertEqual(
            picking.move_ids.move_line_ids.lot_id,
            lot_far,
            "LOT-002 est réservé bien que LOT-001 ait la DLC la plus proche",
        )
        # Le mode retenu reste lisible après validation.
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.wms_picking_strategy, "lot_impose")

    def test_lot_impose_unavailable_lot_is_refused_explicitly(self):
        """Cas limite : lot imposé indisponible => refus, jamais un repli FEFO.

        Aucun stock n'existe pour ``empty_lot`` : le mode ``lot_impose`` doit
        refuser explicitement plutôt que de laisser la réservation partielle
        passer sous silence ou de se replier sur un autre lot.
        """
        product = self._product("Article Lot Indisponible", tracking="lot")
        empty_lot = self.env["stock.lot"].create(
            {"name": "LOT-VIDE", "product_id": product.id}
        )

        with self.assertRaises(UserError):
            self._outbound_picking(
                product, 10, mode="lot_impose", restrict_lot=empty_lot
            )

    def test_lot_impose_without_lot_designated_is_refused(self):
        product = self._product("Article Lot Non Designe", tracking="lot")
        package = self._package_with_quant(product, 10, name="PACK-LOT-ND")
        self._pallet(product, package, 10)

        with self.assertRaises(UserError):
            self._outbound_picking(product, 5, mode="lot_impose")

    # ------------------------------------------------------------------
    # INV-126 / UAT-12 — Palette entamée compatible avant palette pleine
    # ------------------------------------------------------------------
    def test_palette_entamee_prioritizes_open_pallet_over_full(self):
        product = self._product("Article Palette Entamee")
        open_package = self._package_with_quant(product, 72, name="PACK-OPEN")
        open_pallet = self._pallet(product, open_package, 72)
        full_package = self._package_with_quant(product, 72, name="PACK-FULL")
        full_pallet = self._pallet(product, full_package, 72)

        self._open_pallet_via_internal_transfer(product, 20)
        open_pallet.invalidate_recordset()
        self.assertTrue(open_pallet.is_open)

        picking = self._outbound_picking(product, 30, mode="palette_entamee")
        picking.action_assign()

        self.assertEqual(
            picking.move_ids.move_line_ids.package_id,
            open_pallet.package_id,
            "INV-126 : la palette entamée compatible est servie avant la pleine",
        )
        self.assertNotEqual(
            picking.move_ids.move_line_ids.package_id, full_pallet.package_id
        )

    def test_palette_entamee_falls_back_to_full_pallet_without_error(self):
        """Cas limite : aucune entamée compatible => continue sur une pleine."""
        product = self._product("Article Palette Entamee Repli")
        full_package = self._package_with_quant(product, 72, name="PACK-FULL-ONLY")
        full_pallet = self._pallet(product, full_package, 72)

        picking = self._outbound_picking(product, 30, mode="palette_entamee")
        picking.action_assign()

        self.assertEqual(picking.move_ids.state, "assigned")
        self.assertEqual(
            picking.move_ids.move_line_ids.package_id, full_pallet.package_id
        )

    # ------------------------------------------------------------------
    # Palette précise
    # ------------------------------------------------------------------
    def test_palette_precise_reserves_named_pallet(self):
        product = self._product("Article Palette Precise")
        package = self._package_with_quant(product, 50, name="PACK-PRECISE")
        pallet = self._pallet(product, package, 50)
        other_package = self._package_with_quant(product, 50, name="PACK-AUTRE")
        self._pallet(product, other_package, 50)

        picking = self._outbound_picking(
            product, 20, mode="palette_precise", pallet=pallet
        )
        picking.action_assign()

        self.assertEqual(
            picking.move_ids.move_line_ids.package_id, pallet.package_id
        )

    def test_palette_precise_without_pallet_designated_is_refused(self):
        product = self._product("Article Palette Precise Non Designee")
        package = self._package_with_quant(product, 10, name="PACK-PRECISE-ND")
        self._pallet(product, package, 10)

        with self.assertRaises(UserError):
            self._outbound_picking(product, 5, mode="palette_precise")

    def test_palette_precise_of_another_owner_is_refused(self):
        """`stock_owner_restriction` reste opposable : refus explicite."""
        product = self._product("Article Palette Autre Client")
        package = self._package_with_quant(
            product, 10, name="PACK-AUTRE-CLIENT", owner=self.other_owner
        )
        pallet = self._pallet(product, package, 10, owner=self.other_owner)

        with self.assertRaises(ValidationError):
            self._outbound_picking(
                product,
                5,
                mode="palette_precise",
                pallet=pallet,
                partner=self.owner,
            )

    # ------------------------------------------------------------------
    # Ségrégation par client : une sortie ne sert que son client
    # ------------------------------------------------------------------
    def _picking_without_client(
        self, product, quantity, mode=None, picking_type=None, **picking_vals
    ):
        """Bon de sortie confirmé sans propriétaire (ni contact, sauf donné)."""
        picking_type = picking_type or self.picking_type_out
        vals = {
            "picking_type_id": picking_type.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            **picking_vals,
        }
        if mode is not None:
            vals["wms_picking_strategy"] = mode
        picking = self.env["stock.picking"].create(vals)
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": quantity,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            }
        )
        picking.action_confirm()
        return picking

    def test_outbound_without_client_refuses_reservation(self):
        """Sans client, aucune palette n'est réservée, quel que soit le mode :
        la confirmation (réservation automatique) ne réserve rien, et la
        réservation demandée refuse en disant quoi renseigner."""
        for mode in ("fefo", "palette_entamee", "fifo", "article"):
            with self.subTest(mode=mode):
                product = self._product("Article Sans Client %s" % mode)
                package = self._package_with_quant(
                    product, 40, name="PACK-SANS-CLIENT-%s" % mode
                )
                self._pallet(product, package, 40, expiry_date=date(2026, 12, 1))

                picking = self._picking_without_client(product, 10, mode=mode)
                self.assertFalse(
                    picking.move_ids.move_line_ids,
                    "la réservation à la confirmation ne prend aucune palette",
                )
                with self.assertRaisesRegex(UserError, "propriétaire"):
                    picking.action_assign()
                self.assertFalse(picking.move_ids.move_line_ids)
                self.assertEqual(picking.move_ids.quantity, 0)

    def test_outbound_of_client_b_reserves_none_of_client_a_pallets(self):
        """Seules les palettes du client du bon sont candidates, et le
        complément natif ne prend que son stock, quel que soit le réglage de
        propriétaire du type : le défaut OCA (« standard_behavior ») comme
        celui que ``wms_owner_accounting`` pose sur les sorties."""
        for restriction in ("standard_behavior", "picking_partner"):
            self.picking_type_out.owner_restriction = restriction
            for mode in ("fefo", "palette_entamee", "fifo", "article"):
                with self.subTest(restriction=restriction, mode=mode):
                    product = self._product("Article Client A %s %s" % (restriction, mode))
                    package_a = self._package_with_quant(
                        product,
                        40,
                        name="PACK-CLIENT-A-%s-%s" % (restriction, mode),
                        owner=self.other_owner,
                    )
                    self._pallet(
                        product,
                        package_a,
                        40,
                        owner=self.other_owner,
                        expiry_date=date(2026, 11, 1),
                    )
                    self.env["stock.quant"].create(
                        {
                            "product_id": product.id,
                            "location_id": self.stock.id,
                            "quantity": 20,
                            "owner_id": self.other_owner.id,
                        }
                    )

                    picking = self._outbound_picking(product, 10, mode=mode)
                    picking.action_assign()

                    self.assertFalse(picking.move_ids.move_line_ids)
                    self.assertEqual(picking.move_ids.quantity, 0)

    def test_contact_of_the_client_designates_the_client(self):
        """Sans propriétaire, un contact de livraison du client désigne le
        client par son entité commerciale : ses palettes et son stock, quel
        que soit le réglage de propriétaire du type."""
        contact = self.env["res.partner"].create(
            {"name": "Quai client", "parent_id": self.owner.id, "type": "delivery"}
        )
        for restriction in ("standard_behavior", "picking_partner"):
            with self.subTest(restriction=restriction):
                self.picking_type_out.owner_restriction = restriction
                product = self._product("Article Contact Client %s" % restriction)
                package = self._package_with_quant(
                    product, 10, name="PACK-CONTACT-%s" % restriction
                )
                self._pallet(product, package, 10, expiry_date=date(2026, 12, 1))
                self._loose_quant(product, 10)

                picking = self._picking_without_client(
                    product, 15, partner_id=contact.id
                )
                picking.action_assign()

                self.assertEqual(picking.move_ids.quantity, 15)
                self.assertIn(package, picking.move_ids.move_line_ids.package_id)

    def test_chained_outbound_reserves_its_own_client_stock(self):
        """Sur un type « picking_partner », l'OCA prend le propriétaire du bon
        aval avant celui du bon : une sortie de A chaînée à un bon de B ne
        prend pourtant que le stock de A."""
        self.picking_type_out.owner_restriction = "picking_partner"
        product = self._product("Article Sortie Chainee")
        package_b = self._package_with_quant(
            product, 40, name="PACK-CHAINE-B", owner=self.other_owner
        )
        self._pallet(
            product, package_b, 40, owner=self.other_owner, expiry_date=date(2026, 11, 1)
        )
        self.env["stock.quant"].create(
            {
                "product_id": product.id,
                "location_id": self.stock.id,
                "quantity": 20,
                "owner_id": self.other_owner.id,
            }
        )
        downstream = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.customer_loc.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": self.other_owner.id,
                "owner_id": self.other_owner.id,
            }
        )
        downstream_move = self.env["stock.move"].create(
            {
                "picking_id": downstream.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": 10,
                "location_id": self.customer_loc.id,
                "location_dest_id": self.customer_loc.id,
            }
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": self.owner.id,
                "owner_id": self.owner.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": 10,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "move_dest_ids": [(4, downstream_move.id)],
            }
        )
        picking.action_confirm()
        picking.action_assign()

        self.assertEqual(picking.move_ids.move_dest_ids.picking_id, downstream)
        self.assertFalse(picking.move_ids.move_line_ids)
        self.assertEqual(picking.move_ids.quantity, 0)

    def test_unowned_quants_of_another_client_pallet_are_never_reserved(self):
        """Le repli « stock sans propriétaire » de ``partner_or_unassigned``
        ne prend jamais le colis d'une palette d'un autre client, même quand
        ses quants n'ont pas de propriétaire ; le stock libre sans
        propriétaire reste servi."""
        self.picking_type_out.owner_restriction = "partner_or_unassigned"
        for mode in ("fefo", "fifo"):
            with self.subTest(mode=mode):
                product = self._product("Article Palette Autre Sans Proprio %s" % mode)
                package = self.env["stock.package"].create(
                    {"name": "PACK-AUTRE-SANS-PROPRIO-%s" % mode}
                )
                self.env["stock.quant"].create(
                    {
                        "product_id": product.id,
                        "location_id": self.stock.id,
                        "quantity": 40,
                        "package_id": package.id,
                    }
                )
                self._pallet(
                    product,
                    package,
                    40,
                    owner=self.other_owner,
                    expiry_date=date(2026, 11, 1),
                )
                self.env["stock.quant"].create(
                    {"product_id": product.id, "location_id": self.stock.id, "quantity": 20}
                )

                picking = self._outbound_picking(product, 30, mode=mode)
                picking.action_assign()

                lines = picking.move_ids.move_line_ids
                self.assertNotIn(package, lines.package_id)
                self.assertEqual(picking.move_ids.quantity, 20)

    def _pallet_with_unowned_quants(self, product, name, owner, quantity=40):
        """Palette d'un client dont les quants n'ont pas de propriétaire."""
        package = self.env["stock.package"].create({"name": name})
        self.env["stock.quant"].create(
            {
                "product_id": product.id,
                "location_id": self.stock.id,
                "quantity": quantity,
                "package_id": package.id,
            }
        )
        return self._pallet(
            product, package, quantity, owner=owner, expiry_date=date(2026, 11, 1)
        )

    def test_own_stock_never_takes_a_client_pallet_with_unowned_quants(self):
        own_type = self.picking_type_out.copy(
            {"name": "Sortie stock propre 2", "owner_restriction": "unassigned_owner"}
        )
        product = self._product("Article Stock Propre Palette Client")
        pallet = self._pallet_with_unowned_quants(
            product, "PACK-PROPRE-CLIENT", self.owner
        )
        self.env["stock.quant"].create(
            {"product_id": product.id, "location_id": self.stock.id, "quantity": 20}
        )

        picking = self._picking_without_client(product, 30, picking_type=own_type)
        picking.action_assign()

        self.assertNotIn(pallet.package_id, picking.move_ids.move_line_ids.package_id)
        self.assertEqual(picking.move_ids.quantity, 20)

    def test_client_pallet_with_unowned_quants_serves_only_its_client(self):
        """Le propriétaire effectif d'un quant sans propriétaire est celui de
        sa palette : en FIFO ou par article, la palette de A sert A, jamais
        B, sous le réglage OCA par défaut."""
        self.picking_type_out.owner_restriction = "standard_behavior"
        for mode in ("fifo", "article"):
            with self.subTest(mode=mode):
                product = self._product("Article Palette Sans Proprio %s" % mode)
                pallet = self._pallet_with_unowned_quants(
                    product, "PACK-SANS-PROPRIO-%s" % mode, self.owner
                )

                for_b = self._outbound_picking(
                    product, 10, mode=mode, partner=self.other_owner
                )
                for_b.action_assign()
                self.assertFalse(for_b.move_ids.move_line_ids)

                for_a = self._outbound_picking(product, 10, mode=mode)
                for_a.action_assign()
                self.assertEqual(
                    for_a.move_ids.move_line_ids.package_id, pallet.package_id
                )
                self.assertEqual(for_a.move_ids.quantity, 10)

    def test_quant_of_b_in_a_pallet_of_a_serves_nobody(self):
        """Des propriétaires en conflit (quant de B, palette de A) ne servent
        ni A ni B, quelle que soit la stratégie."""
        self.picking_type_out.owner_restriction = "standard_behavior"
        for mode in ("fefo", "fifo"):
            with self.subTest(mode=mode):
                product = self._product("Article Proprietaires Conflit %s" % mode)
                package = self._package_with_quant(
                    product, 40, name="PACK-CONFLIT-%s" % mode, owner=self.other_owner
                )
                self._pallet(product, package, 40, expiry_date=date(2026, 11, 1))

                for client in (self.owner, self.other_owner):
                    picking = self._outbound_picking(product, 10, mode=mode, partner=client)
                    picking.action_assign()
                    self.assertFalse(picking.move_ids.move_line_ids, client.name)

    def test_pallet_of_a_client_contact_serves_that_contact(self):
        """Palette, quants et bon au nom d'un contact du client : les
        propriétaires se comparent par entité commerciale."""
        contact = self.env["res.partner"].create(
            {"name": "Site client", "parent_id": self.owner.id, "type": "delivery"}
        )
        product = self._product("Article Palette Contact")
        package = self._package_with_quant(product, 40, name="PACK-CONTACT-PAL", owner=contact)
        pallet = self._pallet(
            product, package, 40, owner=contact, expiry_date=date(2026, 11, 1)
        )

        picking = self._outbound_picking(product, 10, partner=contact)
        picking.action_assign()
        self.assertEqual(picking.move_ids.move_line_ids.package_id, package)

        precise = self._outbound_picking(
            product, 10, mode="palette_precise", pallet=pallet, partner=contact
        )
        precise.action_assign()
        self.assertEqual(precise.move_ids.move_line_ids.package_id, package)
        self.assertEqual(precise.move_ids.quantity, 10)

    def test_changing_client_after_picking_is_refused(self):
        product, pallet_a, _pallet_b = self._two_client_pallets("Changement Apres Prelevement")
        picking = self._outbound_picking(product, 10)
        self.assertEqual(picking.move_ids.move_line_ids.package_id, pallet_a.package_id)
        picking.move_ids.move_line_ids.picked = True

        with self.assertRaisesRegex(UserError, "prélevées"):
            picking.write({"owner_id": self.other_owner.id, "partner_id": self.other_owner.id})
        self.assertEqual(picking.owner_id, self.owner)
        self.assertEqual(picking.move_ids.move_line_ids.package_id, pallet_a.package_id)

    def _two_client_pallets(self, name):
        product = self._product(name)
        package_a = self._package_with_quant(product, 40, name="PACK-A-%s" % name)
        pallet_a = self._pallet(product, package_a, 40, expiry_date=date(2026, 11, 1))
        package_b = self._package_with_quant(
            product, 40, name="PACK-B-%s" % name, owner=self.other_owner
        )
        pallet_b = self._pallet(
            product, package_b, 40, owner=self.other_owner, expiry_date=date(2026, 12, 1)
        )
        return product, pallet_a, pallet_b

    def test_changing_client_drops_the_reservation(self):
        """Le client d'une sortie réservée change : ses réservations tombent,
        et la suivante ne prend que le stock du nouveau client."""
        product, pallet_a, pallet_b = self._two_client_pallets("Changement Client FEFO")
        picking = self._outbound_picking(product, 10)
        self.assertEqual(picking.move_ids.move_line_ids.package_id, pallet_a.package_id)

        picking.write({"owner_id": self.other_owner.id, "partner_id": self.other_owner.id})
        self.assertFalse(picking.move_ids.move_line_ids)

        picking.action_assign()
        self.assertEqual(picking.move_ids.move_line_ids.package_id, pallet_b.package_id)

    def test_changing_client_and_precise_pallet_drops_the_reservation(self):
        product, pallet_a, pallet_b = self._two_client_pallets("Changement Client Precise")
        picking = self._outbound_picking(
            product, 10, mode="palette_precise", pallet=pallet_a
        )
        self.assertEqual(picking.move_ids.move_line_ids.package_id, pallet_a.package_id)

        picking.write(
            {
                "owner_id": self.other_owner.id,
                "partner_id": self.other_owner.id,
                "wms_picking_strategy_pallet_id": pallet_b.id,
            }
        )
        self.assertFalse(picking.move_ids.move_line_ids)

        picking.action_assign()
        self.assertEqual(picking.move_ids.move_line_ids.package_id, pallet_b.package_id)

    def test_lot_impose_counts_only_the_client_stock(self):
        """Le lot demandé n'existe que chez un autre client : refus explicite,
        jamais une réservation vide sans message."""
        product = self._product("Article Lot Autre Client", tracking="lot")
        lot = self.env["stock.lot"].create(
            {"name": "LOT-AUTRE-CLIENT", "product_id": product.id}
        )
        package = self._package_with_quant(
            product, 30, lot=lot, name="PACK-LOT-AUTRE", owner=self.other_owner
        )
        self._pallet(product, package, 30, owner=self.other_owner, lot=lot)

        with self.assertRaisesRegex(UserError, "LOT-AUTRE-CLIENT"):
            self._outbound_picking(product, 10, mode="lot_impose", restrict_lot=lot)

    def test_own_stock_outbound_without_client_takes_no_pallet(self):
        """Un type de sortie de stock propre (« unassigned_owner ») n'a pas de
        client : il réserve le stock sans propriétaire, jamais une palette, qui
        appartient toujours à un client."""
        own_type = self.picking_type_out.copy(
            {"name": "Sortie stock propre", "owner_restriction": "unassigned_owner"}
        )
        product = self._product("Article Stock Propre")
        package = self._package_with_quant(product, 40, name="PACK-STOCK-PROPRE")
        self._pallet(product, package, 40, expiry_date=date(2026, 12, 1))
        self.env["stock.quant"].create(
            {"product_id": product.id, "location_id": self.stock.id, "quantity": 20}
        )

        picking = self._picking_without_client(product, 10, picking_type=own_type)
        picking.action_assign()

        self.assertEqual(picking.move_ids.quantity, 10)
        self.assertFalse(picking.move_ids.move_line_ids.package_id)
        self.assertFalse(picking.move_ids.move_line_ids.owner_id)

    def test_changing_client_rechecks_precise_pallet(self):
        """Changer le client d'un bon à palette précise rejoue le contrôle."""
        product = self._product("Article Precise Changement Client")
        package = self._package_with_quant(product, 20, name="PACK-PRECISE-CHANGE")
        pallet = self._pallet(product, package, 20)

        picking = self._outbound_picking(
            product, 10, mode="palette_precise", pallet=pallet
        )
        for vals in (
            {"owner_id": self.other_owner.id},
            {"owner_id": False, "partner_id": self.other_owner.id},
            {"owner_id": False, "partner_id": False},
        ):
            with self.subTest(vals=vals):
                with self.assertRaises(ValidationError):
                    picking.write(vals)

    def test_precise_pallet_on_picking_without_client_is_refused(self):
        product = self._product("Article Precise Sans Client")
        package = self._package_with_quant(product, 20, name="PACK-PRECISE-SANS")
        pallet = self._pallet(product, package, 20)

        with self.assertRaisesRegex(ValidationError, "propriétaire"):
            self.env["stock.picking"].create(
                {
                    "picking_type_id": self.picking_type_out.id,
                    "location_id": self.stock.id,
                    "location_dest_id": self.customer_loc.id,
                    "wms_picking_strategy": "palette_precise",
                    "wms_picking_strategy_pallet_id": pallet.id,
                }
            )

    # ------------------------------------------------------------------
    # Régressions
    # ------------------------------------------------------------------
    def test_incoming_picking_is_not_affected(self):
        product = self._product("Article Reception")
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_in.id,
                "location_id": self.supplier_loc.id,
                "location_dest_id": self.stock.id,
                "wms_picking_strategy": "palette_entamee",
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": 10,
                "location_id": self.supplier_loc.id,
                "location_dest_id": self.stock.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(
            picking.move_ids.state,
            "assigned",
            "une réception n'est jamais bloquée par le sélecteur (Test Requirements)",
        )

    def test_article_mode_leaves_reservation_free(self):
        product = self._product("Article Libre")
        package = self._package_with_quant(product, 15, name="PACK-ARTICLE")
        self._pallet(product, package, 15)

        picking = self._outbound_picking(product, 10, mode="article")
        picking.action_assign()

        self.assertEqual(picking.move_ids.state, "assigned")

    # ------------------------------------------------------------------
    # Complément natif signalé (décision du 11 octobre 2026)
    # ------------------------------------------------------------------
    def _loose_quant(self, product, quantity):
        """Stock hors palette : un quant sans colis, que seule la réservation
        native peut prendre."""
        self.env["stock.quant"].create(
            {
                "product_id": product.id,
                "location_id": self.stock.id,
                "quantity": quantity,
                "owner_id": self.owner.id,
            }
        )

    def _topup_messages(self, picking, product):
        return picking.message_ids.filtered(
            lambda message: product.display_name in (message.body or "")
        )

    def test_native_topup_flags_picking_and_names_quantity(self):
        product = self._product("Article Complement")
        package = self._package_with_quant(product, 10, name="PACK-COMPLEMENT")
        self._pallet(product, package, 10, expiry_date=date(2026, 12, 1))
        self._loose_quant(product, 20)

        picking = self._outbound_picking(product, 25)
        picking.action_assign()

        self.assertEqual(picking.move_ids.state, "assigned")
        self.assertTrue(
            picking.wms_native_topup,
            "les palettes de la stratégie ne couvrent que 10 sur 25 : complément natif",
        )
        messages = self._topup_messages(picking, product)
        self.assertEqual(len(messages), 1, "un seul message, même après une revérification")
        self.assertIn("15", messages.body, "la quantité réservée nativement est nommée")

    def _mixed_topup_picking(self, name):
        """Bon de sortie servi pour 10 par sa palette et pour 15 nativement."""
        product = self._product(name)
        package = self._package_with_quant(product, 10, name="PACK-%s" % name)
        self._pallet(product, package, 10, expiry_date=date(2026, 12, 1))
        self._loose_quant(product, 20)
        picking = self._outbound_picking(product, 25)
        lines = picking.move_ids.move_line_ids
        strategy_lines = lines.filtered("package_id")
        self.assertTrue(picking.wms_native_topup)
        self.assertEqual(sum(strategy_lines.mapped("quantity")), 10)
        self.assertEqual((lines - strategy_lines).mapped("wms_native_topup"), [True])
        self.assertFalse(any(strategy_lines.mapped("wms_native_topup")))
        return picking, strategy_lines, lines - strategy_lines

    def test_native_lines_removed_clears_flag(self):
        picking, _strategy_lines, native_lines = self._mixed_topup_picking(
            "Article Lignes Natives Retirees"
        )
        native_lines.unlink()
        self.assertFalse(picking.wms_native_topup, "plus aucune ligne native")

    def test_strategy_lines_removed_keeps_flag(self):
        picking, strategy_lines, _native_lines = self._mixed_topup_picking(
            "Article Lignes Strategie Retirees"
        )
        strategy_lines.unlink()
        self.assertTrue(picking.wms_native_topup, "la ligne native reste réservée")

    def test_native_lines_emptied_clears_flag(self):
        """Une ligne native mise à zéro dans les opérations détaillées reste
        en base (``stock.move.line.write`` ne la supprime pas) : vide, elle ne
        réserve plus rien et ne garde pas le drapeau."""
        picking, _strategy_lines, native_lines = self._mixed_topup_picking(
            "Article Lignes Natives Videes"
        )
        native_lines.write({"quantity": 0})
        self.assertTrue(native_lines.exists(), "la ligne vidée reste en base")
        self.assertFalse(picking.wms_native_topup, "plus aucune quantité native")

    def test_strategy_covering_need_does_not_flag(self):
        product = self._product("Article Couvert")
        package = self._package_with_quant(product, 40, name="PACK-COUVERT")
        self._pallet(product, package, 40, expiry_date=date(2026, 12, 1))
        self._loose_quant(product, 40)

        picking = self._outbound_picking(product, 30)
        picking.action_assign()

        self.assertEqual(picking.move_ids.state, "assigned")
        self.assertFalse(picking.wms_native_topup)
        self.assertFalse(self._topup_messages(picking, product))

    def test_native_modes_do_not_flag(self):
        for mode in ("fifo", "article"):
            with self.subTest(mode=mode):
                product = self._product("Article Natif %s" % mode)
                self._loose_quant(product, 20)

                picking = self._outbound_picking(product, 10, mode=mode)
                picking.action_assign()

                self.assertEqual(picking.move_ids.state, "assigned")
                self.assertFalse(picking.wms_native_topup)

    def test_incoming_picking_is_never_flagged(self):
        product = self._product("Article Reception Complement")
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_in.id,
                "location_id": self.supplier_loc.id,
                "location_dest_id": self.stock.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": 10,
                "location_id": self.supplier_loc.id,
                "location_dest_id": self.stock.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()

        self.assertEqual(picking.move_ids.state, "assigned")
        self.assertFalse(picking.wms_native_topup)

    def test_unreserve_clears_flag_and_reservation_sets_it_again(self):
        product = self._product("Article Annulation Reservation")
        self._loose_quant(product, 20)

        picking = self._outbound_picking(product, 10)
        self.assertTrue(picking.wms_native_topup, "aucune palette : tout est natif")

        picking.do_unreserve()
        self.assertFalse(picking.wms_native_topup, "plus aucune réservation : drapeau levé")

        picking.action_assign()
        self.assertTrue(picking.wms_native_topup)
        self.assertEqual(len(self._topup_messages(picking, product)), 2)

    def test_native_topup_is_never_written_by_hand(self):
        product = self._product("Article Ecriture Interdite")
        self._loose_quant(product, 5)
        picking = self._outbound_picking(product, 5, mode="fifo")
        self.assertFalse(picking.wms_native_topup)

        for target, field in (
            (picking, "wms_native_topup"),
            (picking.move_ids.move_line_ids, "wms_native_topup"),
        ):
            for env_target in (target, target.sudo()):
                with self.subTest(field=field, su=env_target.env.su):
                    with self.assertRaises(UserError):
                        env_target.write({field: 1})
        with self.assertRaises(UserError):
            self.env["stock.picking"].create(
                {
                    "picking_type_id": self.picking_type_out.id,
                    "location_id": self.stock.id,
                    "location_dest_id": self.customer_loc.id,
                    "wms_native_topup": True,
                }
            )
        with self.assertRaises(UserError):
            self.env["stock.picking"].with_context(
                default_wms_native_topup=True
            ).create({"picking_type_id": self.picking_type_out.id})
        self.assertFalse(picking.wms_native_topup)

    def test_palette_precise_other_article_is_flagged(self):
        """Un article que la palette désignée ne porte pas est hors stratégie."""
        product = self._product("Article Precise Couvert")
        package = self._package_with_quant(product, 20, name="PACK-PRECISE-COUVERT")
        pallet = self._pallet(product, package, 20)
        other = self._product("Article Precise Autre")
        self._loose_quant(other, 8)

        picking = self._outbound_picking(product, 10, mode="palette_precise", pallet=pallet)
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": other.id,
                "uom_id": other.uom_id.id,
                "product_uom_qty": 8,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()

        self.assertEqual(picking.state, "assigned")
        self.assertTrue(picking.wms_native_topup)
        self.assertTrue(self._topup_messages(picking, other))
        self.assertFalse(
            self._topup_messages(picking, product), "l'article de la palette est couvert"
        )

    def test_unreserved_article_is_not_flagged(self):
        """Odoo ne réserve rien pour un article non stocké : aucun complément."""
        product = self.env["product.product"].create(
            {"name": "Article Consommable", "type": "consu", "is_storable": False}
        )

        picking = self._outbound_picking(product, 10)
        picking.action_assign()

        self.assertEqual(picking.move_ids.state, "assigned")
        self.assertFalse(picking.wms_native_topup)
        self.assertFalse(self._topup_messages(picking, product))

    def test_partial_unreserve_follows_remaining_reservation(self):
        covered = self._product("Article Partiel Couvert")
        package = self._package_with_quant(covered, 20, name="PACK-PARTIEL")
        self._pallet(covered, package, 20, expiry_date=date(2026, 12, 1))
        native = self._product("Article Partiel Natif")
        self._loose_quant(native, 10)

        picking = self._outbound_picking(covered, 10)
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": native.id,
                "uom_id": native.uom_id.id,
                "product_uom_qty": 10,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        self.assertTrue(picking.wms_native_topup)
        covered_move = picking.move_ids.filtered(lambda m: m.product_id == covered)
        native_move = picking.move_ids - covered_move

        covered_move._do_unreserve()
        self.assertTrue(picking.wms_native_topup, "le natif reste réservé")

        native_move._do_unreserve()
        self.assertFalse(picking.wms_native_topup, "plus rien de natif n'est réservé")

    # ------------------------------------------------------------------
    # Palette en quarantaine (décision du 11 octobre 2026)
    # ------------------------------------------------------------------
    def _assert_quarantine_never_reserved(self, product, quarantined, mode):
        """La palette en quarantaine est servie la première sans la règle."""
        quarantined._wms_set_quarantined()
        picking = self._outbound_picking(product, 30, mode=mode)
        picking.action_assign()
        packages = picking.move_ids.move_line_ids.package_id
        self.assertTrue(packages, "le reste du stock est réservé")
        self.assertNotIn(quarantined.package_id, packages)
        self.assertEqual(picking.move_ids.quantity, 30)

    def test_quarantined_pallet_is_never_reserved_in_fefo(self):
        product = self._product("Article Quarantaine FEFO")
        held = self._pallet(
            product,
            self._package_with_quant(product, 40, name="PACK-QUAR-FEFO"),
            40,
            expiry_date=date(2026, 11, 1),
        )
        self._pallet(
            product,
            self._package_with_quant(product, 40, name="PACK-FREE-FEFO"),
            40,
            expiry_date=date(2027, 3, 1),
        )
        self._assert_quarantine_never_reserved(product, held, "fefo")

    def test_quarantined_pallet_is_never_reserved_in_palette_entamee(self):
        product = self._product("Article Quarantaine Entamee")
        held = self._pallet(
            product, self._package_with_quant(product, 72, name="PACK-QUAR-OPEN"), 72
        )
        self._pallet(
            product, self._package_with_quant(product, 72, name="PACK-FREE-FULL"), 72
        )
        self._open_pallet_via_internal_transfer(product, 20)
        held.invalidate_recordset()
        self.assertTrue(held.is_open)
        self._assert_quarantine_never_reserved(product, held, "palette_entamee")

    def test_quarantined_pallet_is_never_reserved_in_fifo(self):
        product = self._product("Article Quarantaine FIFO")
        held = self._pallet(
            product, self._package_with_quant(product, 40, name="PACK-QUAR-FIFO"), 40
        )
        self._pallet(
            product, self._package_with_quant(product, 40, name="PACK-FREE-FIFO"), 40
        )
        self._assert_quarantine_never_reserved(product, held, "fifo")

    # ------------------------------------------------------------------
    # Palette imposée sur le mouvement (colonne « Palette » d'une demande)
    # ------------------------------------------------------------------
    def _imposed_pallet_stock(self, name, imposed_qty):
        """Une palette proche (DLC 01/12), l'imposée (DLC lointaine), du vrac."""
        product = self._product(name)
        self._pallet(
            product,
            self._package_with_quant(product, 40, name="PACK-NEAR-%s" % name),
            40,
            expiry_date=date(2026, 12, 1),
        )
        imposed = self._pallet(
            product,
            self._package_with_quant(product, imposed_qty, name="PACK-IMP-%s" % name),
            imposed_qty,
            expiry_date=date(2027, 6, 1),
        )
        self._loose_quant(product, 20)
        return product, imposed

    def test_imposed_pallet_is_the_only_one_reserved(self):
        product, imposed = self._imposed_pallet_stock("Article Imposee", 40)
        picking = self._outbound_picking(product, 30, restrict_pallet=imposed)
        move = picking.move_ids
        self.assertEqual(move.state, "assigned")
        self.assertEqual(move.move_line_ids.package_id, imposed.package_id)
        self.assertFalse(picking.wms_native_topup)

    def test_short_imposed_pallet_stays_partial_without_substitution(self):
        product, imposed = self._imposed_pallet_stock("Article Imposee Courte", 10)
        picking = self._outbound_picking(product, 30, restrict_pallet=imposed)
        picking.action_assign()
        move = picking.move_ids
        self.assertEqual(move.state, "partially_available")
        self.assertEqual(move.quantity, 10)
        self.assertEqual(move.move_line_ids.package_id, imposed.package_id)
        self.assertFalse(move.move_line_ids.filtered("wms_native_topup"))
        self.assertFalse(picking.wms_native_topup)

    def test_imposed_pallet_prevails_over_the_precise_pallet_mode(self):
        product, imposed = self._imposed_pallet_stock("Article Imposee Precise", 40)
        near = self.env["wms.pallet"].search(
            [("product_id", "=", product.id), ("id", "!=", imposed.id)]
        )
        picking = self._outbound_picking(
            product, 30, mode="palette_precise", pallet=near, restrict_pallet=imposed
        )
        self.assertEqual(picking.move_ids.move_line_ids.package_id, imposed.package_id)

    def test_two_imposed_pallets_of_one_article_stay_two_moves(self):
        product, imposed = self._imposed_pallet_stock("Article Imposee Double", 40)
        near = self.env["wms.pallet"].search(
            [("product_id", "=", product.id), ("id", "!=", imposed.id)]
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": self.owner.id,
                "owner_id": self.owner.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": product.id,
                            "uom_id": product.uom_id.id,
                            "product_uom_qty": 30,
                            "location_id": self.stock.id,
                            "location_dest_id": self.customer_loc.id,
                            "wms_restrict_pallet_id": pallet.id,
                        },
                    )
                    for pallet in (imposed, near)
                ],
            }
        )
        picking.action_confirm()
        self.assertEqual(len(picking.move_ids), 2)
        for move in picking.move_ids:
            self.assertEqual(
                move.move_line_ids.package_id, move.wms_restrict_pallet_id.package_id
            )

    def test_imposed_pallet_of_another_client_reserves_nothing(self):
        product = self._product("Article Imposee Autre Client")
        foreign = self._pallet(
            product,
            self._package_with_quant(
                product, 40, name="PACK-IMP-OTHER", owner=self.other_owner
            ),
            40,
            owner=self.other_owner,
        )
        self._pallet(
            product, self._package_with_quant(product, 40, name="PACK-IMP-OWN"), 40
        )
        picking = self._outbound_picking(product, 10, restrict_pallet=foreign)
        picking.action_assign()
        self.assertFalse(picking.move_ids.move_line_ids)
        self.assertEqual(picking.move_ids.state, "confirmed")

    def test_imposed_pallet_is_reserved_under_least_packages_removal(self):
        """Le retrait « moins de colis » choisit ses colis dans ``_gather`` :
        il doit les choisir dans le seul colis imposé. Sinon il retient la
        grande palette (un colis suffit), que la palette imposée écarte, et
        rien n'est réservé."""
        product = self._product("Article Imposee Moins De Colis")
        product.categ_id = self.env["product.category"].create(
            {
                "name": "Moins de colis TASK-473",
                "removal_strategy_id": self.env["product.removal"]
                .search([("method", "=", "least_packages")], limit=1)
                .id,
            }
        )
        self._pallet(
            product,
            self._package_with_quant(product, 40, name="PACK-LP-BIG"),
            40,
        )
        imposed = self._pallet(
            product,
            self._package_with_quant(product, 10, name="PACK-LP-IMP"),
            10,
        )
        picking = self._outbound_picking(product, 30, restrict_pallet=imposed)
        picking.action_assign()
        move = picking.move_ids
        self.assertEqual(move.move_line_ids.package_id, imposed.package_id)
        self.assertEqual(move.quantity, 10)
        self.assertEqual(move.state, "partially_available")

    def test_forced_assign_of_an_imposed_pallet_never_takes_another_pallet(self):
        """Une réservation forcée (``force_qty``) passe aussi par la palette
        imposée : la palette proche et le vrac, disponibles, restent libres."""
        product, imposed = self._imposed_pallet_stock("Article Imposee Forcee", 10)
        picking = self._outbound_picking(product, 30, restrict_pallet=imposed)
        move = picking.move_ids
        self.assertEqual(move.quantity, 10)
        move._action_assign(force_qty=20)
        self.assertEqual(move.move_line_ids.package_id, imposed.package_id)
        self.assertEqual(move.quantity, 10)

    def test_imposed_pallet_cannot_be_changed_after_creation(self):
        product, imposed = self._imposed_pallet_stock("Article Imposee Figee", 40)
        near = self.env["wms.pallet"].search(
            [("product_id", "=", product.id), ("id", "!=", imposed.id)]
        )
        move = self._outbound_picking(product, 30, restrict_pallet=imposed).move_ids
        self.assertEqual(move.wms_restrict_pallet_id, imposed)
        for value in (near.id, False):
            with self.assertRaises(UserError):
                move.write({"wms_restrict_pallet_id": value})
        self.assertEqual(move.wms_restrict_pallet_id, imposed)
        # La même palette réécrite, avec un autre champ, reste permise.
        move.write({"wms_restrict_pallet_id": imposed.id, "priority": "1"})
        self.assertEqual(move.priority, "1")

    def test_no_imposed_pallet_can_be_set_on_an_existing_move(self):
        product, imposed = self._imposed_pallet_stock("Article Imposee Ajout", 40)
        move = self._outbound_picking(product, 30).move_ids
        with self.assertRaises(UserError):
            move.write({"wms_restrict_pallet_id": imposed.id})
        self.assertFalse(move.wms_restrict_pallet_id)

    def test_imposed_pallet_with_a_lot_never_takes_its_stock_without_lot(self):
        """I6 : lot et palette se combinent. Le domaine natif d'un lot admet
        aussi le stock sans lot (``lot_id`` False), que ``stock_restrict_lot``
        marquerait du lot demandé : sur la palette imposée, seul ce lot sert."""
        product = self._product("Article Imposee Lot", tracking="lot")
        lot = self.env["stock.lot"].create(
            {"name": "LOT-IMP-473", "product_id": product.id}
        )
        package = self._package_with_quant(product, 10, lot=lot, name="PACK-IMP-LOT")
        self.env["stock.quant"].create(
            {
                "product_id": product.id,
                "location_id": self.stock.id,
                "quantity": 10,
                "package_id": package.id,
                "owner_id": self.owner.id,
            }
        )
        imposed = self._pallet(product, package, 20, lot=lot)
        picking = self._outbound_picking(
            product, 15, restrict_lot=lot, restrict_pallet=imposed
        )
        picking.action_assign()
        move = picking.move_ids
        self.assertEqual(move.quantity, 10)
        self.assertEqual(move.move_line_ids.package_id, package)
        without_lot = self.env["stock.quant"].search(
            [("package_id", "=", package.id), ("lot_id", "=", False)]
        )
        self.assertFalse(without_lot.reserved_quantity)
