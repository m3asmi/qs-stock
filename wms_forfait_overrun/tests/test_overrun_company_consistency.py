# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Une preuve de dépassement ne cite que des enregistrements de sa société.

Relevés, épisodes et reports sont écrits par le serveur, souvent en sudo :
le contrôle de société d'Odoo (``_check_company_auto``) s'y applique quand
même, et refuse une palette ou un contrat d'une autre société.
"""
from datetime import date, datetime

from odoo.exceptions import UserError

from .test_occupancy_record import TestWmsOccupancyRecordBase


class TestOverrunCompanyConsistency(TestWmsOccupancyRecordBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other_company = cls.env["res.company"].create(
            {"name": "Overrun Evidence Other Company"}
        )

    def setUp(self):
        super().setUp()
        self.owner, self.contract, _tariff = self._make_owner_with_forfait(
            "Client Deux Sociétés", 1.0
        )
        self.own_pallet, self.foreign_pallet = self._create_stored_pallets(
            self.owner, 2, datetime(2026, 5, 1)
        )
        # Même client, palette de l'autre société. Écrite en SQL : son colis
        # est rangé dans le stock de la première, ce que l'ORM refuse.
        self.env.cr.execute(
            "UPDATE wms_pallet SET company_id = %s WHERE id = %s",
            (self.other_company.id, self.foreign_pallet.id),
        )
        self.foreign_pallet.invalidate_recordset(["company_id"])

    def _reading_vals(self, pallet):
        return {
            "owner_id": self.owner.id,
            "contract_id": self.contract.id,
            "record_datetime": datetime(2026, 5, 2),
            "pallet_count": 2,
            "threshold": 1.0,
            "overrun_pallet_ids": [(6, 0, pallet.ids)],
        }

    def test_reading_refuses_a_pallet_of_another_company(self):
        Occupancy = self.Occupancy.sudo()
        with self.assertRaises(UserError):
            Occupancy.create(self._reading_vals(self.foreign_pallet))
        reading = Occupancy.create(self._reading_vals(self.own_pallet))
        self.assertEqual(reading.overrun_pallet_ids, self.own_pallet)

    def test_episode_refuses_a_surplus_pallet_of_another_company(self):
        with self.assertRaises(UserError):
            self.env["wms.overrun.episode"].sudo().create(
                {
                    "owner_id": self.owner.id,
                    "contract_id": self.contract.id,
                    "start_datetime": datetime(2026, 5, 2),
                    "state": "tolerated",
                    "surplus_pallet_ids": [(6, 0, self.foreign_pallet.ids)],
                }
            )

    def test_deferral_refuses_a_contract_of_another_company(self):
        with self.assertRaises(UserError):
            self.env["wms.overrun.deferral"].sudo().create(
                {
                    "owner_id": self.owner.id,
                    "contract_id": self.contract.id,
                    "company_id": self.other_company.id,
                    "date_start": date(2026, 5, 1),
                    "date_end": date(2026, 5, 31),
                }
            )
