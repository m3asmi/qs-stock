# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

"""La fiche dérive ce que la base sait déjà, et rien de plus.

Constaté sur la base de recette le 2026-09-20, en créant une fiche à la main dans
l'interface : choisir la réception laissait « Client » et « Listing client »
vides alors que le transfert portait l'un et que le listing portait l'autre,
et choisir la palette laissait « Article » vide alors que `wms.pallet` le
rend obligatoire. Conséquence visible : « palettes annoncées 0, reçues 1,
écart -1 » pour une réception née d'un listing de trois palettes.

Depuis le 2026-09-23 (décision de l'exploitant : l'information se saisit une
seule fois), la fiche ouverte sur une réception née d'un listing reçoit une
ligne par palette annoncée, cartons, lot et DLC compris : l'opérateur corrige
ce qui diffère au lieu de tout ressaisir. Une palette choisie à la main — donc
non annoncée — ne dérive toujours que son article : il n'y a rien d'annoncé à
reprendre.
"""

from datetime import date, datetime

from odoo import Command
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_reception_listing.models.security import (
    SERVER_GUARD as LISTING_SERVER_GUARD,
    SERVER_GUARD_CONTEXT_KEY as LISTING_SERVER_GUARD_CONTEXT_KEY,
)


def _announced_lot(lot, expiry, cartons):
    """Une ligne de lot telle que la confirmation d'un listing la crée."""
    return {
        "lot_id": lot.id,
        "expiry_date": expiry,
        "carton_qty": cartons,
        "announced_lot_id": lot.id,
        "announced_expiry_date": expiry,
        "announced_carton_qty": cartons,
    }


