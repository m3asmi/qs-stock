# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'écran de scan suit la fiche de contrôle et avertit d'une position prise.

La validation de la réception n'accepte que la destination que la fiche de
contrôle retient pour la palette : l'écran la propose donc avant le moteur.
``wms_reception_control`` la donne (``wms_scan_enforce``, dont ce module
dépend, en dépend) ; son crochet est ici simulé.

Une destination au-delà de sa capacité, dont une position « vide seulement »
qu'une autre palette doit rejoindre, avertit à l'écran sans bloquer
(décision du 11 octobre 2026).
"""

from unittest.mock import patch

from odoo.fields import Command
from odoo.tests.common import TransactionCase, tagged

AWAITED_REASON = "another pallet is on its way to it"
RETAINED_REASON = "Emplacement retenu à la fiche de contrôle."


@tagged("post_install", "-at_install")
class TestRetainedDestination(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.owner = cls.env["res.partner"].create({"name": "Client fiche retenue"})
        category_vals = {"name": "PEC fiche retenue"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_SCAN_RETAINED"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        product_vals = {"name": "Article fiche retenue", "is_storable": True}
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            product_vals["wms_zone_category_id"] = cls.category.id
        cls.product = cls.env["product.product"].create(product_vals)
        cls.package = cls.env["stock.package"].create({"name": "PAL-RETENUE-1"})
        cls.pallet = cls._pallet(cls.package)
        cls.picking = cls.env["stock.picking"].create(
            {
                "picking_type_id": cls.env.ref("stock.warehouse0").in_type_id.id,
                "location_id": cls.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": cls.stock.id,
            }
        )
        cls.retained = cls._position("allow empty", "empty")
        cls.engine_class = type(cls.env["wms.location.engine"])
        cls.picking_class = type(cls.env["stock.picking"])

    @classmethod
    def _pallet(cls, package):
        return cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.category.id,
                "carton_qty": 5,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "package_id": package.id,
            }
        )

    @classmethod
    def _position(cls, name, rule):
        category = cls.env["stock.storage.category"].create(
            {"name": "Position %s" % name, "allow_new_product": rule}
        )
        vals = {
            "name": "Position %s" % name,
            "usage": "internal",
            "location_id": cls.stock.id,
            "storage_category_id": category.id,
        }
        if "wms_zone_category_id" in cls.env["stock.location"]._fields:
            vals["wms_zone_category_id"] = cls.category.id
        return cls.env["stock.location"].create(vals)

    def _wizard(self, **vals):
        return self.env["wiz.stock.barcodes.read.picking"].new(
            {
                "picking_type_code": "incoming",
                "picking_id": self.picking.id,
                "result_package_id": self.package.id,
                **vals,
            }
        )

    def _retained_hook(self, location, reason):
        return patch.object(
            self.picking_class,
            "_wms_retained_destination",
            create=True,
            return_value=(location, reason),
        )

    def test_the_location_retained_by_the_control_sheet_is_proposed(self):
        """PAL-00012 : la fiche retient une position, l'écran la propose."""
        suggest = patch.object(self.engine_class, "suggest_location_with_reason")
        with self._retained_hook(self.retained, RETAINED_REASON) as hook, suggest as engine:
            wizard = self._wizard()
            self.assertEqual(wizard.wms_suggested_location_id, self.retained)
            self.assertEqual(wizard.wms_suggestion_reason, RETAINED_REASON)
            # The only destination validation accepts: no other rank beside it.
            self.assertFalse(wizard.wms_suggested_location_2_id)
            self.assertFalse(wizard.wms_suggested_location_3_id)
            self.assertEqual(
                wizard.wms_suggested_capacity,
                self.env["wms.location.engine"].wms_capacity_hint(
                    self.pallet, self.retained
                ),
            )
        self.assertEqual(hook.call_args.args[0], self.pallet)
        engine.assert_not_called()

    def test_without_a_retained_location_the_engine_proposes(self):
        engine_choice = self._position("engine", "mixed")
        suggest = patch.object(
            self.engine_class,
            "suggest_location_with_reason",
            return_value=(engine_choice, "Classement"),
        )
        empty = self.env["stock.location"]
        with self._retained_hook(empty, False), suggest:
            wizard = self._wizard()
            self.assertEqual(wizard.wms_suggested_location_id, engine_choice)
            self.assertEqual(wizard.wms_suggestion_reason, "Classement")

    def test_the_engine_proposes_only_in_the_reception_warehouse(self):
        """Recette du 27 octobre 2026 : la case proposée doit pouvoir être
        validée, donc rester dans l'entrepôt de la réception."""
        seen = []
        engine_class = self.engine_class

        def suggest(engine, pallet, limit=1):
            seen.append(engine.env.context.get("wms_warehouse_id"))
            return self.env["stock.location"], False

        with self._retained_hook(self.env["stock.location"], False), patch.object(
            engine_class,
            "suggest_location_with_reason",
            autospec=True,
            side_effect=suggest,
        ):
            self._wizard().wms_suggested_location_id  # noqa: B018
        self.assertEqual(seen, [self.stock.warehouse_id.id])

    def _send_other_pallet(self, location):
        """Une autre palette en route vers ``location`` : une ligne ouverte."""
        source = self.env["stock.location"].create(
            {"name": "Quai fiche retenue", "usage": "internal",
             "location_id": self.stock.id}
        )
        self.env["stock.quant"]._update_available_quantity(self.product, source, 5.0)
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 5.0,
                "uom_id": self.product.uom_id.id,
                "location_id": source.id,
                "location_dest_id": location.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        other = self.env["stock.package"].create({"name": "PAL-RETENUE-2"})
        self._pallet(other)
        move.move_line_ids.write(
            {"location_dest_id": location.id, "result_package_id": other.id}
        )
        self.env.flush_all()

    def test_a_position_awaited_by_another_pallet_warns_on_the_scan_screen(self):
        """PAL-00013 scannée vers la position où PAL-00012 est en route."""
        self._send_other_pallet(self.retained)
        wizard = self._wizard(
            location_dest_id=self.retained.id,
            product_id=self.product.id,
            product_qty=5.0,
        )
        self.assertIn(AWAITED_REASON, wizard.wms_destination_warning)
        self.assertIn(self.retained.display_name, wizard.wms_destination_warning)

    def test_a_free_destination_does_not_warn(self):
        mixed = self._position("mixed", "mixed")
        self._send_other_pallet(mixed)
        wizard = self._wizard(
            location_dest_id=mixed.id, product_id=self.product.id, product_qty=5.0
        )
        self.assertFalse(wizard.wms_destination_warning)
        wizard = self._wizard(
            location_dest_id=self.retained.id,
            product_id=self.product.id,
            product_qty=5.0,
        )
        self.assertFalse(wizard.wms_destination_warning)

    def _scan_putaway(self, position):
        """Rangement scanné sans confirmation manuelle : palette, puis
        ``position`` ; l'écran confirme seul dès que tout est lu."""
        shelf = self.env["stock.location"].create(
            {"name": "Quai scan retenu", "usage": "internal",
             "location_id": self.stock.id}
        )
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": shelf.id,
                "quantity": 5,
                "package_id": self.package.id,
                "owner_id": self.owner.id,
            }
        )
        group = self.env.ref("stock_barcodes.stock_barcodes_option_group_picking_internal")
        group.is_manual_confirm = False
        picking_type = self.env["stock.picking.type"].create(
            {
                "name": "Rangement scan retenu",
                "code": "internal",
                "sequence_code": "T237",
                "warehouse_id": self.stock.warehouse_id.id,
                "default_location_src_id": shelf.id,
                "default_location_dest_id": self.stock.id,
                "barcode_option_group_id": group.id,
            }
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": shelf.id,
                "location_dest_id": self.stock.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 5,
                            "uom_id": self.product.uom_id.id,
                            "location_id": shelf.id,
                            "location_dest_id": self.stock.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        # Le scan d'un colis exige le groupe des colis.
        picker = self.env["res.users"].create(
            {
                "name": "Cariste scan retenu",
                "login": "cariste.scan.retenu",
                "group_ids": [
                    Command.set(
                        [
                            self.env.ref("stock.group_stock_user").id,
                            self.env.ref("stock.group_tracking_lot").id,
                            self.env.ref("stock.group_production_lot").id,
                        ]
                    )
                ],
            }
        )
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(picker)
            .browse(picking.with_user(picker).action_barcode_scan()["res_id"])
        )
        self._read(screen, self.package.name)
        # La quantité saisie, l'écran attend la destination.
        screen.product_qty = 5
        screen.action_show_step()
        self._read(screen, position.barcode)
        return picking, screen

    def _read(self, screen, barcode):
        screen._barcode_scanned = barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def test_an_automatic_confirmation_keeps_the_warning_on_screen(self):
        """Sans confirmation manuelle, la ligne est écrite au scan de la
        destination : l'avertissement reste dans la zone de message."""
        self.retained.barcode = "LOC-T237-RETENUE"
        self._send_other_pallet(self.retained)
        picking, screen = self._scan_putaway(self.retained)
        line = picking.move_line_ids.filtered("barcode_scanned")
        self.assertEqual(line.location_dest_id, self.retained, screen.message)
        self.assertIn(AWAITED_REASON, screen.message)

    def test_the_warning_is_rendered_on_the_scan_screen(self):
        arch = self.env["wiz.stock.barcodes.read.picking"].get_view(
            self.env.ref("stock_barcodes.view_stock_barcodes_read_picking_form").id
        )["arch"]
        self.assertIn("wms_destination_warning", arch)
