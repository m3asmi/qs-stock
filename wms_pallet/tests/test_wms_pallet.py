# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from datetime import date, datetime

from lxml import etree
from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, new_test_user
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger


class TestWmsPallet(TransactionCase):
    """Référentiel Palette : référence, réception sans lot ni DLC, propriétaire figé."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client Alpha"})
        cls.other_owner = cls.env["res.partner"].create({"name": "Client Beta"})
        # wms_onssa_ma (TASK-053) adds a mandatory `code` to the category and makes
        # the category itself mandatory on articles. The fixture adapts to
        # whether that layer is installed, so this suite is valid either way
        # rather than only in the configuration it was written in.
        category_vals = {"name": "PEC congelés"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_PEC"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        # wms_onssa_ma (TASK-053) makes the ONSSA category mandatory on articles.
        # The fixture supplies it so this suite stays valid whether or not that
        # module is installed; without it, setUpClass fails as soon as it is.
        cls.product = cls.env["product.product"].create(
            {
                "name": "Sardine congelée",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.other_product = cls.env["product.product"].create(
            {
                "name": "Haricot vert",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.other_loc = cls.env["stock.location"].create(
            {"name": "Chambre B", "usage": "internal", "location_id": cls.stock.id}
        )
        cls.package = cls.env["stock.package"].create({"name": "PACK-A"})
        # Odoo 19 refuses to move an empty package ("Cannot move an empty
        # package"), so a package only has a location once it holds stock.
        cls.env["stock.quant"].create({
            "product_id": cls.product.id,
            "location_id": cls.stock.id,
            "quantity": 40.0,
            "package_id": cls.package.id,
        })
        cls.lot_a = cls.env["stock.lot"].create(
            {"name": "LOT-A", "product_id": cls.product.id}
        )
        cls.lot_b = cls.env["stock.lot"].create(
            {"name": "LOT-B", "product_id": cls.product.id}
        )
        cls.lot_c = cls.env["stock.lot"].create(
            {"name": "LOT-C", "product_id": cls.product.id}
        )

    def _pallet_vals(self, **overrides):
        vals = {
            "owner_id": self.owner.id,
            "product_id": self.product.id,
            "sanitary_category_id": self.category.id,
            "carton_qty": 40,
            "dimension_id": self.dimension.id,
            "reception_datetime": datetime(2026, 8, 20, 8, 0, 0),
        }
        vals.update(overrides)
        return vals

    def _create(self, **overrides):
        return self.env["wms.pallet"].create(self._pallet_vals(**overrides))

    # ------------------------------------------------------------------
    # 1. Création : séquence, code-barres, état initial
    # ------------------------------------------------------------------
    def test_create_sets_sequence_barcode_and_draft_state(self):
        pallet = self._create()
        self.assertTrue(
            pallet.name.startswith("PAL-"),
            "La référence doit suivre la séquence PAL-00001",
        )
        self.assertEqual(len(pallet.name), 9, "Format attendu PAL- + 5 chiffres")
        self.assertTrue(pallet.barcode, "Le code-barres est obligatoire")
        self.assertEqual(pallet.state, "draft")
        self.assertEqual(pallet.product_name, self.product.name)

    def test_negative_declared_value_or_weight_is_refused(self):
        """The declared value insures the pallet: a negative one, or a
        negative weight, is refused at creation and at write; zero is kept."""
        for field in ("declared_value", "weight"):
            with self.subTest(field=field):
                with self.assertRaises(ValidationError), self.env.cr.savepoint():
                    self._create(**{field: -1.0})
                pallet = self._create(**{field: 0.0})
                with self.assertRaises(ValidationError), self.env.cr.savepoint():
                    pallet.write({field: -0.01})
                self.assertEqual(pallet[field], 0.0)

    def test_currency_is_always_the_company_currency(self):
        """La facturation est dans la devise de la société : une valeur
        déclarée ne se saisit jamais dans une autre devise, ni à la création ni
        après, et suit la société de la palette."""
        company = self.env.company
        foreign = self.env.ref("base.EUR")
        if foreign == company.currency_id:
            foreign = self.env.ref("base.USD")
        foreign.active = True
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._create(currency_id=foreign.id, declared_value=1000.0)
        pallet = self._create(currency_id=company.currency_id.id, declared_value=1000.0)
        self.assertEqual(pallet.currency_id, company.currency_id)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            pallet.write({"currency_id": foreign.id})
        self.assertEqual(pallet.currency_id, company.currency_id)
        pallet.write({"currency_id": company.currency_id.id})
        other = self.env["res.company"].create(
            {"name": "Société devise", "currency_id": foreign.id}
        )
        pallet.company_id = other
        self.assertEqual(pallet.currency_id, foreign)
        # Une société venue d'un défaut du contexte décide aussi de la devise.
        Pallet = self.env["wms.pallet"].with_context(default_company_id=other.id)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            Pallet.create(self._pallet_vals(currency_id=company.currency_id.id))
        self.assertEqual(
            Pallet.create(self._pallet_vals(currency_id=foreign.id)).currency_id, foreign
        )

    def test_sequence_is_monotonic_across_pallets(self):
        first = self._create()
        second = self._create()
        self.assertNotEqual(first.name, second.name)
        self.assertNotEqual(first.barcode, second.barcode)

    def test_only_an_announced_pallet_is_cancelled_for_good(self):
        """Décision du 11 octobre 2026 : annoncée, une palette s'annule ;
        reçue, jamais ; annulée, elle ne change plus d'état."""
        announced = self._create()
        announced._wms_cancel_announced()
        self.assertEqual(announced.state, "cancelled")
        for state in ("draft", "stored"):
            with self.assertRaises(ValidationError):
                announced.write({"state": state})
        received = self._create(package_id=self.package.id, state="stored")
        with self.assertRaises(ValidationError):
            received._wms_cancel_announced()

    def test_only_the_server_cancels_a_pallet(self):
        """Annuler une palette est la suite d'une réception annulée ou close,
        jamais une écriture directe : ni RPC, ni création déjà annulée."""
        user = self.env["res.users"].create(
            {
                "name": "Magasinier palette",
                "login": "pallet_cancel_stock_user",
                "group_ids": [(6, 0, self.env.ref("stock.group_stock_user").ids)],
            }
        )
        announced = self._create().with_user(user)
        with self.assertRaises(AccessError):
            announced.write({"state": "cancelled"})
        with self.assertRaises(AccessError):
            self.env["wms.pallet"].with_user(user).create(
                self._pallet_vals(state="cancelled")
            )
        with self.assertRaises(AccessError):
            self._create(state="cancelled")
        with self.assertRaises(AccessError):
            self.env["wms.pallet"].with_user(user).with_context(
                default_state="cancelled"
            ).create(self._pallet_vals())
        self.assertEqual(announced.state, "draft")

    # ------------------------------------------------------------------
    # 2. location_id suit le package (INV-004)
    # ------------------------------------------------------------------
    def test_location_follows_package_and_tracks_moves(self):
        pallet = self._create(package_id=self.package.id)
        self.assertEqual(pallet.location_id, self.stock)

        self.package.location_id = self.other_loc
        self.assertEqual(
            pallet.location_id,
            self.other_loc,
            "location_id dérive du package, jamais saisi directement (INV-004)",
        )

        self.package.location_id = self.stock
        self.assertEqual(pallet.location_id, self.stock, "Deux déplacements de suite")

    # ------------------------------------------------------------------
    # 3. stored exige un emplacement (INV-005)
    # ------------------------------------------------------------------
    def test_stored_state_requires_location(self):
        pallet = self._create()
        self.assertFalse(pallet.location_id)
        with self.assertRaises(ValidationError):
            pallet.state = "stored"

    def test_stored_state_accepted_with_location(self):
        pallet = self._create(package_id=self.package.id)
        pallet.state = "stored"
        self.assertEqual(pallet.state, "stored")

    # ------------------------------------------------------------------
    # 4. Données de dimension
    # ------------------------------------------------------------------
    def test_euro_pallet_dimension_data(self):
        euro = self.env.ref("wms_pallet.pallet_dimension_euro")
        self.assertEqual(euro.length_mm, 1200)
        self.assertEqual(euro.width_mm, 800)
        self.assertEqual(euro.height_mm, 1800)
        self.assertEqual(euro.thickness_mm, 144)
        self.assertAlmostEqual(euro.empty_weight_kg, 25.0, places=2)

    def test_is_multi_lot_follows_the_lot_lines(self):
        """Le bandeau « palette multi-lot » de la fiche lit ce booléen : le
        client web ne sait pas évaluer len() dans une expression de vue."""
        pallet = self._create(
            carton_qty=20,
            lot_line_ids=[
                (0, 0, {"lot_id": self.lot_a.id, "expiry_date": date(2026, 12, 1),
                        "carton_qty": 20}),
            ],
        )
        self.assertFalse(pallet.is_multi_lot)
        pallet.write({
            "carton_qty": 30,
            "lot_line_ids": [
                (0, 0, {"lot_id": self.lot_b.id, "expiry_date": date(2026, 10, 15),
                        "carton_qty": 10}),
            ],
        })
        self.assertTrue(pallet.is_multi_lot)

    def test_lot_line_is_named_and_found_by_its_lot(self):
        """Un champ « Lot de palette » affiche le lot, pas « wms.pallet.lot,16 »,
        et la recherche du many2one trouve la ligne par le nom de son lot."""
        pallet = self._create(
            carton_qty=30,
            lot_line_ids=[
                (0, 0, {"lot_id": self.lot_a.id, "carton_qty": 20}),
                (0, 0, {"lot_id": self.lot_b.id, "carton_qty": 10}),
            ],
        )
        line_a = pallet.lot_line_ids.filtered(lambda line: line.lot_id == self.lot_a)
        self.assertEqual(line_a.display_name, "LOT-A")
        found = self.env["wms.pallet.lot"].name_search(
            "LOT-A", [("pallet_id", "=", pallet.id)]
        )
        self.assertEqual([line_id for line_id, _name in found], [line_a.id])

    def test_lot_line_name_for_finance_and_without_lot(self):
        """La Finance lit les lignes sans droit sur stock.lot ; une ligne sans
        lot montre sa palette plutôt qu'un libellé vide."""
        pallet = self._create(
            carton_qty=30,
            lot_line_ids=[
                (0, 0, {"lot_id": self.lot_a.id, "carton_qty": 20}),
                (0, 0, {"carton_qty": 10}),
            ],
        )
        finance = new_test_user(
            self.env, login="pallet_lot_finance", groups="wms_security.group_finance"
        )
        self.env.invalidate_all()
        lines = pallet.lot_line_ids.with_user(finance)
        self.assertCountEqual(lines.mapped("display_name"), ["LOT-A", pallet.name])
        Line = self.env["wms.pallet.lot"].with_user(finance)
        in_pallet = [("pallet_id", "=", pallet.id)]
        line_a = lines.filtered("lot_id")
        self.assertEqual(Line.search(in_pallet + [("display_name", "ilike", "LOT-A")]), line_a)
        self.assertEqual(
            Line.search(in_pallet + [("display_name", "not ilike", "LOT-A")]),
            lines - line_a,
        )
        self.assertEqual(
            Line.search(in_pallet + [("display_name", "ilike", pallet.name)]), lines
        )

    # ------------------------------------------------------------------
    # 5-6. Lot d'appel et DLC la plus proche (INV-063)
    # ------------------------------------------------------------------
    def test_nearest_expiry_drives_lot_and_date(self):
        pallet = self._create(
            carton_qty=30,
            lot_line_ids=[
                (0, 0, {"lot_id": self.lot_a.id, "expiry_date": date(2026, 12, 1),
                        "carton_qty": 20}),
                (0, 0, {"lot_id": self.lot_b.id, "expiry_date": date(2026, 10, 15),
                        "carton_qty": 10}),
            ],
        )
        self.assertEqual(pallet.expiry_date, date(2026, 10, 15))
        self.assertEqual(pallet.lot_id, self.lot_b, "Lot d'appel FEFO")

        pallet.write({
            "carton_qty": 35,
            "lot_line_ids": [
                (0, 0, {"lot_id": self.lot_c.id, "expiry_date": date(2026, 9, 1),
                        "carton_qty": 5}),
            ],
        })
        self.assertEqual(pallet.expiry_date, date(2026, 9, 1))
        self.assertEqual(pallet.lot_id, self.lot_c, "Recalcul après ajout d'une ligne")

    def test_single_lot_line_drives_both_fields(self):
        pallet = self._create(
            carton_qty=12,
            lot_line_ids=[
                (0, 0, {"lot_id": self.lot_a.id, "expiry_date": date(2027, 1, 31),
                        "carton_qty": 12}),
            ],
        )
        self.assertEqual(pallet.lot_id, self.lot_a)
        self.assertEqual(pallet.expiry_date, date(2027, 1, 31))

    def test_pallet_without_lot_line_is_accepted(self):
        pallet = self._create()
        self.assertFalse(pallet.lot_id)
        self.assertFalse(pallet.expiry_date)
        self.assertTrue(pallet.exists(), "Lot et DLC inconnus → réception autorisée")

    def test_expiry_without_lot_is_accepted(self):
        pallet = self._create(
            carton_qty=8,
            lot_line_ids=[(0, 0, {"expiry_date": date(2026, 11, 5), "carton_qty": 8})],
        )
        self.assertEqual(pallet.expiry_date, date(2026, 11, 5))
        self.assertFalse(pallet.lot_id, "Une DLC sans lot ne fabrique pas de lot d'appel")

    def test_missing_expiry_is_not_treated_as_zero_or_infinite(self):
        pallet = self._create(
            carton_qty=20,
            lot_line_ids=[
                (0, 0, {"lot_id": self.lot_a.id, "carton_qty": 10}),
                (0, 0, {"lot_id": self.lot_b.id, "expiry_date": date(2026, 10, 1),
                        "carton_qty": 10}),
            ],
        )
        self.assertEqual(pallet.expiry_date, date(2026, 10, 1))
        self.assertEqual(pallet.lot_id, self.lot_b)

    def test_single_lot_line_without_expiry_still_sets_lot(self):
        pallet = self._create(
            carton_qty=6,
            lot_line_ids=[(0, 0, {"lot_id": self.lot_a.id, "carton_qty": 6})],
        )
        self.assertFalse(pallet.expiry_date)
        self.assertEqual(pallet.lot_id, self.lot_a)

    def test_two_lots_without_expiry_leave_call_lot_empty(self):
        pallet = self._create(
            carton_qty=10,
            lot_line_ids=[
                (0, 0, {"lot_id": self.lot_a.id, "carton_qty": 5}),
                (0, 0, {"lot_id": self.lot_b.id, "carton_qty": 5}),
            ],
        )
        self.assertFalse(pallet.expiry_date)
        self.assertFalse(pallet.lot_id, "Aucun tie-break arbitraire entre deux lots")

    # ------------------------------------------------------------------
    # Régressions : unicité, 1-1 package, mono-client, mono-article
    # ------------------------------------------------------------------
    @mute_logger("odoo.sql_db")
    def test_duplicate_name_is_refused(self):
        pallet = self._create()
        other = self._create()
        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                other.name = pallet.name

    def _legacy_barcode(self, pallet, code):
        """Une palette d'avant la règle « code-barres = référence » : son code
        diffère de sa référence, posé hors ORM comme le gardent les bases
        existantes."""
        # Le code-barres dérivé à la création attend encore son écriture :
        # sans ce flush, il écraserait la valeur posée ici.
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE wms_pallet SET barcode = %s WHERE id = %s", (code, pallet.id)
        )
        pallet.invalidate_recordset(["barcode"])

    @mute_logger("odoo.sql_db")
    def test_duplicate_barcode_is_refused(self):
        """L'unicité tient encore : le code-barres d'une palette ancienne,
        différent de sa référence, est la seule valeur qu'une palette neuve
        puisse rencontrer, en prenant ce code pour référence."""
        pallet = self._create()
        self._legacy_barcode(pallet, "ANCIEN-CODE-1")
        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self._create(name="ANCIEN-CODE-1")

    # ------------------------------------------------------------------
    # Le code-barres est toujours la référence (décision du 12/11/2026)
    # ------------------------------------------------------------------
    def test_barcode_defaults_to_reference(self):
        pallet = self._create()
        self.assertEqual(pallet.barcode, pallet.name)
        named = self._create(name="PAL-REF-NOMMEE")
        self.assertEqual(named.barcode, "PAL-REF-NOMMEE")

    def test_create_with_another_barcode_is_refused(self):
        with self.assertRaises(ValidationError):
            self._create(barcode="AUTRE-CODE")
        with self.assertRaises(ValidationError):
            self._create(name="PAL-REF-A", barcode="PAL-REF-B")

    def test_create_with_a_context_default_barcode_is_refused(self):
        """Une valeur par défaut du contexte, que le RPC peut envoyer, arrive
        après les valeurs reçues : elle n'échappe pas à la règle."""
        with self.assertRaises(ValidationError):
            self.env["wms.pallet"].with_context(default_barcode="X").create(
                self._pallet_vals()
            )

    def test_create_with_barcode_equal_to_reference_is_accepted(self):
        pallet = self._create(name="PAL-REF-EGAL", barcode="PAL-REF-EGAL")
        self.assertEqual(pallet.barcode, "PAL-REF-EGAL")

    def test_existing_pallet_keeps_its_other_barcode(self):
        """Une palette ancienne garde son code : ni migration ni contrainte
        ne le rabat sur la référence, et ses autres écritures passent."""
        pallet = self._create()
        self._legacy_barcode(pallet, "ANCIEN-CODE-2")
        pallet.write({"client_ref": "REF-CLIENT", "barcode": "ANCIEN-CODE-2"})
        pallet.invalidate_recordset()
        self.assertEqual(pallet.barcode, "ANCIEN-CODE-2")
        self.assertNotEqual(pallet.barcode, pallet.name)

    def test_barcode_is_read_only_in_form(self):
        arch = self.env["wms.pallet"].get_views([(False, "form")])["views"]["form"]["arch"]
        fields_ = etree.fromstring(arch).xpath("//field[@name='barcode']")
        self.assertEqual(len(fields_), 1)
        self.assertEqual(fields_[0].get("readonly"), "1")

    def test_form_create_does_not_send_a_barcode(self):
        """Saisie par le formulaire : le code-barres ne se tape pas, la
        sauvegarde ne l'envoie pas, et la palette reçoit sa référence."""
        form = Form(self.env["wms.pallet"])
        with self.assertRaises(AssertionError):
            form.barcode = "TAPE-A-LA-MAIN"
        form.owner_id = self.owner
        form.product_id = self.product
        form.sanitary_category_id = self.category
        form.carton_qty = 40
        form.dimension_id = self.dimension
        pallet = form.save()
        self.assertEqual(pallet.barcode, pallet.name)

    def test_form_edit_keeps_an_existing_other_barcode(self):
        """Odoo 20 renvoie à la sauvegarde tout champ modifiable : en lecture
        seule, le code-barres d'une palette ancienne ne repart pas, et la
        modification d'un autre champ passe."""
        pallet = self._create()
        self._legacy_barcode(pallet, "ANCIEN-CODE-3")
        form = Form(pallet)
        with self.assertRaises(AssertionError):
            form.barcode = "AUTRE-CODE"
        form.client_ref = "REF-FORMULAIRE"
        form.save()
        pallet.invalidate_recordset()
        self.assertEqual(pallet.client_ref, "REF-FORMULAIRE")
        self.assertEqual(pallet.barcode, "ANCIEN-CODE-3")

    @mute_logger("odoo.sql_db")
    def test_package_is_bound_to_a_single_pallet(self):
        self._create(package_id=self.package.id)
        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self._create(package_id=self.package.id)

    def test_package_with_pallet_cannot_be_deleted(self):
        self._create(package_id=self.package.id)
        with self.assertRaises(Exception):
            with self.env.cr.savepoint():
                self.package.unlink()

    def test_single_owner_single_product(self):
        pallet = self._create(
            carton_qty=10,
            lot_line_ids=[
                (0, 0, {"lot_id": self.lot_a.id, "carton_qty": 10}),
            ],
        )
        foreign_lot = self.env["stock.lot"].create(
            {"name": "LOT-X", "product_id": self.other_product.id}
        )
        with self.assertRaises(ValidationError):
            pallet.write({
                "carton_qty": 20,
                "lot_line_ids": [(0, 0, {"lot_id": foreign_lot.id, "carton_qty": 10})],
            })

    def test_duplicate_lot_on_same_pallet_is_refused(self):
        with self.assertRaises(ValidationError):
            self._create(
                carton_qty=10,
                lot_line_ids=[
                    (0, 0, {"lot_id": self.lot_a.id, "carton_qty": 5}),
                    (0, 0, {"lot_id": self.lot_a.id, "carton_qty": 5}),
                ],
            )

    # ------------------------------------------------------------------
    # Cohérence des cartons (INV-064) et carton_qty > 0
    # ------------------------------------------------------------------
    def test_lot_carton_total_must_match_pallet(self):
        with self.assertRaises(ValidationError):
            self._create(
                carton_qty=40,
                lot_line_ids=[
                    (0, 0, {"lot_id": self.lot_a.id, "carton_qty": 10}),
                ],
            )

    @mute_logger("odoo.sql_db")
    def test_zero_carton_qty_is_refused(self):
        # Guarded by a database CHECK rather than a Python constraint: the rule
        # is absolute and must hold even for writes that bypass the ORM.
        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self._create(carton_qty=0)

    @mute_logger("odoo.sql_db")
    def test_negative_carton_qty_is_refused(self):
        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self._create(carton_qty=-5)

    # ------------------------------------------------------------------
    # expiry_date / lot_id non saisissables (INV-063)
    # ------------------------------------------------------------------
    def test_expiry_and_lot_are_readonly_computed(self):
        pallet_model = self.env["wms.pallet"]
        self.assertTrue(
            pallet_model._fields["expiry_date"].compute,
            "expiry_date doit être calculée depuis les lignes (INV-063)",
        )
        self.assertTrue(pallet_model._fields["expiry_date"].store)
        self.assertFalse(pallet_model._fields["expiry_date"].inverse)
        self.assertTrue(pallet_model._fields["lot_id"].compute)
        self.assertTrue(pallet_model._fields["lot_id"].store)
        self.assertFalse(pallet_model._fields["lot_id"].inverse)

    # ------------------------------------------------------------------
    # INV-003 — le code-barres est immuable
    # ------------------------------------------------------------------
    def test_barcode_cannot_be_rewritten(self):
        """Un code-barres réécrit rend la palette introuvable au scan.

        L'étiquette est imprimée en réception ; le scan d'expédition s'appuie
        dessus. Une réécriture ne produit aucun signal avant le quai.
        """
        pallet = self._create()
        original = pallet.barcode
        with self.assertRaises(ValidationError):
            pallet.barcode = "AUTRE-CODE"
        pallet.invalidate_recordset()
        self.assertEqual(pallet.barcode, original, "Aucune écriture ne doit passer")

    def test_writing_the_same_barcode_is_not_an_error(self):
        pallet = self._create()
        pallet.barcode = pallet.barcode
        self.assertTrue(pallet.barcode)

    # ------------------------------------------------------------------
    # Le propriétaire est figé dès que la palette est rangée
    # ------------------------------------------------------------------
    def test_owner_cannot_change_once_stored(self):
        """La ségrégation par client est le premier pilier du WMS.

        Un changement de propriétaire sur une palette en stock ferait basculer
        la marchandise d'un client dans le compte d'un autre, avec effet sur la
        facturation et sur la couverture du risque.
        """
        pallet = self._create(package_id=self.package.id)
        pallet.state = "stored"
        with self.assertRaises(ValidationError):
            pallet.owner_id = self.other_owner
        pallet.invalidate_recordset()
        self.assertEqual(pallet.owner_id, self.owner)

    def test_owner_can_still_be_corrected_in_draft(self):
        """Corriger une erreur de saisie reste possible, par un geste explicite."""
        pallet = self._create()
        pallet.owner_id = self.other_owner
        self.assertEqual(pallet.owner_id, self.other_owner)

    def test_returning_to_draft_reopens_the_owner(self):
        pallet = self._create(package_id=self.package.id)
        pallet.state = "stored"
        pallet.state = "draft"
        pallet.owner_id = self.other_owner
        self.assertEqual(pallet.owner_id, self.other_owner)

    def test_product_cannot_change_once_stored(self):
        """Règle : « 1 palette = 1 client + 1 article » tout au long du cycle de vie.

        Un changement d'article sur une palette en stock relabelliserait
        silencieusement la marchandise, avec effet sur INV-002, la
        facturation par article et la couverture du risque.
        """
        pallet = self._create(package_id=self.package.id)
        pallet.state = "stored"
        with self.assertRaises(ValidationError):
            pallet.product_id = self.other_product
        pallet.invalidate_recordset()
        self.assertEqual(pallet.product_id, self.product)

    def test_product_can_still_be_corrected_in_draft(self):
        """Corriger une erreur de saisie reste possible, par un geste explicite."""
        pallet = self._create()
        pallet.product_id = self.other_product
        self.assertEqual(pallet.product_id, self.other_product)

    def test_returning_to_draft_reopens_the_product(self):
        pallet = self._create(package_id=self.package.id)
        pallet.state = "stored"
        pallet.state = "draft"
        pallet.product_id = self.other_product
        self.assertEqual(pallet.product_id, self.other_product)

    # ------------------------------------------------------------------
    # declared_value non bloquante
    # ------------------------------------------------------------------
    def test_declared_value_is_optional(self):
        pallet = self._create()
        self.assertEqual(pallet.declared_value, 0.0)

    # ------------------------------------------------------------------
    # Non-régression de wms_package_label
    # ------------------------------------------------------------------
    def test_package_without_pallet_keeps_its_own_behaviour(self):
        """Non-régression de `wms_package_label` : un colis sans palette vit sa vie.

        La version précédente de ce test vérifiait qu'une recherche ne trouvait
        rien — ce qui aurait été vrai même sans le module. Celle-ci exerce le
        colis : il se crée, reçoit du stock, se déplace et s'archive, sans
        qu'aucune contrainte de `wms_pallet` ne s'y oppose.
        """
        loose = self.env["stock.package"].create({"name": "PACK-LOOSE"})
        self.env["stock.quant"].create({
            "product_id": self.product.id,
            "location_id": self.stock.id,
            "quantity": 5.0,
            "package_id": loose.id,
        })
        loose.location_id = self.other_loc
        self.assertEqual(loose.location_id, self.other_loc)
        self.assertFalse(loose.wms_pallet_id, "Aucune palette ne lui est rattachée")
        # Le colis d'une palette est protégé par ondelete="restrict" ; celui-ci
        # ne l'est que par ses quants, comportement natif d'Odoo. La différence
        # est exactement ce que le test doit montrer.
        with self.assertRaises(Exception):
            with self.env.cr.savepoint():
                loose.unlink()

    def test_multi_company_rule_isolates_pallets(self):
        """La règle d'enregistrement isole bien par société.

        Le domaine `company_ids + [False]` est correct, mais rien ne le
        vérifiait : une règle inopérante ne se voit qu'au moment où deux
        sociétés partagent une base.
        """
        other_company = self.env["res.company"].create({"name": "Société Casablanca"})
        mine = self._create()
        theirs = self._create(company_id=other_company.id)

        user = self.env["res.users"].create({
            "name": "Utilisateur société courante",
            "login": "single_company@wms.test",
            "company_id": self.env.company.id,
            "company_ids": [(6, 0, [self.env.company.id])],
            "group_ids": [(4, self.env.ref("stock.group_stock_user").id)],
        })
        visible = self.env["wms.pallet"].with_user(user).search([])
        self.assertIn(mine, visible)
        self.assertNotIn(
            theirs, visible,
            "Une palette d'une autre société ne doit pas être visible",
        )

    # ------------------------------------------------------------------
    # ACL : suppression d'une ligne de lot réservée aux managers
    # ------------------------------------------------------------------
    def test_stock_user_cannot_unlink_lot_line(self):
        """`wms.pallet.lot` ne doit pas s'unlink pour un simple magasinier.

        Une ligne supprimée par un utilisateur `stock.group_stock_user` peut
        être suivie d'une écriture de `residual_carton_qty` (déjà permise) qui
        satisfait le contrôle de somme différé sans que rien ne signale la
        perte du lot/DLC de la ligne effacée — aucun mouvement physique ne
        l'exige, et rien ne peut la reconstituer. La suppression reste
        réservée à `stock.group_stock_manager`, seul habilité aux opérations
        destructrices sur les autres modèles `wms_pallet` (le colis lui-même,
        `wms.pallet`).
        """
        pallet = self._create(
            carton_qty=10,
            lot_line_ids=[(0, 0, {"lot_id": self.lot_a.id, "carton_qty": 10})],
        )
        line = pallet.lot_line_ids
        user = self.env["res.users"].create({
            "name": "Magasinier",
            "login": "warehouse_user@wms.test",
            "group_ids": [(4, self.env.ref("stock.group_stock_user").id)],
        })
        with self.assertRaises(AccessError):
            line.with_user(user).unlink()
        self.assertTrue(line.exists(), "La ligne ne doit pas avoir été supprimée")

    def test_stock_manager_can_still_unlink_lot_line(self):
        """Non-régression : le manager conserve le droit de suppression."""
        pallet = self._create(
            carton_qty=10,
            lot_line_ids=[(0, 0, {"lot_id": self.lot_a.id, "carton_qty": 10})],
        )
        line = pallet.lot_line_ids
        manager = self.env["res.users"].create({
            "name": "Responsable entrepôt",
            "login": "warehouse_manager@wms.test",
            "group_ids": [(4, self.env.ref("stock.group_stock_manager").id)],
        })
        line.with_user(manager).unlink()
        self.assertFalse(line.exists())