class DerivedValuesCase(TransactionCase):
    """Fixture commune, sans test : réception, client, article, palettes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env.ref("stock.warehouse0")
        cls.in_type = cls.warehouse.in_type_id
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        cls.owner = cls.env["res.partner"].create({"name": "Derived Client"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Derived Category", "code": "DERIVED_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Derived Product",
                "default_code": "DERIVED-001",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env["wms.pallet.dimension"].search([], limit=1)

    def _make_picking(self):
        vals = {
            "picking_type_id": self.in_type.id,
            "location_id": self.supplier.id,
            "location_dest_id": self.stock_location.id,
        }
        if "owner_id" in self.env["stock.picking"]._fields:
            vals["owner_id"] = self.owner.id
        else:
            vals["partner_id"] = self.owner.id
        return self.env["stock.picking"].create(vals)

    def _make_pallet(self):
        return self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.category.id,
                "dimension_id": self.dimension.id,
                "carton_qty": 10,
                "company_id": self.env.company.id,
            }
        )

    def _make_listing_on(self, picking):
        listing = self.env["wms.reception.listing"].create(
            {"owner_id": self.owner.id, "company_id": self.env.company.id}
        )
        listing.with_context(
            **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
        ).write({"state": "confirmed", "picking_id": picking.id})
        return listing

    def _announce(self, listing, pallet, quantity, lot=False, expiry=False):
        return (
            self.env["wms.reception.listing.line"]
            .with_context(
                **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
            )
            .create(
                {
                    "listing_id": listing.id,
                    "owner_id": self.owner.id,
                    "company_id": self.env.company.id,
                    "product_id": self.product.id,
                    "quantity": quantity,
                    "pallet_id": pallet.id,
                    "client_ref": "PF-REF-%s" % (lot.name if lot else pallet.name),
                    "lot_name": lot.name if lot else False,
                    "lot_id": lot and lot.id,
                    "expiry_date": expiry,
                    "weight": 100.0,
                    "state": "imported",
                }
            )
        )

    def _lot(self, name):
        return self.env["stock.lot"].create(
            {"name": name, "product_id": self.product.id}
        )

    def _setup_listing(self):
        picking = self._make_picking()
        listing = self._make_listing_on(picking)
        first, second = self._make_pallet(), self._make_pallet()
        self._announce(listing, first, 10, self._lot("PF-1"), date(2027, 1, 31))
        lot_2, lot_3 = self._lot("PF-2"), self._lot("PF-3")
        self._announce(listing, second, 6, lot_2, date(2027, 2, 28))
        self._announce(listing, second, 4, lot_3, date(2027, 3, 31))
        # Comme une confirmation de listing : la palette porte ses deux lots.
        second.write(
            {
                "lot_line_ids": [
                    Command.create(_announced_lot(lot_2, date(2027, 2, 28), 6)),
                    Command.create(_announced_lot(lot_3, date(2027, 3, 31), 4)),
                ]
            }
        )
        return picking, listing, first, second

    def _confirm_lot(self, pallet):
        """Comme une confirmation de listing : la palette entière porte son lot."""
        lot = self.env["stock.lot"].search([("name", "=", "PF-1")])
        pallet.write(
            {"lot_line_ids": [Command.create(_announced_lot(lot, date(2027, 1, 31), 10))]}
        )

    def _sheet(self, picking):
        form = Form(self.env["wms.reception.control"])
        form.picking_id = picking
        form.arrival_datetime = datetime(2026, 9, 23, 8, 0)
        form.truck_plate = "12345-A-6"
        return form

    def _count(self, control, pallet, cartons, allocation=False):
        line = control.line_ids.filtered(
            lambda line: line.pallet_id == pallet
            and (not allocation or line.pallet_lot_id == allocation)
        )
        with Form(control) as form, form.line_ids.edit(
            list(control.line_ids).index(line)
        ) as edit:
            edit.carton_qty = cartons
        return line


@tagged("post_install", "-at_install")
class TestDerivedValues(DerivedValuesCase):
    """INV-057 : l'opérateur ne ressaisit pas ce que le système possède."""

    def test_choosing_the_reception_derives_the_client(self):
        picking = self._make_picking()
        form = Form(self.env["wms.reception.control"])
        form.picking_id = picking
        self.assertEqual(
            form.owner_id,
            self.owner,
            "le client du transfert ne doit pas être ressaisi",
        )

    def test_choosing_the_reception_attaches_its_listing(self):
        picking = self._make_picking()
        listing = self._make_listing_on(picking)
        form = Form(self.env["wms.reception.control"])
        form.picking_id = picking
        self.assertEqual(
            form.listing_id,
            listing,
            "sans le listing, le rapprochement annoncé / reçu est faux",
        )

    def test_a_reception_without_listing_leaves_the_field_empty(self):
        """Le circuit urgent existe : un arrivage non annoncé n'a pas de listing."""
        form = Form(self.env["wms.reception.control"])
        form.picking_id = self._make_picking()
        self.assertFalse(
            form.listing_id,
            "aucun listing ne porte ce transfert : le champ reste vide",
        )

    def test_choosing_the_pallet_derives_the_article(self):
        pallet = self._make_pallet()
        picking = self._make_picking()
        form = Form(self.env["wms.reception.control"])
        form.picking_id = picking
        with form.line_ids.new() as line:
            line.pallet_id = pallet
            self.assertEqual(
                line.product_id,
                self.product,
                "l'article est obligatoire sur la palette comme sur la ligne",
            )

    def test_the_unit_of_measure_is_left_alone(self):
        """Aucune contrainte ne rattache l'unité à l'article.

        Y toucher depuis la palette se perdrait en silence, comme l'a relevé
        la revue : mieux vaut ne pas la dériver du tout.
        """
        pallet = self._make_pallet()
        form = Form(self.env["wms.reception.control"])
        form.picking_id = self._make_picking()
        with form.line_ids.new() as line:
            before = line.uom_id
            line.pallet_id = pallet
            self.assertEqual(
                line.uom_id, before, "la dérivation ne doit pas toucher l'unité"
            )

    def test_the_physical_findings_are_never_pre_filled(self):
        """Une palette choisie à la main n'a rien d'annoncé à reprendre.

        Sur une réception sans listing, les cartons, le lot et la DLC d'une
        palette ajoutée à la main restent à constater : la palette ne porte
        que ce qu'on lui a déclaré, pas ce qu'on a vu.
        """
        pallet = self._make_pallet()
        form = Form(self.env["wms.reception.control"])
        form.picking_id = self._make_picking()
        with form.line_ids.new() as line:
            line.pallet_id = pallet
            self.assertFalse(
                line.carton_qty,
                "les cartons de la palette annoncée ne sont pas un constat",
            )
            self.assertFalse(line.lot_id, "le lot se lit sur l'étiquette")
            self.assertFalse(line.expiry_date, "la DLC se lit sur l'étiquette")


