# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le libellé du niveau scanné enregistre la palette entière au scan.

À la réception contrôlée, l'emplacement que la fiche retient, scanné sur la
quantité qu'elle a proposée, enregistre la ligne sans « Enregistrer »
(``_wms_proposal_saved_at_scan`` de ``wms_scan_enforce``, décision de Rachid du
12 novembre 2026). Le libellé d'un niveau du plan vaut le scan de la position
qu'il donne (``process_barcode_location_dest_id`` de ce module) : quand cette
position est celle que la fiche retient, il enregistre de même. Une autre
position, ou un niveau qui refuse, laisse la ligne à enregistrer.

Le circuit de la réception contrôlée et ses aides sont ceux de
``wms_scan_enforce`` : le chargeur d'Odoo ne lance que les tests écrits dans
cette classe, pas ceux qu'elle hérite.
"""

from unittest.mock import patch

from odoo.tests import tagged

from odoo.addons.wms_scan_enforce.tests import (
    test_reception_control_putaway_scan as control_scan,
)


@tagged("post_install", "-at_install")
class TestReceptionLevelSaveAtScan(control_scan.TestReceptionControlPutawayScan):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not cls.reviewers:
            # La classe mère se saute sans ses modules (``setUp``).
            return
        Location = cls.env["stock.location"]
        chamber = Location.create(
            {
                "name": "Chambre niveau au scan",
                "usage": "internal",
                "location_id": cls.env.ref("stock.stock_location_stock").id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "LS",
                "wms_chamber_type": "storage",
                "wms_wall_position": 4,
            }
        )
        cls.env["wms.location.generator"].create(
            {
                "chamber_id": chamber.id,
                "rack_start": 1,
                "rack_count": 2,
                "level_count": 1,
                "depth_to": 3,
                "storage_category_id": cls.env["stock.storage.category"]
                .create({"name": "Niveau au scan", "allow_new_product": "mixed"})
                .id,
            }
        )._wms_generate()
        cls.level = "LS-R01-E1"
        cls.p01, cls.p02, cls.p03 = Location._wms_level_bins(cls.level).sorted(
            "wms_depth_position"
        )
        cls.other_rack_level = "LS-R02-E1"
        cls.other_rack_p03 = Location._wms_level_bins(cls.other_rack_level).sorted(
            "wms_depth_position"
        )[-1]

    def _pallet_read(self, retained):
        """La réception contrôlée, ``retained`` retenu par la fiche (55
        constatés), et sa palette lue : l'écran attend l'emplacement."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, retained)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        self.assertEqual(screen.product_qty, 55, screen.message)
        self.assertEqual(screen.wms_suggested_location_id, retained)
        self.assertEqual(screen.step, self._step_of(screen, "location_dest_id"))
        return picking, pallet, screen

    def test_the_level_of_the_retained_position_saves_at_scan(self):
        """La fiche retient P02, pas la position la plus profonde que le
        niveau donnerait seul : son libellé scanné enregistre la ligne en
        P02, la preuve posée, avec un seul son ; l'écran attend la palette
        suivante et la validation passe."""
        picking, pallet, screen = self._pallet_read(self.p02)
        with self._record_sounds() as sounds:
            self._read(screen, self.level)
        self._assert_saved_by_the_scan(picking, pallet, self.p02, 55, screen)
        self.assertEqual(sounds, ["ok"])
        self.assertIs(self._validate(picking, self.picker), True)
        self.assertEqual(pallet.package_id.location_id, self.p02)

    def _engine_proposal_scanned(self, ranked, scanned):
        """No location retained by the sheet: the engine proposes ``ranked``
        (CDC v3 §4.2, up to three) and ``scanned`` is scanned on the
        controlled quantity."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, None)
        control.line_ids.quantity = 55
        with patch.object(
            type(self.env["wms.location.engine"]),
            "suggest_location_with_reason",
            return_value=(ranked, "proposée"),
        ):
            screen = self._screen(picking)
            self._read(screen, pallet.package_id.name)
            self.assertEqual(screen.product_qty, 55, screen.message)
            self._read(screen, scanned.barcode)
        return picking, pallet, screen

    def test_the_second_proposal_scanned_saves_like_the_first(self):
        """Any of the three proposals scanned saves at the scan, as the
        single proposal did (decision of 12 November 2026)."""
        picking, pallet, screen = self._engine_proposal_scanned(
            self.bin | self.other_bin, self.other_bin
        )
        self._assert_saved_by_the_scan(picking, pallet, self.other_bin, 55, screen)

    def test_the_third_proposal_scanned_saves_like_the_first(self):
        picking, pallet, screen = self._engine_proposal_scanned(
            self.bin | self.p01 | self.other_bin, self.other_bin
        )
        self._assert_saved_by_the_scan(picking, pallet, self.other_bin, 55, screen)

    def test_the_level_of_another_rack_waits_for_save(self):
        """Le niveau d'un autre rack donne sa propre position, que la fiche
        ne retient pas : rien n'est enregistré, « Enregistrer » le fait."""
        picking, pallet, screen = self._pallet_read(self.p03)
        self._read(screen, self.other_rack_level)
        self._assert_waits_for_save(picking, pallet, self.other_rack_p03, screen)
        self.assertEqual(screen.message_type, "info", screen.message)
        self.assertEqual(screen.wms_scanned_location_dest_id, self.other_rack_p03)
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(
            self._scanned_lines(picking).wms_scan_location_dest_id,
            self.other_rack_p03,
        )

    def _over_capacity(self, location):
        """``location`` ne tient plus la palette (poids) : l'écran avertit,
        le dépassement reste possible (décision du 11 octobre 2026)."""
        self.product_a.weight = 10
        location.storage_category_id = self.env["stock.storage.category"].create(
            {"name": "Capacité 555 %s" % location.name, "max_weight": 1}
        )

    def _assert_warned_and_waits_for_save(self, picking, pallet, location, screen):
        self._assert_waits_for_save(picking, pallet, location, screen)
        self.assertIn("cannot hold", screen.message)
        self.assertEqual(screen.wms_scanned_location_dest_id, location)
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(
            self._scanned_lines(picking).wms_scan_location_dest_id, location
        )

    def test_the_retained_location_over_its_capacity_waits_for_save(self):
        """L'emplacement retenu par la fiche, scanné sur la quantité
        proposée, au-delà de sa capacité : l'avertissement s'affiche avant
        tout enregistrement, « Enregistrer » prend la ligne."""
        picking, pallet = self._announced_reception()
        control = self._control(picking, self.bin)
        control.line_ids.quantity = 55
        screen = self._screen(picking)
        self._read(screen, pallet.package_id.name)
        self.assertEqual(screen.product_qty, 55, screen.message)
        self._over_capacity(self.bin)
        self._read(screen, self.bin.barcode)
        self._assert_warned_and_waits_for_save(picking, pallet, self.bin, screen)

    def test_the_level_of_a_retained_position_over_its_capacity_waits(self):
        """Le libellé du niveau donne P02, retenue par la fiche, au-delà de sa
        capacité : rien n'est enregistré au scan, l'avertissement s'affiche."""
        picking, pallet, screen = self._pallet_read(self.p02)
        self._over_capacity(self.p02)
        self._read(screen, self.level)
        self._assert_warned_and_waits_for_save(picking, pallet, self.p02, screen)

    def test_the_level_whose_retained_position_cannot_be_reached_refuses(self):
        """P02 neutralisée devant P03 retenue : le niveau refuse au scan, une
        seule erreur, et rien n'est enregistré ni prouvé."""
        picking, pallet, screen = self._pallet_read(self.p03)
        self.p02.wms_inactive_reason = "maintenance"
        with self._record_sounds() as sounds:
            self._read(screen, self.level)
        self.assertFalse(self._scanned_lines(picking), screen.message)
        self.assertEqual(screen.message_type, "more_match", screen.message)
        self.assertIn(self.p03.display_name, screen.message)
        self.assertIn(self.level, screen.message)
        self.assertEqual(sounds, ["ko"])
        self.assertEqual(screen.result_package_id, pallet.package_id)
        self.assertFalse(screen.wms_scanned_location_dest_id)
