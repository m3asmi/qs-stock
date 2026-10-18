# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import freeze_time, new_test_user, tagged

from .common import LotRecallCommon, at


@tagged("post_install", "-at_install")
class TestLotRecallExposureRights(LotRecallCommon):
    """The exposed lots screen is a search of its author, in the company it ran in: its
    results are written by the search only. Cold room A (company A) holds lot A1; the
    stock of company B holds S1, a lot shared by the companies."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        view = cls.warehouse.view_location_id
        cls.room_a = cls.env["stock.location"].create(
            {"name": "Cold Room A", "location_id": view.id}
        )
        cls.lot_a1 = cls._lot("A1", cls.flour)
        cls._receive(cls.lot_a1, 10, cls.supplier_1, at(3), cls.room_a)
        cls.company_b = cls.env["res.company"].create({"name": "QS Recall Exposure B"})
        cls.env.user.company_ids = [Command.link(cls.company_b.id)]
        cls.env_b = cls.env(
            context=dict(cls.env.context, allowed_company_ids=cls.company_b.ids)
        )
        cls.stock_b = (
            cls.env["stock.warehouse"]
            .search([("company_id", "=", cls.company_b.id)], limit=1)
            .lot_stock_id
        )
        cls.lot_s1 = cls._lot("S1", cls.flour)
        cls._receive(cls.lot_s1, 10, cls.supplier_1, at(3), env=cls.env_b)
        cls.partner_b = cls.env["res.partner"].create(
            {"name": "Partner of B", "company_id": cls.company_b.id}
        )
        cls.both = new_test_user(
            cls.env,
            login="qs_recall_exposure_ab",
            groups="stock.group_stock_user,qs_lot_hold.group_lot_hold",
            company_id=cls.company_a.id,
            company_ids=[Command.set((cls.company_a | cls.company_b).ids)],
        )

    def _search(self, user, location, companies=None):
        Exposure = self.env["qs.lot.recall.exposure"].with_user(user)
        if companies:
            Exposure = Exposure.with_context(allowed_company_ids=companies.ids)
        return Exposure.create({"location_id": location.id, "date_from": at(2), "date_to": at(4)})

    def test_results_written_by_the_search_only(self):
        """A storekeeper can neither create nor edit a result line himself, through RPC:
        it would show the names of records he does not read. Defaults slipped in the
        context do not fill the lines the search writes."""
        screen = self._search(self.clerk, self.room_a)
        Line = self.env["qs.lot.recall.exposure.line"].with_user(self.clerk)
        with self.assertRaises(AccessError):
            Line.create({"exposure_id": screen.id, "kind": "present", "lot_id": self.lot_s1.id})
        screen.with_context(
            default_lot_id=self.lot_s1.id, default_partner_id=self.partner_b.id
        ).action_search()
        self.assertEqual(screen.line_ids.lot_id, self.lot_a1)
        self.assertFalse(screen.line_ids.partner_id)
        with self.assertRaises(AccessError):
            screen.line_ids.write({"lot_id": self.lot_s1.id})

    def test_location_read_by_the_author(self):
        """A storekeeper of company A alone cannot search a location of company B (its
        name would show on his search)."""
        with self.assertRaises(AccessError):
            self._search(self.clerk, self.stock_b)

    def test_search_private_to_its_author_and_company(self):
        """Another storekeeper reads neither a search nor its results; the author, no
        longer working in the company the search ran in, no longer reads them either.
        Changing the period drops the results."""
        screen = self._search(self.both, self.stock_b, self.company_b | self.company_a)
        self.assertEqual(screen.company_id, self.company_b)
        screen.action_search()
        self.assertEqual(screen.line_ids.lot_id, self.lot_s1)
        self.assertFalse(
            self.env["qs.lot.recall.exposure"].with_user(self.clerk).search(
                [("id", "=", screen.id)]
            )
        )
        with self.assertRaises(AccessError):
            screen.line_ids.with_user(self.clerk).read(["lot_id"])
        lines = screen.line_ids
        self.env.invalidate_all()
        in_a = self.env(user=self.both, context={"allowed_company_ids": self.company_a.ids})
        with self.assertRaises(AccessError):
            screen.with_env(in_a).read(["location_id"])
        with self.assertRaises(AccessError):
            lines.with_env(in_a).read(["lot_id"])
        screen.write({"date_from": at(1)})
        self.assertFalse(screen.line_ids)

    def test_search_acts_in_its_company(self):
        """A search made in company B searches, holds and opens dossiers in B, even when
        its author works in A first later: S1, a lot shared by the companies, is held by
        a decision of B, and its dossier is B's."""
        screen = self._search(self.both, self.stock_b, self.company_b | self.company_a)
        screen.reason = "Cold room of B out of range"
        from_a = screen.with_context(
            allowed_company_ids=(self.company_a | self.company_b).ids
        )
        from_a.action_search()
        self.assertEqual(screen.line_ids.lot_id, self.lot_s1)
        with freeze_time(at(8)):
            from_a.action_hold_all()
        decision = self.lot_s1.qs_hold_decision_ids
        self.assertEqual(decision.company_id, self.company_b)
        line = from_a.line_ids[:1]
        action = line.action_lot_dossier()
        dossier = self.env["qs.lot.recall.dossier"].browse(action["res_id"])
        self.assertEqual(dossier.company_id, self.company_b)

    def test_hold_from_a_business_module_decides_in_the_locations_company(self):
        """A business module (a cold chain alarm) holds the lots exposed in the stock of
        company B for a user active in A first: S1, shared by the companies, is held by a
        decision of B, the company the exposure was read in."""
        location = self.stock_b.with_user(self.both).with_context(
            allowed_company_ids=(self.company_a | self.company_b).ids
        )
        with freeze_time(at(8)):
            lots = location._qs_hold_exposed_lots(at(2), at(4), "Cold chain alarm")
        self.assertIn(self.lot_s1, lots)
        self.assertEqual(self.lot_s1.qs_hold_decision_ids.company_id, self.company_b)