@tagged("post_install", "-at_install")
class TestPrefilledFromListing(DerivedValuesCase):
    """La fiche reprend le listing : une ligne par palette annoncée."""

    def test_the_sheet_receives_one_line_per_announced_pallet(self):
        picking, _listing, first, second = self._setup_listing()
        form = Form(self.env["wms.reception.control"])
        form.picking_id = picking
        self.assertEqual(len(form.line_ids), 1, "la palette multi-lot n'est pas reprise")
        with form.line_ids.edit(0) as line:
            self.assertEqual(line.pallet_id, first)
            self.assertEqual(line.product_id, self.product)
            self.assertEqual(line.uom_id, self.product.uom_id)
            self.assertEqual(line.carton_qty, 10)
            self.assertEqual(line.quantity, 10)
            self.assertEqual(line.lot_id.name, "PF-1")
            self.assertEqual(line.expiry_date, date(2027, 1, 31))

    def test_an_unchanged_prefill_is_not_a_gap(self):
        picking, listing, first, _second = self._setup_listing()
        # Une palette mono-lot : le rapprochement ne doit rien signaler.
        listing.line_ids.filtered(
            lambda listing_line: listing_line.pallet_id != first
        ).with_context(
            **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
        ).unlink()
        form = Form(self.env["wms.reception.control"])
        form.picking_id = picking
        form.arrival_datetime = datetime(2026, 9, 23, 8, 0)
        form.truck_plate = "12345-A-6"
        control = form.save()
        self.assertEqual(len(control.line_ids), 1)
        self.assertEqual(control.gap_pallet_qty, 0)
        self.assertFalse(control.gap_observation)

    def test_the_reception_button_opens_a_prefilled_sheet(self):
        """« Contrôler la réception » ouvre une fiche neuve déjà remplie."""
        picking, listing, _first, _second = self._setup_listing()
        action = picking.action_wms_control_reception()
        self.assertEqual(action["res_model"], "wms.reception.control")
        self.assertNotIn("res_id", action)
        form = Form(
            self.env["wms.reception.control"].with_context(**action["context"])
        )
        self.assertEqual(form.picking_id, picking)
        self.assertEqual(form.owner_id, self.owner)
        self.assertEqual(form.listing_id, listing)
        self.assertEqual(len(form.line_ids), 1)
        form.truck_plate = "12345-A-6"
        control = form.save()
        self.assertEqual(sum(control.line_ids.mapped("carton_qty")), 10)
        # Une fiche existe : le bouton la rouvre au lieu d'en créer une autre.
        reopened = picking.action_wms_control_reception()
        self.assertEqual(reopened["res_id"], control.id)

    def test_existing_lines_are_never_doubled(self):
        picking, listing, first, _second = self._setup_listing()
        control = self.env["wms.reception.control"].new(
            {
                "picking_id": picking.id,
                "listing_id": listing.id,
                "line_ids": [
                    Command.create(
                        {
                            "pallet_id": first.id,
                            "product_id": self.product.id,
                            "uom_id": self.product.uom_id.id,
                            "carton_qty": 9,
                            "quantity": 9,
                        }
                    )
                ],
            }
        )
        control._onchange_picking_id()
        self.assertEqual(len(control.line_ids), 1)
        self.assertEqual(control.line_ids.carton_qty, 9)


