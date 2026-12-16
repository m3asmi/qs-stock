# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une palette non annoncée reçoit son colis dès sa ligne de contrôle.

Décision de Rachid du 12 novembre 2026 : la palette ajoutée à quai,
sans listing ou en plus du listing, est étiquetée au camion. Son colis, nommé
d'après elle, naît avec sa ligne de contrôle (et quand la ligne change de
palette) ; la validation ne lui en crée pas un second. Une ligne retirée avant
la validation emporte le colis né pour elle, s'il est encore vide.
"""

from datetime import date

from lxml import etree

from odoo.exceptions import AccessError
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestUnannouncedPalletLabel(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Label Client"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Label Category", "code": "LABEL_ARRIVAL_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Label Product",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        vals = {
            "picking_type_id": cls.env.ref("stock.warehouse0").in_type_id.id,
            "location_id": cls.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": cls.stock_location.id,
            "owner_id": cls.owner.id,
        }
        if "wms_valeur_declaree" in cls.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 100.0
        cls.picking = cls.env["stock.picking"].create(vals)
        cls.control = cls.env["wms.reception.control"].create(
            {"picking_id": cls.picking.id, "owner_id": cls.owner.id}
        )
        # Ni responsable, ni sudo : le magasinier qui saisit la ligne (I5).
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier étiquette à quai",
                "login": "magasinier.etiquette.quai",
                "group_ids": [(6, 0, [cls.env.ref("stock.group_stock_user").id])],
            }
        )
        cls.manager = cls.env["res.users"].create(
            {
                "name": "Responsable étiquette à quai",
                "login": "responsable.etiquette.quai",
                "group_ids": [(6, 0, [cls.env.ref("stock.group_stock_manager").id])],
            }
        )

    def _pallet(self, cartons=10):
        return self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.category.id,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": cartons,
                "declared_value": 100.0,
            }
        )

    def _new_control(self):
        """Une autre réception et sa fiche : une réception n'en porte qu'une."""
        picking = self.picking.copy()
        return self.env["wms.reception.control"].create(
            {"picking_id": picking.id, "owner_id": self.owner.id}
        )

    def _line(self, pallet, user=None, control=None):
        model = self.env["wms.reception.control.line"].with_user(user or self.picker)
        return model.create(
            {
                "control_id": (control or self.control).id,
                "pallet_id": pallet.id,
                "product_id": self.product.id,
                "quantity": pallet.carton_qty,
                "uom_id": self.product.uom_id.id,
                "carton_qty": pallet.carton_qty,
                "expiry_date": date(2027, 12, 31),
            }
        )

    def _packages_named(self, pallet):
        return self.env["stock.package"].search([("name", "=", pallet.name)])

    # C1, I1, I2, I5
    def test_a_line_gives_its_pallet_a_package_named_after_it(self):
        pallet = self._pallet()
        self.assertFalse(pallet.package_id)
        self._line(pallet)
        package = pallet.package_id
        self.assertTrue(package, "la palette a son colis dès sa ligne")
        self.assertEqual(package.name, pallet.name)
        self.assertEqual(package.name, pallet.barcode, "l'étiquette se scanne")
        self.assertEqual(self._packages_named(pallet), package, "un seul colis")
        self.assertFalse(package.quant_ids, "colis vide jusqu'à la validation")
        self.assertFalse(package.package_type_id, "aucune autre valeur posée")
        self.assertEqual(pallet.state, "draft")

    # C2, I4
    def test_print_labels_from_the_sheet_prints_its_label(self):
        pallet = self._pallet()
        self._line(pallet)
        action = self.control.with_user(self.picker).action_print_pallet_labels()
        self.assertEqual(action["type"], "ir.actions.report")
        self.assertEqual(action["context"]["active_ids"], pallet.package_id.ids)

    # C4, Q1
    def test_removed_line_drops_its_empty_package(self):
        pallet = self._pallet()
        line = self._line(pallet)
        package = pallet.package_id
        self.assertTrue(package)
        line.with_user(self.manager).unlink()
        self.assertFalse(package.exists(), "le colis vide né pour la ligne part")
        self.assertFalse(pallet.package_id)
        self.assertFalse(self._packages_named(pallet))

    # Q1 : la fiche supprimée emporte ses lignes par cascade, sans passer par
    # leur ``unlink`` ; la règle s'applique aussi.
    def test_deleted_sheet_drops_its_lines_empty_packages(self):
        control = self._new_control()
        pallet = self._pallet()
        self._line(pallet, control=control)
        package = pallet.package_id
        self.assertTrue(package)
        control.with_user(self.manager).unlink()
        self.assertFalse(package.exists(), "le colis vide né pour la ligne part")
        self.assertFalse(pallet.package_id)

    def test_deleted_sheet_keeps_a_package_holding_stock(self):
        control = self._new_control()
        pallet = self._pallet()
        self._line(pallet, control=control)
        package = pallet.package_id
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.stock_location, 1, package_id=package
        )
        control.with_user(self.manager).unlink()
        self.assertTrue(package.exists(), "un colis qui porte du stock reste")
        self.assertEqual(pallet.package_id, package)

    # I1, Q1
    def test_line_moved_to_another_pallet_moves_the_package(self):
        first, second = self._pallet(), self._pallet(8)
        line = self._line(first)
        package = first.package_id
        self.assertTrue(package)
        line.with_user(self.picker).write(
            {"pallet_id": second.id, "quantity": 8, "carton_qty": 8}
        )
        self.assertFalse(package.exists(), "le colis de l'ancienne palette part")
        self.assertFalse(first.package_id)
        self.assertTrue(second.package_id)
        self.assertEqual(second.package_id.name, second.name)

    # C5
    def test_a_pallet_with_a_package_keeps_it(self):
        pallet = self._pallet()
        kept = self.env["stock.package"].create({"name": "LABEL-KEPT"})
        pallet.package_id = kept
        line = self._line(pallet)
        self.assertEqual(pallet.package_id, kept)
        self.assertFalse(self._packages_named(pallet), "aucun colis de plus")
        # Q1 : un colis qui ne porte pas le nom de la palette n'est pas né
        # pour la ligne ; il reste.
        line.with_user(self.manager).unlink()
        self.assertTrue(kept.exists())
        self.assertEqual(pallet.package_id, kept)

    # Q1
    def test_removed_line_keeps_a_package_holding_stock(self):
        pallet = self._pallet()
        line = self._line(pallet)
        package = pallet.package_id
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.stock_location, 1, package_id=package
        )
        line.with_user(self.manager).unlink()
        self.assertTrue(package.exists(), "un colis qui porte du stock reste")
        self.assertEqual(pallet.package_id, package)

    # Q1
    def test_removed_line_keeps_a_package_with_a_move_line(self):
        pallet = self._pallet()
        line = self._line(pallet)
        package = pallet.package_id
        move = self.env["stock.move"].create(
            {
                "picking_id": self.picking.id,
                "product_id": self.product.id,
                "product_uom_qty": 10,
                "uom_id": self.product.uom_id.id,
                "location_id": self.picking.location_id.id,
                "location_dest_id": self.stock_location.id,
            }
        )
        self.env["stock.move.line"].create(
            {
                "move_id": move.id,
                "picking_id": self.picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "quantity": 0.0,
                "location_id": self.picking.location_id.id,
                "location_dest_id": self.stock_location.id,
                "result_package_id": package.id,
            }
        )
        line.with_user(self.manager).unlink()
        self.assertTrue(package.exists(), "un colis qu'une ligne de stock vise reste")
        self.assertEqual(pallet.package_id, package)

    # Verrou du colis (décision du 13 novembre 2026) : vider le colis d'une
    # palette en plus étiquetée lui rendrait la dispense de scan.
    def test_picker_cannot_clear_or_change_the_package_of_a_controlled_pallet(self):
        pallet = self._pallet()
        self._line(pallet)
        package = pallet.package_id
        other = self.env["stock.package"].create({"name": "LABEL-OTHER"})
        for value in (False, other.id):
            with self.assertRaisesRegex(AccessError, pallet.name):
                pallet.with_user(self.picker).write({"package_id": value})
        self.assertEqual(pallet.package_id, package)

    def test_stock_manager_may_clear_the_package_of_a_controlled_pallet(self):
        pallet = self._pallet()
        self._line(pallet)
        pallet.with_user(self.manager).write({"package_id": False})
        self.assertFalse(pallet.package_id)

    def test_picker_may_clear_the_package_of_a_pallet_on_no_control_line(self):
        pallet = self._pallet()
        pallet.package_id = self.env["stock.package"].create({"name": pallet.name})
        pallet.with_user(self.picker).write({"package_id": False})
        self.assertFalse(pallet.package_id)

    def test_on_control_line_is_true_only_for_a_pallet_on_a_line(self):
        on_line, off_line = self._pallet(), self._pallet()
        self._line(on_line)
        pallets = (on_line | off_line).with_user(self.picker)
        self.assertEqual(pallets.mapped("wms_on_control_line"), [True, False])
        # Le colis n'est verrouillé que pour qui n'est pas responsable.
        self.assertEqual(pallets.mapped("wms_package_locked"), [True, False])
        managed = (on_line | off_line).with_user(self.manager)
        self.assertEqual(managed.mapped("wms_package_locked"), [False, False])

    def test_pallet_form_shows_the_package_read_only_when_locked(self):
        arch = (
            self.env["wms.pallet"]
            .with_user(self.picker)
            .get_view(self.env.ref("wms_pallet.wms_pallet_view_form").id, "form")[
                "arch"
            ]
        )
        nodes = etree.fromstring(arch).xpath("//field[@name='package_id']")
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0].get("readonly"), "wms_package_locked")

    def test_picker_may_set_a_package_on_a_controlled_pallet_without_one(self):
        """Le verrou n'empêche que de vider ou changer : la ligne, puis la
        validation (``_wms_pack_pallets``), posent le colis manquant."""
        pallet = self._pallet()
        self._line(pallet)
        pallet.with_user(self.manager).write({"package_id": False})
        self.picking.with_user(self.picker)._wms_pack_pallets(pallet)
        self.assertEqual(pallet.package_id.name, pallet.name)

    def test_picker_saving_the_package_unchanged_passes(self):
        """Le client renvoie tout champ modifiable : la même valeur passe."""
        pallet = self._pallet()
        self._line(pallet)
        package = pallet.package_id
        pallet.with_user(self.picker).write(
            {"package_id": package.id, "weight": 250.0}
        )
        self.assertEqual(pallet.package_id, package)
        with Form(self.control.with_user(self.picker)) as sheet:
            with sheet.line_ids.edit(0) as line:
                line.carton_qty = 9
        self.assertEqual(pallet.package_id, package)

    # I3
    def test_validation_packing_keeps_the_package_of_the_line(self):
        pallet = self._pallet()
        self._line(pallet)
        package = pallet.package_id
        self.picking._wms_pack_pallets(pallet)
        self.assertEqual(pallet.package_id, package)
        self.assertEqual(self._packages_named(pallet), package)
