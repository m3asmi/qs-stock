# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""TASK-081 — Sélecteur Picking strategy sur le bon de sortie.

Couvre FLOW-086 (FEFO par défaut), FLOW-087 (lot imposé prime sur FEFO),
INV-125 (défaut FEFO) et INV-126 (palette entamée compatible servie avant une
palette pleine), plus les cas limites et régressions des Test Requirements de la tâche.
"""

from datetime import date, timedelta

from freezegun import freeze_time

from odoo import fields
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

    def _future_expiry(self, days):
        """DLC encore servable, dans le fuseau de la société du test."""
        today = fields.Date.context_today(
            self.env["wms.pallet"].with_context(tz=self.env.company.tz or "UTC")
        )
        return today + timedelta(days=days)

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
        """FLOW-086 : deux palettes, DLC proche et lointaine, sans mode explicite."""
        product = self._product("Article FEFO")
        near_package = self._package_with_quant(product, 40, name="PACK-FEFO-NEAR")
        near_pallet = self._pallet(
            product, near_package, 40, expiry_date=self._future_expiry(60)
        )
        far_package = self._package_with_quant(product, 40, name="PACK-FEFO-FAR")
        self._pallet(product, far_package, 40, expiry_date=self._future_expiry(120))

        picking = self._outbound_picking(product, 30)
        picking.action_assign()

        move = picking.move_ids
        self.assertEqual(move.state, "assigned")
        self.assertEqual(
            move.move_line_ids.package_id,
            near_pallet.package_id,
            "la palette à la DLC la plus proche est réservée en premier",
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
            product, dated_package, 40, expiry_date=self._future_expiry(30)
        )

        picking = self._outbound_picking(product, 30)
        picking.action_assign()

        self.assertEqual(
            picking.move_ids.move_line_ids.package_id,
            dated_pallet.package_id,
            "la palette datée passe avant celle sans DLC",
        )

    # ------------------------------------------------------------------
    # CDC v3 §7.1 — à clé égale, l'entamée d'abord, puis la palette entière
    # que le besoin couvre (décision de Rachid du 17/11 au soir)
    # ------------------------------------------------------------------
    def _opened_and_full_pallets(self, name, opened_expiry, full_expiry):
        """Une palette entamée (52 sur 72), puis une palette pleine de 72.

        La pleine est créée en second : son nom, plus grand, la place devant
        l'entamée dans l'ordre d'aujourd'hui (``wms.pallet`` trié par nom
        décroissant). Le quant de l'entamée, daté plus tôt, est celui que la
        sortie interne native (FIFO) entame.
        """
        product = self._product(name)
        opened_package = self._package_with_quant(
            product, 72, name="PACK-%s-OPEN" % name
        )
        opened_package.quant_ids.write({"in_date": "2020-01-01 00:00:00"})
        opened_pallet = self._pallet(
            product, opened_package, 72, expiry_date=opened_expiry
        )
        full_package = self._package_with_quant(product, 72, name="PACK-%s-FULL" % name)
        full_pallet = self._pallet(product, full_package, 72, expiry_date=full_expiry)
        self._open_pallet_via_internal_transfer(product, 20)
        (opened_pallet | full_pallet).invalidate_recordset()
        self.assertTrue(opened_pallet.is_open)
        self.assertEqual(opened_pallet.residual_carton_qty, 52)
        self.assertFalse(full_pallet.is_open)
        self.assertEqual(full_pallet.residual_carton_qty, 72)
        return product, opened_pallet, full_pallet

    def _opened_pallet(self, product, quantity, residual, expiry=None, in_date=None):
        """Une palette de ``quantity`` entamée par une vraie sortie interne
        jusqu'à ``residual`` : son quant, daté du 01/01/2019 (ou ``in_date``),
        est le plus ancien du stock, celui que la sortie native entame."""
        package = self._package_with_quant(
            product, quantity, name="PACK-%s-OPEN-%s" % (product.id, residual)
        )
        package.quant_ids.write({"in_date": in_date or "2019-01-01 00:00:00"})
        pallet = self._pallet(product, package, quantity, expiry_date=expiry)
        self._open_pallet_via_internal_transfer(product, quantity - residual)
        pallet.invalidate_recordset()
        self.assertTrue(pallet.is_open)
        self.assertEqual(pallet.residual_carton_qty, residual)
        return pallet

    def _whole_pallet(self, product, quantity, expiry=None):
        package = self._package_with_quant(
            product, quantity, name="PACK-%s-WHOLE-%s" % (product.id, quantity)
        )
        return self._pallet(product, package, quantity, expiry_date=expiry)

    def _reserved_by_package(self, picking):
        reserved = {}
        for line in picking.move_ids.move_line_ids:
            reserved[line.package_id] = reserved.get(line.package_id, 0) + line.quantity
        return reserved

    def test_fefo_same_expiry_opened_pallet_is_finished_first(self):
        """La pleine passe devant l'entamée dans l'ordre d'aujourd'hui ; à
        DLC égale, l'entamée est servie d'abord, pour la finir."""
        product, opened_pallet, _full_pallet = self._opened_and_full_pallets(
            "Article FEFO Entamee Dabord", self._future_expiry(60), self._future_expiry(60)
        )

        picking = self._outbound_picking(product, 30)

        self.assertEqual(
            self._reserved_by_package(picking), {opened_pallet.package_id: 30}
        )

    def test_fefo_same_expiry_opened_pallet_first_even_when_demand_covers_whole(self):
        """Une demande d'une palette entière ne passe pas l'entamée : elle est
        finie (52), le reste (20) vient de la pleine, que 20 ne couvre pas."""
        product, opened_pallet, full_pallet = self._opened_and_full_pallets(
            "Article FEFO Entamee Puis Pleine", self._future_expiry(60), self._future_expiry(60)
        )

        picking = self._outbound_picking(product, 72)

        self.assertEqual(picking.move_ids.state, "assigned")
        self.assertEqual(
            self._reserved_by_package(picking),
            {opened_pallet.package_id: 52, full_pallet.package_id: 20},
        )

    def test_fefo_opened_then_whole_pallet_the_demand_covers(self):
        """L'exemple de la décision : entamée 15, entières 72 puis 40 dans
        l'ordre d'aujourd'hui, même DLC, demande 55 : 15 de l'entamée et la
        palette de 40 entière ; la 72 reste intacte."""
        product = self._product("Article FEFO Exemple 55")
        expiry = self._future_expiry(60)
        opened = self._opened_pallet(product, 72, 15, expiry=expiry)
        whole_40 = self._whole_pallet(product, 40, expiry=expiry)
        whole_72 = self._whole_pallet(product, 72, expiry=expiry)
        self.assertEqual(
            self._fefo_candidates(product),
            [whole_72, whole_40, opened],
            "ordre d'aujourd'hui : 72, 40, puis l'entamée",
        )

        picking = self._outbound_picking(product, 55)

        self.assertEqual(picking.move_ids.state, "assigned")
        self.assertEqual(
            self._reserved_by_package(picking),
            {opened.package_id: 15, whole_40.package_id: 40},
        )

    def _fefo_candidates(self, product):
        """L'ordre d'aujourd'hui des candidates FEFO, lu sur un mouvement
        en mémoire, comme la proposition d'une demande de sortie."""
        picking = self.env["stock.picking"].new(
            {"owner_id": self.owner.id, "partner_id": self.owner.id}
        )
        move = self.env["stock.move"].new(
            {
                "product_id": product.id,
                "picking_id": picking,
                "location_id": self.stock.id,
            }
        )
        return list(move._wms_fefo_pallet_candidates())

    def test_transient_fefo_probe_keeps_proposals_outside_reservation_scope(self):
        with freeze_time("2026-11-24 01:00:00"):
            self.env.company.tz = "America/New_York"  # Encore le 23 novembre.
            product = self._product("Article DLC proposition transitoire")
            older = self._pallet(
                product,
                self._package_with_quant(product, 10, name="PACK-PROPOSAL-OLD"),
                10,
                expiry_date=date(2026, 11, 22),
            )
            today = self._pallet(
                product,
                self._package_with_quant(product, 10, name="PACK-PROPOSAL-TODAY"),
                10,
                expiry_date=date(2026, 11, 23),
            )
            self.assertEqual(self._fefo_candidates(product), [older, today])

            picking = self._outbound_picking(product, 10)
            self.assertEqual(self._reserved_by_package(picking), {today.package_id: 10})
            self.assertNotIn(older.package_id, picking.move_ids.move_line_ids.package_id)

    def test_fefo_opened_pallets_keep_todays_order(self):
        """Deux entamées, même DLC : l'ordre d'aujourd'hui reste entre elles,
        même quand le besoin couvre en entier la seconde (10)."""
        product = self._product("Article FEFO Deux Entamees")
        expiry = self._future_expiry(60)
        small = self._opened_pallet(
            product, 20, 10, expiry=expiry, in_date="2019-06-01 00:00:00"
        )
        large = self._opened_pallet(product, 40, 30, expiry=expiry)
        self.assertEqual(self._fefo_candidates(product), [large, small])

        picking = self._outbound_picking(product, 10)

        self.assertEqual(self._reserved_by_package(picking), {large.package_id: 10})

    def test_fefo_no_whole_pallet_fits_keeps_todays_order(self):
        """Entamée finie (15), il reste 5 : aucune entière n'est couverte, la
        première dans l'ordre d'aujourd'hui (72) est servie."""
        product = self._product("Article FEFO Aucune Couverte")
        expiry = self._future_expiry(60)
        opened = self._opened_pallet(product, 72, 15, expiry=expiry)
        self._whole_pallet(product, 40, expiry=expiry)
        whole_72 = self._whole_pallet(product, 72, expiry=expiry)

        picking = self._outbound_picking(product, 20)

        self.assertEqual(
            self._reserved_by_package(picking),
            {opened.package_id: 15, whole_72.package_id: 5},
        )

    def test_fefo_pallet_holding_less_than_received_is_not_whole(self):
        """Une palette dont le colis porte moins que sa quantité reçue
        (``carton_qty``) n'est pas entière, même jamais entamée et notée
        pleine : couverte ou non, elle reste à sa place d'aujourd'hui."""
        product = self._product("Article FEFO Colis Court")
        expiry = self._future_expiry(60)
        whole_40 = self._whole_pallet(product, 40, expiry=expiry)
        short_package = self._package_with_quant(product, 30, name="PACK-SHORT-30")
        short_pallet = self._pallet(product, short_package, 72, expiry_date=expiry)
        short_pallet.invalidate_recordset()
        self.assertTrue(short_pallet.full_pallet_equivalent)
        self.assertFalse(short_pallet.open_since)

        picking = self._outbound_picking(product, 40)

        self.assertEqual(
            self._reserved_by_package(picking),
            {whole_40.package_id: 40},
            "la palette courte (30 sur 72) n'est pas une entière que 40 couvre",
        )

    def _mixed_pallet_and_larger_whole(self, product, extra_vals):
        """Une palette de 72 dont le colis porte en plus le quant
        ``extra_vals`` (10 cartons d'un autre propriétaire, ou d'un autre
        article), puis une palette entière de 100, créée en second, donc
        première dans l'ordre d'aujourd'hui ; même DLC."""
        expiry = self._future_expiry(60)
        mixed = self._whole_pallet(product, 72, expiry=expiry)
        self.env["stock.quant"].create(
            dict(
                {"location_id": self.stock.id, "package_id": mixed.package_id.id},
                **extra_vals,
            )
        )
        larger = self._whole_pallet(product, 100, expiry=expiry)
        mixed.invalidate_recordset()
        self.assertTrue(mixed.full_pallet_equivalent)
        self.assertFalse(mixed.open_since)
        return mixed, larger

    def test_fefo_package_with_other_owner_cartons_is_not_whole(self):
        """Le colis porte 72 cartons du client et 10 d'un autre propriétaire :
        son contenu physique (82) n'est pas la quantité reçue (72), la palette
        n'est pas entière ; la demande de 72 suit l'ordre d'aujourd'hui."""
        product = self._product("Article FEFO Colis Autre Proprio")
        mixed, larger = self._mixed_pallet_and_larger_whole(
            product,
            {"product_id": product.id, "quantity": 10, "owner_id": self.other_owner.id},
        )

        picking = self._outbound_picking(product, 72)

        reserved = self._reserved_by_package(picking)
        self.assertEqual(
            reserved,
            {larger.package_id: 72},
            "le colis mélangé (72 du client + 10 d'un autre) n'est pas entier",
        )
        self.assertNotIn(mixed.package_id, reserved)

    def test_fefo_package_with_another_product_is_not_whole(self):
        """Le colis porte 72 de l'article et 10 d'un autre article : un colis
        mélangé n'est jamais une palette entière."""
        product = self._product("Article FEFO Colis Deux Articles")
        intruder = self._product("Article FEFO Intrus")
        mixed, larger = self._mixed_pallet_and_larger_whole(
            product,
            {"product_id": intruder.id, "quantity": 10, "owner_id": self.owner.id},
        )

        picking = self._outbound_picking(product, 72)

        reserved = self._reserved_by_package(picking)
        self.assertEqual(
            reserved, {larger.package_id: 72}, "le colis de deux articles n'est pas entier"
        )
        self.assertNotIn(mixed.package_id, reserved)

    def test_fefo_package_with_cartons_at_another_location_is_not_whole(self):
        """Le colis porte 72 cartons à la source et 10 ailleurs, hors de la
        source : il en porte 82 en tout, pas sa quantité reçue (72) ; la
        palette n'est pas entière."""
        product = self._product("Article FEFO Colis Ailleurs")
        elsewhere = self.env["stock.location"].create(
            {
                "name": "Hors source TASK-578",
                "usage": "internal",
                "location_id": self.stock.location_id.id,
            }
        )
        self.assertFalse(elsewhere._child_of(self.stock))
        mixed, larger = self._mixed_pallet_and_larger_whole(
            product,
            {
                "product_id": product.id,
                "quantity": 10,
                "owner_id": self.owner.id,
                "location_id": elsewhere.id,
            },
        )

        picking = self._outbound_picking(product, 72)

        reserved = self._reserved_by_package(picking)
        self.assertEqual(
            reserved,
            {larger.package_id: 72},
            "le colis de 72 à la source et 10 ailleurs n'est pas entier",
        )
        self.assertNotIn(mixed.package_id, reserved)

    def test_fefo_whole_pallet_covered_by_demand_goes_before_larger_one(self):
        """Même DLC, deux palettes entières : la 72, première dans l'ordre
        d'aujourd'hui, dépasse la demande de 40 ; la 40, que la demande
        couvre, est servie entière et la 72 reste intacte."""
        product = self._product("Article FEFO Deux Pleines")
        expiry = self._future_expiry(60)
        small_pallet = self._whole_pallet(product, 40, expiry=expiry)
        self._whole_pallet(product, 72, expiry=expiry)

        picking = self._outbound_picking(product, 40)

        self.assertEqual(
            self._reserved_by_package(picking), {small_pallet.package_id: 40}
        )

    def test_fefo_full_pallet_partly_reserved_elsewhere_is_not_whole(self):
        """Une palette pleine dont une part est réservée par un autre bon
        n'est pas entière pour ce mouvement : couverte par le besoin, elle
        ne passe pas devant la première dans l'ordre d'aujourd'hui."""
        product = self._product("Article FEFO Pleine Reservee")
        expiry = self._future_expiry(60)
        partly = self._whole_pallet(product, 40, expiry=expiry)
        whole_72 = self._whole_pallet(product, 72, expiry=expiry)
        other = self._outbound_picking(
            product, 30, mode="palette_precise", pallet=partly
        )
        self.assertEqual(self._reserved_by_package(other), {partly.package_id: 30})

        picking = self._outbound_picking(product, 40)

        self.assertEqual(
            self._reserved_by_package(picking), {whole_72.package_id: 40}
        )

    def test_fefo_refilled_pallet_is_not_a_never_opened_pallet(self):
        """Une palette entamée puis remise à sa capacité a été entamée
        (``open_since``, jamais réécrit) : ni entamée à finir ni entière."""
        product, refilled_pallet, full_pallet = self._opened_and_full_pallets(
            "Article FEFO Remontee", self._future_expiry(60), self._future_expiry(60)
        )
        refill = self.env["stock.picking"].create(
            {
                "picking_type_id": self.internal_picking_type.id,
                "location_id": self.other_internal_loc.id,
                "location_dest_id": self.stock.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": refill.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": 20,
                "location_id": self.other_internal_loc.id,
                "location_dest_id": self.stock.id,
            }
        )
        refill.action_confirm()
        refill.action_assign()
        refill.move_ids.move_line_ids.write(
            {"result_package_id": refilled_pallet.package_id.id}
        )
        refill.button_validate()
        refilled_pallet.invalidate_recordset()
        self.assertEqual(refilled_pallet.residual_carton_qty, 72)
        self.assertFalse(refilled_pallet.is_open)
        self.assertTrue(refilled_pallet.open_since)
        self.assertEqual(self._fefo_candidates(product), [full_pallet, refilled_pallet])

        picking = self._outbound_picking(product, 72)

        self.assertEqual(
            self._reserved_by_package(picking),
            {full_pallet.package_id: 72},
            "la palette jamais entamée, couverte, est servie ; la remontée reste",
        )

    def test_fefo_nearer_expiry_wins_over_opened_and_full_pallets(self):
        """DLC différentes : la plus proche reste la première clé, que la
        palette soit entamée ou entière."""
        for name, opened_expiry, full_expiry, expected in (
            ("Entamee Proche", self._future_expiry(60), self._future_expiry(120), "opened"),
            ("Pleine Proche", self._future_expiry(120), self._future_expiry(60), "full"),
        ):
            with self.subTest(name=name):
                product, opened_pallet, full_pallet = self._opened_and_full_pallets(
                    "Article FEFO DLC %s" % name, opened_expiry, full_expiry
                )

                picking = self._outbound_picking(product, 30)

                pallet = opened_pallet if expected == "opened" else full_pallet
                self.assertEqual(
                    self._reserved_by_package(picking), {pallet.package_id: 30}
                )

    # FIFO : la même règle, à date d'entrée égale
    def _set_in_date(self, pallets, in_date):
        pallets.package_id.quant_ids.write({"in_date": in_date})

    def _loose_quants(self, product):
        return self.env["stock.quant"].search(
            [("product_id", "=", product.id), ("package_id", "=", False)]
        )

    def test_fifo_same_in_date_opened_then_whole_pallet_the_demand_covers(self):
        """L'exemple de la décision en FIFO : même date d'entrée, l'ordre
        d'aujourd'hui (celui d'Odoo, ``in_date, id``) sert la 72, puis la 40,
        puis l'entamée ; la règle sert l'entamée (15) et la 40 entière."""
        product = self._product("Article FIFO Exemple 55")
        whole_72 = self._whole_pallet(product, 72)
        whole_40 = self._whole_pallet(product, 40)
        opened = self._opened_pallet(product, 72, 15)
        self._set_in_date(whole_72 | whole_40 | opened, "2024-01-01 00:00:00")
        self._loose_quants(product).write({"in_date": "2025-01-01 00:00:00"})

        picking = self._outbound_picking(product, 55, mode="fifo")

        self.assertEqual(picking.move_ids.state, "assigned")
        self.assertEqual(
            self._reserved_by_package(picking),
            {opened.package_id: 15, whole_40.package_id: 40},
        )
        self.assertFalse(picking.wms_native_topup)

    def test_fifo_older_in_date_wins_over_opened_pallet(self):
        product = self._product("Article FIFO Plus Ancienne")
        whole_72 = self._whole_pallet(product, 72)
        opened = self._opened_pallet(product, 72, 15)
        self._set_in_date(whole_72, "2023-01-01 00:00:00")
        self._set_in_date(opened, "2024-01-01 00:00:00")
        self._loose_quants(product).write({"in_date": "2025-01-01 00:00:00"})

        picking = self._outbound_picking(product, 30, mode="fifo")

        self.assertEqual(
            self._reserved_by_package(picking), {whole_72.package_id: 30}
        )

    def test_fifo_older_stock_outside_pallets_is_served_first(self):
        """Le stock hors palette candidate plus ancien (ici, les cartons sortis
        du colis de l'entamée, datés de 2019) passe d'abord : l'ordre FIFO
        prime, la réservation native le sert."""
        product = self._product("Article FIFO Vrac Ancien")
        opened = self._opened_pallet(product, 72, 15)
        self._set_in_date(opened, "2024-01-01 00:00:00")
        loose = self._loose_quants(product)
        self.assertEqual(sum(loose.mapped("quantity")), 57)

        picking = self._outbound_picking(product, 10, mode="fifo")

        self.assertEqual(self._reserved_by_package(picking), {self.env["stock.package"]: 10})
        self.assertFalse(picking.wms_native_topup)

    def _loose_then_whole_pallet_same_in_date(self, name, pallet_qty):
        """Un quant hors palette (40), créé d'abord, donc d'id plus petit,
        puis une palette entière de ``pallet_qty`` ; même date d'entrée :
        l'ordre d'Odoo (``in_date, id``) sert le stock hors palette d'abord."""
        product = self._product(name)
        self._loose_quant(product, 40)
        loose = self._loose_quants(product)
        pallet = self._whole_pallet(product, pallet_qty)
        self.assertLess(loose.id, pallet.package_id.quant_ids.id)
        (loose | pallet.package_id.quant_ids).write({"in_date": "2024-01-01 00:00:00"})
        return product, pallet

    def test_fifo_same_in_date_earlier_loose_stock_is_served_first(self):
        """À date d'entrée égale, ni entamée ni palette entière que le besoin
        couvre : l'ordre d'aujourd'hui sert le quant hors palette d'id plus
        petit, la palette (choisie par défaut) ne passe pas devant."""
        product, pallet = self._loose_then_whole_pallet_same_in_date(
            "Article FIFO Vrac Meme Date", 72
        )

        picking = self._outbound_picking(product, 30, mode="fifo")

        reserved = self._reserved_by_package(picking)
        self.assertEqual(reserved, {self.env["stock.package"]: 30})
        self.assertNotIn(pallet.package_id, reserved)

    def test_fifo_same_in_date_whole_pallet_the_demand_covers_goes_first(self):
        """Même cas, mais le besoin (40) couvre la palette entière de 40 : à
        date d'entrée égale, la règle la sert avant le stock hors palette."""
        product, pallet = self._loose_then_whole_pallet_same_in_date(
            "Article FIFO Vrac Meme Date Entiere", 40
        )

        picking = self._outbound_picking(product, 40, mode="fifo")

        self.assertEqual(self._reserved_by_package(picking), {pallet.package_id: 40})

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
            product, near_package, 30, expiry_date=self._future_expiry(30), lot=lot_near
        )
        far_package = self._package_with_quant(
            product, 30, lot=lot_far, name="PACK-LOT-002"
        )
        self._pallet(
            product, far_package, 30, expiry_date=self._future_expiry(150), lot=lot_far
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
                self._pallet(product, package, 40, expiry_date=self._future_expiry(60))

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
                        expiry_date=self._future_expiry(30),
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
                self._pallet(product, package, 10, expiry_date=self._future_expiry(60))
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
            product, package_b, 40, owner=self.other_owner, expiry_date=self._future_expiry(30)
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
                    expiry_date=self._future_expiry(30),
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
            product, package, quantity, owner=owner, expiry_date=self._future_expiry(30)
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
                self._pallet(product, package, 40, expiry_date=self._future_expiry(30))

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
            product, package, 40, owner=contact, expiry_date=self._future_expiry(30)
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
        pallet_a = self._pallet(product, package_a, 40, expiry_date=self._future_expiry(30))
        package_b = self._package_with_quant(
            product, 40, name="PACK-B-%s" % name, owner=self.other_owner
        )
        pallet_b = self._pallet(
            product, package_b, 40, owner=self.other_owner, expiry_date=self._future_expiry(60)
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
        self._pallet(product, package, 40, expiry_date=self._future_expiry(60))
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
        self._pallet(product, package, 10, expiry_date=self._future_expiry(60))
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
        self._pallet(product, package, 10, expiry_date=self._future_expiry(60))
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
        self._pallet(product, package, 40, expiry_date=self._future_expiry(60))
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
        self._pallet(covered, package, 20, expiry_date=self._future_expiry(60))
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
            expiry_date=self._future_expiry(30),
        )
        self._pallet(
            product,
            self._package_with_quant(product, 40, name="PACK-FREE-FEFO"),
            40,
            expiry_date=self._future_expiry(150),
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
    # Une DLC dépassée n'entre dans aucune réservation automatique 3PL.
    # ------------------------------------------------------------------
    def _expired_and_valid_pallets(self, name, valid_qty=30, expired_qty=30):
        today = fields.Date.context_today(
            self.env["wms.pallet"].with_context(tz=self.env.company.tz or "UTC")
        )
        product = self._product(name)
        expired = self._pallet(
            product,
            self._package_with_quant(product, expired_qty, name="PACK-EXP-%s" % name),
            expired_qty,
            expiry_date=today - timedelta(days=1),
        )
        valid = self._pallet(
            product,
            self._package_with_quant(product, valid_qty, name="PACK-OK-%s" % name),
            valid_qty,
            expiry_date=today + timedelta(days=1),
        )
        return product, expired, valid

    def test_expired_pallet_excluded_from_fefo_fifo_and_native_reservation(self):
        for mode in ("fefo", "fifo", "article", "palette_entamee"):
            with self.subTest(mode=mode):
                product, expired, valid = self._expired_and_valid_pallets(
                    "Article DLC %s" % mode
                )
                expired.package_id.quant_ids.write({"in_date": "2020-01-01 00:00:00"})
                picking = self._outbound_picking(product, 20, mode=mode)
                self.assertEqual(self._reserved_by_package(picking), {valid.package_id: 20})
                self.assertNotIn(expired.package_id, picking.move_ids.move_line_ids.package_id)

    def test_expired_pallet_is_not_used_for_native_topup(self):
        product, expired, valid = self._expired_and_valid_pallets(
            "Article DLC complément", valid_qty=5
        )
        picking = self._outbound_picking(product, 10, mode="fefo")
        self.assertEqual(self._reserved_by_package(picking), {valid.package_id: 5})
        self.assertNotIn(expired.package_id, picking.move_ids.move_line_ids.package_id)

    def test_expired_precise_and_imposed_pallets_explain_refusal(self):
        product, expired, _valid = self._expired_and_valid_pallets("Article DLC imposée")
        for kwargs in (
            {"mode": "palette_precise", "pallet": expired},
            {"restrict_pallet": expired},
        ):
            with self.subTest(kwargs=kwargs):
                picking = self._outbound_picking(product, 10, **kwargs)
                self.assertFalse(picking.move_ids.move_line_ids)
                messages = picking.message_ids.filtered(
                    lambda msg: expired.name in (msg.body or "")
                    and "DLC dépassée" in (msg.body or "")
                )
                self.assertEqual(len(messages), 1)
                picking.action_assign()
                self.assertFalse(picking.move_ids.move_line_ids)
                self.assertEqual(
                    len(
                        picking.message_ids.filtered(
                            lambda msg: expired.name in (msg.body or "")
                            and "DLC dépassée" in (msg.body or "")
                        )
                    ),
                    1,
                )

    def test_valid_move_imposed_pallet_prevails_over_expired_precise_pallet(self):
        product, expired, valid = self._expired_and_valid_pallets(
            "Article priorité palette mouvement"
        )
        picking = self._outbound_picking(
            product,
            10,
            mode="palette_precise",
            pallet=expired,
            restrict_pallet=valid,
        )
        self.assertEqual(self._reserved_by_package(picking), {valid.package_id: 10})
        self.assertFalse(
            picking.message_ids.filtered(
                lambda msg: expired.name in (msg.body or "")
                and "DLC dépassée" in (msg.body or "")
            )
        )

    def test_expired_imposed_lot_explains_refusal(self):
        today = fields.Date.context_today(
            self.env["wms.pallet"].with_context(tz=self.env.company.tz or "UTC")
        )
        product = self._product("Article lot DLC dépassée", tracking="lot")
        lot = self.env["stock.lot"].create(
            {"name": "LOT-EXPIRED", "product_id": product.id}
        )
        package = self._package_with_quant(product, 10, lot=lot, name="PACK-LOT-EXP")
        pallet = self._pallet(
            product, package, 10, expiry_date=today - timedelta(days=1), lot=lot
        )
        other_lot = self.env["stock.lot"].create(
            {"name": "LOT-OTHER-VALID", "product_id": product.id}
        )
        other_package = self._package_with_quant(
            product, 10, lot=other_lot, name="PACK-OTHER-VALID"
        )
        self._pallet(product, other_package, 10, expiry_date=today, lot=other_lot)
        picking = self._outbound_picking(
            product, 5, mode="lot_impose", restrict_lot=lot
        )
        self.assertFalse(picking.move_ids.move_line_ids)
        self.assertEqual(picking.move_ids.quantity, 0)
        self.assertEqual(
            len(
                picking.message_ids.filtered(
                    lambda msg: pallet.name in (msg.body or "")
                    and lot.name in (msg.body or "")
                    and "DLC dépassée" in (msg.body or "")
                )
            ),
            1,
        )

    def test_draft_expired_received_pallet_explains_imposed_lot_refusal(self):
        """La réaffectation précède le passage de la palette reçue à stored."""
        product = self._product("Article lot DLC réception", tracking="lot")
        lot = self.env["stock.lot"].create(
            {"name": "LOT-RECEIPT-EXPIRED", "product_id": product.id}
        )
        reservation_method = self.picking_type_out.reservation_method
        self.picking_type_out.reservation_method = "manual"
        try:
            outgoing = self._outbound_picking(
                product, 5, mode="lot_impose", restrict_lot=lot
            )
        finally:
            self.picking_type_out.reservation_method = reservation_method
        self.assertFalse(outgoing.move_ids.move_line_ids)

        package = self._package_with_quant(
            product, 5, lot=lot, name="PACK-RECEIPT-EXPIRED"
        )
        today = fields.Date.context_today(
            self.env["wms.pallet"].with_context(tz=self.env.company.tz or "UTC")
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": product.id,
                "sanitary_category_id": self.category.id,
                "carton_qty": 5,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
                "lot_line_ids": [
                    (0, 0, {
                        "carton_qty": 5,
                        "lot_id": lot.id,
                        "expiry_date": today - timedelta(days=1),
                    })
                ],
            }
        )
        self.assertEqual(pallet.state, "draft")
        self.assertEqual(pallet.company_id, outgoing.company_id)
        self.assertFalse(self.stock._wms_is_quarantine_area())

        outgoing.action_assign()
        self.assertFalse(outgoing.move_ids.move_line_ids)
        self.assertEqual(outgoing.move_ids.quantity, 0)
        self.assertTrue(
            outgoing.message_ids.filtered(
                lambda msg: pallet.name in (msg.body or "")
                and lot.name in (msg.body or "")
                and "DLC dépassée" in (msg.body or "")
            )
        )

    def test_forced_imposed_lot_uses_valid_stock_for_forced_quantity(self):
        product = self._product("Article lot forcé DLC", tracking="lot")
        lot = self.env["stock.lot"].create(
            {"name": "LOT-FORCE-VALID", "product_id": product.id}
        )
        valid_package = self._package_with_quant(
            product, 10, lot=lot, name="PACK-FORCE-VALID"
        )
        valid = self._pallet(
            product,
            valid_package,
            10,
            lot=lot,
            expiry_date=self._future_expiry(1),
        )
        expired_package = self._package_with_quant(
            product, 10, lot=lot, name="PACK-FORCE-EXPIRED"
        )
        expired = self._pallet(
            product,
            expired_package,
            10,
            lot=lot,
            expiry_date=self._future_expiry(-1),
        )
        reservation_method = self.picking_type_out.reservation_method
        self.picking_type_out.reservation_method = "manual"
        try:
            picking = self._outbound_picking(
                product, 20, mode="lot_impose", restrict_lot=lot
            )
        finally:
            self.picking_type_out.reservation_method = reservation_method
        move = picking.move_ids
        self.assertEqual(move.quantity, 0)

        move._action_assign(force_qty=5)
        self.assertEqual(move.quantity, 5)
        self.assertEqual(move.move_line_ids.package_id, valid.package_id)
        self.assertFalse(expired.package_id.quant_ids.reserved_quantity)
        self.assertFalse(
            picking.message_ids.filtered(
                lambda msg: "DLC dépassée" in (msg.body or "")
            )
        )

    def test_imposed_lot_expiry_reason_converts_move_unit_to_product_unit(self):
        product = self._product("Article lot DLC douzaines", tracking="lot")
        dozen = self.env.ref("uom.product_uom_dozen")
        lot = self.env["stock.lot"].create(
            {"name": "LOT-DLC-DOZEN", "product_id": product.id}
        )
        valid = self._pallet(
            product,
            self._package_with_quant(product, 12, lot=lot, name="PACK-DOZEN-VALID"),
            12,
            lot=lot,
            expiry_date=self._future_expiry(1),
        )
        expired = self._pallet(
            product,
            self._package_with_quant(product, 12, lot=lot, name="PACK-DOZEN-EXPIRED"),
            12,
            lot=lot,
            expiry_date=self._future_expiry(-1),
        )
        self.assertEqual(dozen._compute_quantity(2, product.uom_id), 24)
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": self.owner.id,
                "owner_id": self.owner.id,
                "wms_picking_strategy": "lot_impose",
            }
        )
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "uom_id": dozen.id,
                "product_uom_qty": 2,
                "restrict_lot_id": lot.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            }
        )
        picking.action_confirm()
        self.assertNotIn(expired.package_id, move.move_line_ids.package_id)
        self.assertTrue(
            picking.message_ids.filtered(
                lambda msg: expired.name in (msg.body or "")
                and lot.name in (msg.body or "")
                and "DLC dépassée" in (msg.body or "")
            )
        )
        self.assertEqual(valid.package_id.quant_ids.reserved_quantity, 0)

    def _validate_stock_arrival(self, product, internal=False):
        source = self.other_internal_loc if internal else self.supplier_loc
        picking_type = self.internal_picking_type if internal else self.picking_type_in
        if internal:
            self.env["stock.quant"].create(
                {
                    "product_id": product.id,
                    "location_id": source.id,
                    "quantity": 5,
                    "owner_id": self.other_owner.id,
                }
            )
        picking_vals = {
            "picking_type_id": picking_type.id,
            "location_id": source.id,
            "location_dest_id": self.stock.id,
        }
        if not internal:
            picking_vals["owner_id"] = self.owner.id
        arrival = self.env["stock.picking"].create(picking_vals)
        self.env["stock.move"].create(
            {
                "picking_id": arrival.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": 5,
                "location_id": source.id,
                "location_dest_id": self.stock.id,
            }
        )
        arrival.action_confirm()
        arrival.action_assign()
        line_vals = {"quantity": 5, "picked": True}
        if not internal:
            line_vals["owner_id"] = self.owner.id
        arrival.move_line_ids.write(line_vals)
        arrival.button_validate()
        return arrival

    def test_receipt_succeeds_when_pending_imposed_pallet_expires(self):
        with freeze_time("2026-11-23 12:00:00"):
            product = self._product("Article DLC attente réception")
            package = self._package_with_quant(product, 10)
            pallet = self._pallet(
                product, package, 10, expiry_date=date(2026, 11, 24)
            )
            outgoing = self._outbound_picking(product, 10, restrict_pallet=pallet)
            outgoing.move_ids._do_unreserve()
        with freeze_time("2026-11-25 12:00:00"):
            arrival = self._validate_stock_arrival(product)
            self.assertEqual(arrival.state, "done")
            self.assertFalse(outgoing.move_ids.move_line_ids)
            self.assertTrue(
                outgoing.message_ids.filtered(
                    lambda msg: pallet.name in (msg.body or "")
                    and "DLC dépassée" in (msg.body or "")
                )
            )

    def test_internal_transfer_succeeds_when_pending_precise_pallet_expires(self):
        with freeze_time("2026-11-23 12:00:00"):
            product = self._product("Article DLC attente transfert")
            package = self._package_with_quant(product, 10)
            pallet = self._pallet(
                product, package, 10, expiry_date=date(2026, 11, 24)
            )
            outgoing = self._outbound_picking(
                product, 10, mode="palette_precise", pallet=pallet
            )
            outgoing.move_ids._do_unreserve()
        with freeze_time("2026-11-25 12:00:00"):
            transfer = self._validate_stock_arrival(product, internal=True)
            self.assertEqual(transfer.state, "done")
            self.assertFalse(outgoing.move_ids.move_line_ids)
            self.assertTrue(
                outgoing.message_ids.filtered(
                    lambda msg: pallet.name in (msg.body or "")
                    and "DLC dépassée" in (msg.body or "")
                )
            )

    def test_expiry_today_and_missing_remain_reservable(self):
        today = fields.Date.context_today(
            self.env["wms.pallet"].with_context(tz=self.env.company.tz or "UTC")
        )
        product = self._product("Article DLC aujourd'hui")
        today_pallet = self._pallet(
            product,
            self._package_with_quant(product, 10, name="PACK-DLC-TODAY"),
            10,
            expiry_date=today,
        )
        no_dlc = self._pallet(
            product, self._package_with_quant(product, 10, name="PACK-NO-DLC"), 10
        )
        picking = self._outbound_picking(product, 15, mode="fefo")
        self.assertEqual(
            self._reserved_by_package(picking),
            {today_pallet.package_id: 10, no_dlc.package_id: 5},
        )

    def test_company_local_day_controls_expiry_at_month_boundary(self):
        with freeze_time("2026-11-30 11:30:00"):
            self.env.company.tz = "Pacific/Auckland"  # 1 December locally.
            product = self._product("Article DLC fuseau société")
            expired = self._pallet(
                product,
                self._package_with_quant(product, 10, name="PACK-TZ-EXPIRED"),
                10,
                expiry_date=date(2026, 11, 30),
            )
            valid = self._pallet(
                product,
                self._package_with_quant(product, 10, name="PACK-TZ-TODAY"),
                10,
                expiry_date=date(2026, 12, 1),
            )
            picking = self._outbound_picking(product, 10, mode="article")
            self.assertEqual(self._reserved_by_package(picking), {valid.package_id: 10})
            self.assertNotIn(expired.package_id, picking.move_ids.move_line_ids.package_id)

    def test_non_3pl_outbound_keeps_native_expired_pallet(self):
        self.env.company.wms_3pl = False
        product, expired, _valid = self._expired_and_valid_pallets(
            "Article DLC société non 3PL"
        )
        expired.package_id.quant_ids.write({"in_date": "2020-01-01 00:00:00"})
        picking = self._outbound_picking(product, 10, mode="fefo")
        self.assertEqual(self._reserved_by_package(picking), {expired.package_id: 10})

    def test_internal_move_and_strict_gather_keep_expired_pallet(self):
        product, expired, _valid = self._expired_and_valid_pallets("Article DLC interne")
        quant = self.env["stock.quant"].with_context(
            wms_outbound_expiry_company_id=self.env.company.id
        )
        self.assertEqual(
            quant._get_available_quantity(
                product,
                self.stock,
                package_id=expired.package_id,
                owner_id=self.owner,
                strict=True,
            ),
            30,
        )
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
                "product_uom_qty": 10,
                "location_id": self.stock.id,
                "location_dest_id": self.other_internal_loc.id,
            }
        )
        picking.action_confirm()
        self.assertEqual(picking.move_ids.move_line_ids.package_id, expired.package_id)

    def test_expired_pallet_can_be_entered_manually_on_outgoing_line(self):
        product, expired, _valid = self._expired_and_valid_pallets(
            "Article DLC retour manuel"
        )
        picking = self._outbound_picking(product, 5, mode="article")
        picking.move_ids._do_unreserve()
        self.assertFalse(picking.move_ids.move_line_ids)
        line = self.env["stock.move.line"].create(
            {
                "move_id": picking.move_ids.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "package_id": expired.package_id.id,
                "owner_id": self.owner.id,
                "quantity": 5,
            }
        )
        self.assertEqual(line.package_id, expired.package_id)

    def test_chained_outgoing_does_not_auto_reserve_expired_pallet(self):
        """La chaîne réserve par lignes d'origine puis par recherche stricte."""
        product = self._product("Article DLC chaîne")
        incoming = self.env["stock.move"].create(
            {
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": 10,
                "location_id": self.supplier_loc.id,
                "location_dest_id": self.stock.id,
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
        outgoing = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": 10,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "move_orig_ids": [(4, incoming.id)],
                "procure_method": "make_to_order",
            }
        )
        (incoming | outgoing)._action_confirm(merge=False)
        incoming._action_assign()
        package = self.env["stock.package"].create({"name": "PACK-DLC-CHAIN"})
        incoming.move_line_ids.write(
            {
                "result_package_id": package.id,
                "owner_id": self.owner.id,
                "quantity": 10,
                "picked": True,
            }
        )
        incoming._action_done()
        outgoing._do_unreserve()
        expired = self._pallet(
            product, package, 10, expiry_date=self._future_expiry(-1)
        )
        outgoing._action_assign()
        self.assertNotIn(expired.package_id, outgoing.move_line_ids.package_id)
        self.assertEqual(outgoing.quantity, 0)

    # ------------------------------------------------------------------
    # Palette imposée sur le mouvement (colonne « Palette » d'une demande)
    # ------------------------------------------------------------------
    def _imposed_pallet_stock(self, name, imposed_qty):
        """Une palette proche, l'imposée à DLC lointaine, du vrac."""
        product = self._product(name)
        self._pallet(
            product,
            self._package_with_quant(product, 40, name="PACK-NEAR-%s" % name),
            40,
            expiry_date=self._future_expiry(60),
        )
        imposed = self._pallet(
            product,
            self._package_with_quant(product, imposed_qty, name="PACK-IMP-%s" % name),
            imposed_qty,
            expiry_date=self._future_expiry(240),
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


@tagged("post_install", "-at_install")
class TestExpiredPalletQuarantineSource(TransactionCase):
    def test_expired_imposed_pallet_is_served_from_quarantine_source(self):
        # Le point d'entrée réel n'existe qu'avec wms_relay_zone. La porte
        # d'intégration de ce test l'installe explicitement.
        if "wms_relay_kind" not in self.env["stock.location"]._fields:
            return
        owner = self.env["res.partner"].create({"name": "Client DLC quarantaine"})
        category_vals = {"name": "PEC DLC quarantaine"}
        if "code" in self.env["wms.zone.category"]._fields:
            category_vals["code"] = "DLC_QUAR"
        category = self.env["wms.zone.category"].create(category_vals)
        product = self.env["product.product"].create(
            {
                "name": "Article DLC quarantaine",
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )
        stock = self.env.ref("stock.stock_location_stock")
        quarantine = self.env["stock.location"].create(
            {
                "name": "Quarantaine DLC stratégie",
                "usage": "internal",
                "location_id": stock.id,
                "wms_is_relay_zone": True,
                "wms_relay_kind": "quarantaine",
            }
        )
        self.assertTrue(quarantine._wms_is_quarantine_area())
        package = self.env["stock.package"].create({"name": "PACK-DLC-QUAR"})
        self.env["stock.quant"].create(
            {
                "product_id": product.id,
                "location_id": quarantine.id,
                "quantity": 10,
                "package_id": package.id,
                "owner_id": owner.id,
            }
        )
        today = fields.Date.context_today(
            self.env["wms.pallet"].with_context(tz=self.env.company.tz or "UTC")
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": product.id,
                "sanitary_category_id": category.id,
                "carton_qty": 10,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "package_id": package.id,
                "lot_line_ids": [
                    (0, 0, {
                        "carton_qty": 10,
                        "expiry_date": today - timedelta(days=1),
                    })
                ],
            }
        )
        pallet.state = "stored"
        self.assertLess(pallet.expiry_date, today)
        for mode in ("move", "palette_precise", "fefo"):
            with self.subTest(mode=mode):
                picking_vals = {
                    "picking_type_id": self.env.ref("stock.picking_type_out").id,
                    "location_id": quarantine.id,
                    "location_dest_id": self.env.ref("stock.stock_location_customers").id,
                    "partner_id": owner.id,
                    "owner_id": owner.id,
                    "wms_picking_strategy": (
                        "palette_precise" if mode == "palette_precise" else "fefo"
                    ),
                }
                if mode == "palette_precise":
                    picking_vals["wms_picking_strategy_pallet_id"] = pallet.id
                picking = self.env["stock.picking"].create(picking_vals)
                move_vals = {
                    "picking_id": picking.id,
                    "product_id": product.id,
                    "uom_id": product.uom_id.id,
                    "product_uom_qty": 5,
                    "location_id": quarantine.id,
                    "location_dest_id": picking.location_dest_id.id,
                }
                if mode == "move":
                    move_vals["wms_restrict_pallet_id"] = pallet.id
                move = self.env["stock.move"].create(move_vals)
                picking.action_confirm()
                self.assertEqual(move.move_line_ids.package_id, package)
                self.assertEqual(move.quantity, 5)
                self.assertFalse(
                    picking.message_ids.filtered(
                        lambda msg: "DLC dépassée" in (msg.body or "")
                    )
                )
                move._do_unreserve()