@tagged("post_install", "-at_install")
class TestBlindReception(DerivedValuesCase):
    """R3 : un client à l'aveugle fait compter sans montrer l'annonce."""

    def _blind_listing(self):
        picking, listing, first, _second = self._setup_listing()
        listing.line_ids.filtered(
            lambda listing_line: listing_line.pallet_id != first
        ).with_context(
            **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
        ).unlink()
        self.owner.wms_blind_reception = True
        return picking, first

    def test_a_blind_client_sheet_shows_only_pallet_and_article(self):
        picking, first = self._blind_listing()
        form = Form(self.env["wms.reception.control"])
        form.picking_id = picking
        self.assertEqual(len(form.line_ids), 1)
        with form.line_ids.edit(0) as line:
            self.assertEqual(line.pallet_id, first)
            self.assertEqual(line.product_id, self.product)
            self.assertFalse(line.carton_qty, "les cartons se comptent à l'aveugle")
            self.assertFalse(line.quantity)
            self.assertFalse(line.lot_id, "le lot se lit sur l'étiquette")
            self.assertFalse(line.expiry_date, "la DLC se lit sur l'étiquette")
            self.assertFalse(line.weight)

    def test_the_blind_count_is_measured_against_the_listing(self):
        picking, _first = self._blind_listing()
        form = Form(self.env["wms.reception.control"])
        form.picking_id = picking
        form.arrival_datetime = datetime(2026, 9, 23, 8, 0)
        form.truck_plate = "12345-A-6"
        with form.line_ids.edit(0) as line:
            line.carton_qty = 8
            self.assertEqual(line.quantity, 8, "la quantité suit les cartons comptés")
        control = form.save()
        self.assertIn("10", control.gap_observation, "annoncé : 10 cartons")
        self.assertIn("8", control.gap_observation, "compté : 8 cartons")

    def test_an_exact_blind_count_is_not_a_gap(self):
        """Compter juste, c'est aussi relever le lot et la DLC de l'étiquette."""
        picking, _first = self._blind_listing()
        form = Form(self.env["wms.reception.control"])
        form.picking_id = picking
        form.arrival_datetime = datetime(2026, 9, 23, 8, 0)
        form.truck_plate = "12345-A-6"
        with form.line_ids.edit(0) as line:
            line.carton_qty = 10
            line.lot_id = self.env["stock.lot"].search([("name", "=", "PF-1")])
            line.expiry_date = date(2027, 1, 31)
        control = form.save()
        self.assertFalse(control.gap_observation)

    def test_a_blind_sheet_is_saved_before_counting(self):
        """La fiche d'un client à l'aveugle s'enregistre avant tout comptage :
        ses palettes, entières ou multi-lots, restent telles qu'annoncées."""
        self.env.company.wms_accept_multi_lot_pallet = True
        picking, _listing, first, second = self._setup_listing()
        self._confirm_lot(first)
        self.owner.wms_blind_reception = True
        control = self._sheet(picking).save()
        self.assertEqual(len(control.line_ids), 3)
        self.assertEqual(set(control.line_ids.mapped("carton_qty")), {0})
        self.assertEqual(first.carton_qty, 10)
        self.assertEqual(first.lot_line_ids.carton_qty, 10)
        self.assertEqual(first.lot_line_ids.lot_id.name, "PF-1")
        self.assertEqual(second.carton_qty, 10)
        self.assertEqual(sorted(second.lot_line_ids.mapped("carton_qty")), [4, 6])

    def test_another_client_keeps_the_prefilled_sheet(self):
        picking, _first = self._blind_listing()
        self.owner.wms_blind_reception = False
        form = Form(self.env["wms.reception.control"])
        form.picking_id = picking
        with form.line_ids.edit(0) as line:
            self.assertEqual(line.carton_qty, 10)
            self.assertEqual(line.lot_id.name, "PF-1")


@tagged("post_install", "-at_install")
class TestPalletCountedAtZero(DerivedValuesCase):
    """Une palette, ou un lot, compté à zéro montre ce que le listing annonce."""

    def test_a_whole_pallet_set_to_zero_stays_announced(self):
        picking, _listing, first, _second = self._setup_listing()
        self._confirm_lot(first)
        control = self._sheet(picking).save()
        line = self._count(control, first, 0)
        self.assertEqual(line.quantity, 0, "la quantité suit les cartons")
        self.assertEqual(first.carton_qty, 10)
        self.assertEqual(first.lot_line_ids.carton_qty, 10)

    def test_a_count_set_back_to_zero_shows_the_announcement_again(self):
        picking, _listing, first, _second = self._setup_listing()
        self._confirm_lot(first)
        control = self._sheet(picking).save()
        self._count(control, first, 7)
        self.assertEqual(first.carton_qty, 7, "le comptage va à la palette")
        self._count(control, first, 0)
        self.assertEqual(first.carton_qty, 10, "remise à zéro : l'annonce")
        self.assertEqual(first.residual_carton_qty, 10)
        self.assertEqual(first.lot_line_ids.carton_qty, 10)
        self.assertEqual(first.lot_line_ids.residual_carton_qty, 10)

    def test_a_pallet_without_lot_line_shows_the_announcement_again(self):
        picking, _listing, first, _second = self._setup_listing()
        form = self._sheet(picking)
        with form.line_ids.edit(0) as line:
            line.carton_qty = 7
            line.lot_id = self.env["stock.lot"]
            line.expiry_date = False
        control = form.save()
        self.assertEqual(first.carton_qty, 7)
        self.assertFalse(first.lot_line_ids)
        self._count(control, first, 0)
        self.assertEqual(first.carton_qty, 10)
        self.assertEqual(first.residual_carton_qty, 10)

    def test_a_lot_count_set_back_to_zero_shows_its_announcement_again(self):
        self.env.company.wms_accept_multi_lot_pallet = True
        picking, _listing, _first, second = self._setup_listing()
        control = self._sheet(picking).save()
        lot_2 = second.lot_line_ids.filtered(lambda lot: lot.lot_id.name == "PF-2")
        self._count(control, second, 5, lot_2)
        self.assertEqual((lot_2.carton_qty, second.carton_qty), (5, 9))
        self._count(control, second, 0, lot_2)
        self.assertEqual((lot_2.carton_qty, second.carton_qty), (6, 10))
        self.assertEqual(second.residual_carton_qty, 10)

    def test_a_blind_lot_reset_gets_back_its_announced_lot(self):
        """Compté sans lot, le lot de palette prend le lot d'attente ; remis à
        zéro, il retrouve le lot, la DLC et les cartons annoncés."""
        self.env.company.wms_accept_multi_lot_pallet = True
        self.product.tracking = "lot"
        picking, _listing, _first, second = self._setup_listing()
        self.owner.wms_blind_reception = True
        control = self._sheet(picking).save()
        lot_2 = second.lot_line_ids.filtered(lambda lot: lot.lot_id.name == "PF-2")
        self._count(control, second, 5, lot_2)
        self.assertTrue(lot_2.lot_id.name.startswith("PENDING-"))
        self.assertEqual(second.carton_qty, 9)
        self._count(control, second, 0, lot_2)
        self.assertEqual(
            (lot_2.lot_id.name, lot_2.expiry_date, lot_2.carton_qty),
            ("PF-2", date(2027, 2, 28), 6),
        )
        self.assertEqual(second.carton_qty, 10)
        self.assertEqual(
            sorted(second.lot_line_ids.lot_id.mapped("name")), ["PF-2", "PF-3"]
        )

    def test_a_recreated_lot_keeps_its_values_at_a_blind_zero_save(self):
        """Une ligne de lot recréée n'a pas d'annonce : une fiche à l'aveugle
        enregistrée à zéro ne lui prête pas celle d'un autre lot."""
        self.env.company.wms_accept_multi_lot_pallet = True
        picking, _listing, _first, second = self._setup_listing()
        lot_2 = second.lot_line_ids.filtered(lambda lot: lot.lot_id.name == "PF-2")
        second.write(
            {
                "lot_line_ids": [
                    Command.delete(lot_2.id),
                    Command.create(
                        {
                            "lot_id": lot_2.lot_id.id,
                            "expiry_date": date(2027, 2, 15),
                            "carton_qty": 6,
                        }
                    ),
                ]
            }
        )
        before = {
            lot.id: (lot.lot_id.name, lot.expiry_date, lot.carton_qty)
            for lot in second.lot_line_ids
        }
        self.owner.wms_blind_reception = True
        self._sheet(picking).save()
        self.assertEqual(
            {
                lot.id: (lot.lot_id.name, lot.expiry_date, lot.carton_qty)
                for lot in second.lot_line_ids
            },
            before,
        )
        self.assertEqual(second.carton_qty, 10)

    def test_a_blind_whole_pallet_reset_gets_back_its_announced_lot(self):
        self.product.tracking = "lot"
        picking, _listing, first, _second = self._setup_listing()
        self._confirm_lot(first)
        self.owner.wms_blind_reception = True
        control = self._sheet(picking).save()
        self._count(control, first, 7)
        self.assertTrue(first.lot_line_ids.lot_id.name.startswith("PENDING-"))
        self._count(control, first, 0)
        self.assertEqual(
            (
                first.lot_line_ids.lot_id.name,
                first.lot_line_ids.expiry_date,
                first.lot_line_ids.carton_qty,
                first.carton_qty,
            ),
            ("PF-1", date(2027, 1, 31), 10, 10),
        )

    def test_an_unannounced_pallet_keeps_its_last_count(self):
        """Sans listing, rien n'est annoncé : la palette garde son dernier
        comptage."""
        pallet = self._make_pallet()
        form = self._sheet(self._make_picking())
        with form.line_ids.new() as line:
            line.pallet_id = pallet
            line.uom_id = self.product.uom_id
            line.carton_qty = 7
        control = form.save()
        self.assertEqual(pallet.carton_qty, 7)
        self._count(control, pallet, 0)
        self.assertEqual(pallet.carton_qty, 7)


@tagged("post_install", "-at_install")
class TestQuantityAgainstCartons(DerivedValuesCase):
    """Dans l'unité de l'article, 1 unité = 1 carton : une quantité reçue qui
    s'écarte des cartons comptés est un écart, puisque c'est elle qui entre en
    stock."""

    def _single_pallet_sheet(self):
        picking, listing, first, _second = self._setup_listing()
        listing.line_ids.filtered(
            lambda listing_line: listing_line.pallet_id != first
        ).with_context(
            **{LISTING_SERVER_GUARD_CONTEXT_KEY: LISTING_SERVER_GUARD}
        ).unlink()
        return self._sheet(picking)

    def test_a_quantity_beyond_the_counted_cartons_is_a_gap(self):
        form = self._single_pallet_sheet()
        with form.line_ids.edit(0) as line:
            self.assertEqual(line.carton_qty, 10)
            line.quantity = 100
        control = form.save()
        self.assertEqual(control.line_ids.carton_qty, 10)
        self.assertEqual(control.line_ids.quantity, 100)
        self.assertTrue(control.gap_observation)
        self.assertIn("100", control.gap_observation)
        self.assertIn(control.line_ids.pallet_id.name, control.gap_observation)
        self.assertEqual(control.state, "with_reserves")

    def test_a_quantity_matching_the_cartons_is_not_a_gap(self):
        form = self._single_pallet_sheet()
        with form.line_ids.edit(0) as line:
            line.quantity = 10
        control = form.save()
        self.assertFalse(control.gap_observation)

    def test_another_unit_keeps_its_own_quantity(self):
        """Dans une autre unité, la quantité ne se compare pas aux cartons."""
        form = self._single_pallet_sheet()
        with form.line_ids.edit(0) as line:
            line.uom_id = self.env.ref("uom.product_uom_dozen")
            line.quantity = 100
        control = form.save()
        self.assertEqual(control.line_ids.quantity, 100)
        self.assertFalse(control.gap_observation)

    def _unannounced_sheet(self, quantity):
        """Sans listing : l'écart est interne à la fiche, rien n'est annoncé."""
        pallet = self._make_pallet()
        form = self._sheet(self._make_picking())
        with form.line_ids.new() as line:
            line.pallet_id = pallet
            line.uom_id = self.product.uom_id
            line.carton_qty = 10
            line.quantity = quantity
        control = form.save()
        self.assertFalse(control.listing_id)
        return control, pallet

    def test_an_unannounced_quantity_beyond_the_cartons_is_a_gap(self):
        control, pallet = self._unannounced_sheet(100)
        self.assertTrue(control.gap_observation)
        self.assertIn("100", control.gap_observation)
        self.assertIn(pallet.name, control.gap_observation)
        self.assertEqual(control.state, "with_reserves")

    def test_an_unannounced_matching_quantity_is_not_a_gap(self):
        control, _pallet = self._unannounced_sheet(10)
        self.assertFalse(control.gap_observation)
