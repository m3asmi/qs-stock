# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Tests for wms_stock_snapshot.

AC-1: _create_snapshot is idempotent — running twice for the same date produces
      the same set of records (no duplicates).
AC-2: DLC alert cron does not create duplicate activities on re-run.
AC-3: Snapshot records have the correct owner/location/product/qty after a
      simulated stock move.
"""
import ast
from datetime import timedelta

from psycopg2 import IntegrityError

from freezegun import freeze_time

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import mute_logger

from odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot import (
    with_snapshot_creation_capability,
)


def _wms_category_vals(env, xmlid="wms_onssa_ma.cat_alimentaire_ambiant"):
    """Catégorie ONSSA, uniquement là où le champ existe.

    Le champ vient de wms_zone_constraint et devient obligatoire avec wms_onssa_ma ;
    aucun des deux n'est une dépendance de ce module, d'où la double garde.
    Le xmlid par défaut est la catégorie ambiante ; les fixtures dont le récit
    l'exige (produit suivi par lot avec DLC, etc.) passent un xmlid dédié.
    """
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref(xmlid, raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


class SnapshotFixtureMixin:
    """Fixtures partagées : entrepôt, propriétaire 3PL, article, réception validée."""

    @classmethod
    def _wms_disable_tier_validation(cls):
        """Neutralise les paliers d'approbation posés sur les réceptions.

        `wms_picking_workflow` pose des `tier.definition` visant toute réception.
        Ces tests-ci ne mesurent pas l'approbation : ils valident un picking
        uniquement pour faire entrer de la marchandise en stock. On s'en affranchit
        donc explicitement, plutôt que d'en dépendre par hasard d'installation.

        Ce module ne dépend pas de `wms_picking_workflow` : en installation isolée,
        le modèle `tier.definition` n'existe pas, d'où la garde.
        """
        if "tier.definition" not in cls.env:
            return
        cls.env["tier.definition"].search(
            [("model_id.model", "=", "stock.picking")]
        ).unlink()

    @classmethod
    def _wms_setup_fixture(cls):
        cls._wms_disable_tier_validation()
        # Basic warehouse / location setup
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.location = warehouse.lot_stock_id

        # Owner (3PL client)
        cls.owner = cls.env["res.partner"].create({"name": "Test Owner 3PL"})

        # Product (not tracked by lot for simplicity)
        category = cls.env["product.category"].search([], limit=1)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Test Product Snapshot",
                "type": "consu",
                "categ_id": category.id,
                **_wms_category_vals(cls.env),
            }
        )

        # Snapshot model shortcut
        cls.Snapshot = cls.env["wms.stock.snapshot"]

    def _make_done_picking(self, qty, picking_type_code="incoming", owner=None):
        """Helper: create and validate a stock picking to produce done move lines."""
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        if picking_type_code == "incoming":
            picking_type = warehouse.in_type_id
            loc_src = self.env.ref("stock.stock_location_suppliers")
            loc_dst = self.location
        else:
            picking_type = warehouse.out_type_id
            loc_src = self.location
            loc_dst = self.env.ref("stock.stock_location_customers")

        vals = {
            "picking_type_id": picking_type.id,
            "location_id": loc_src.id,
            "location_dest_id": loc_dst.id,
            "owner_id": (owner or self.owner).id,
        }
        # wms_reception_valuation exige une valeur déclarée positive sur toute
        # réception et refuse sa validation sans elle. Ce module n'en
        # dépend pas : le champ n'existe qu'en installation combinée, d'où la garde.
        if (
            picking_type_code == "incoming"
            and "wms_valeur_declaree" in self.env["stock.picking"]._fields
        ):
            vals["wms_valeur_declaree"] = 1000.0
        picking = self.env["stock.picking"].create(vals)
        self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": qty,
                "picking_id": picking.id,
                "location_id": loc_src.id,
                "location_dest_id": loc_dst.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            if not ml.quantity:
                ml.quantity = qty
            # 3PL : une ligne de réception porte le client de la réception.
            if not ml.owner_id:
                ml.owner_id = picking.owner_id
        picking.button_validate()
        return picking

    def _wms_dlc_lot(
        self, product, name, days, *, owner=None, state=None, company=None
    ):
        """Un lot dont la ligne de palette porte la DLC à J+``days``.

        L'alerte DLC lit ``wms.pallet.lot.expiry_date`` des palettes en stock :
        le lot seul, sans palette, n'est plus alerté. ``state`` pose l'état de
        la palette (``draft``, ``shipped``, ``depleted``) quand le test en a besoin,
        sinon elle est reçue et rangée (``stored``), seul état en stock ;
        ``company``, la société du lot et de sa palette (la courante à défaut).
        """
        company = company or self.env.company
        state = state or "stored"
        lot = self.env["stock.lot"].create(
            {
                "name": name,
                "product_id": product.id,
                "company_id": company.id,
                "expiration_date": fields.Datetime.now() + timedelta(days=days),
            }
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": (owner or self.owner).id,
                "product_id": product.id,
                "carton_qty": 10,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "company_id": company.id,
                "lot_line_ids": [
                    (
                        0,
                        0,
                        {
                            "lot_id": lot.id,
                            "expiry_date": fields.Date.today() + timedelta(days=days),
                            "carton_qty": 10,
                        },
                    )
                ],
            }
        )
        if state == "stored":
            self._wms_store_pallet(pallet)
        else:
            pallet.state = state
        return lot

    def _wms_store_pallet(self, pallet):
        """Reçoit et range la palette : seul état où ses lots sont en stock.

        Une palette rangée tient sa position de son colis (contrainte).
        """
        pallet.package_id = self.env["stock.package"].create(
            {"name": "PAL-%s" % pallet.name, "location_id": self.location.id}
        )
        pallet.state = "stored"


# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
@tagged("at_install", "-post_install")
class TestWmsStockSnapshot(SnapshotFixtureMixin, TransactionCase):
    """Unit tests for wms_stock_snapshot."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()

    def test_create_snapshot_idempotent(self):
        """AC-1: Running _create_snapshot twice for the same date creates no duplicates."""
        snap_date = fields.Date.today()

        # Create done stock movement so there is something to snapshot
        self._make_done_picking(10.0)

        count_before = self.Snapshot.search_count(
            [("date", "=", snap_date), ("owner_id", "=", self.owner.id)]
        )

        # First run
        self.Snapshot._create_snapshot(snap_date, snapshot_type="monthly")
        count_after_first = self.Snapshot.search_count(
            [("date", "=", snap_date), ("owner_id", "=", self.owner.id)]
        )
        self.assertGreater(
            count_after_first, count_before, "First run must create records"
        )

        # Second run — must not add new rows (idempotency)
        self.Snapshot._create_snapshot(snap_date, snapshot_type="monthly")
        count_after_second = self.Snapshot.search_count(
            [("date", "=", snap_date), ("owner_id", "=", self.owner.id)]
        )
        self.assertEqual(
            count_after_first,
            count_after_second,
            "Second run must not create duplicate snapshot rows",
        )

    def test_dlc_alert_no_duplicate(self):
        """AC-2: DLC alert cron does not create duplicate activities on re-run."""
        product_tracked = self.env["product.product"].create(
            {
                "name": "DLC Product",
                "type": "consu",
                "tracking": "lot",
                "use_expiration_date": True,
                "categ_id": self.product.categ_id.id,
                # Produits laitiers : régime positif (réfrigéré), le récit
                # naturel d'un produit suivi par lot avec DLC.
                **_wms_category_vals(self.env, xmlid="wms_onssa_ma.cat_paoa_04"),
            }
        )
        lot = self._wms_dlc_lot(product_tracked, "LOT-DLC-001", 3)

        # First cron run → creates activity
        self.Snapshot.action_run_dlc_alert()
        alert_type = self.env["mail.activity.type"].search(
            [("name", "=", "Alerte DLC")], limit=1
        )
        self.assertTrue(
            alert_type, "le type d'activité « Alerte DLC » doit être créé par le cron"
        )
        count_after_first = self.env["mail.activity"].search_count(
            [
                ("res_model", "=", "stock.lot"),
                ("res_id", "=", lot.id),
                ("activity_type_id", "=", alert_type.id),
            ]
        )
        self.assertGreaterEqual(
            count_after_first, 1, "First run must create an activity on the lot"
        )

        # Second cron run → must NOT add a second activity on the same lot
        self.Snapshot.action_run_dlc_alert()
        count_after_second = self.env["mail.activity"].search_count(
            [
                ("res_model", "=", "stock.lot"),
                ("res_id", "=", lot.id),
                ("activity_type_id", "=", alert_type.id),
            ]
        )
        self.assertEqual(
            count_after_first,
            count_after_second,
            "Second DLC cron run must not duplicate activities",
        )

    def test_snapshot_qty_matches_moves(self):
        """AC-3: Snapshot qty reflects validated stock moves for the owner."""
        snap_date = fields.Date.today()

        # Two incoming pickings for the owner
        self._make_done_picking(5.0)
        self._make_done_picking(3.0)

        self.Snapshot._create_snapshot(snap_date, snapshot_type="manual")

        snaps = self.Snapshot.search(
            [
                ("date", "=", snap_date),
                ("owner_id", "=", self.owner.id),
                ("product_id", "=", self.product.id),
                ("location_id", "=", self.location.id),
            ]
        )
        self.assertTrue(
            snaps, "Expected at least one snapshot record for the test owner"
        )
        total_qty = sum(snaps.mapped("qty"))
        self.assertAlmostEqual(
            total_qty,
            8.0,
            places=2,
            msg="Snapshot qty must equal sum of done move lines (5+3=8)",
        )


class TestWmsStockSnapshotUniqueness(TransactionCase):
    """INV-085/INV-086 : l'unicité d'une ligne de snapshot est garantie **par la base**.

    Les assertions portent sur `pg_constraint`, jamais sur la déclaration du modèle :
    c'est précisément la confusion entre déclarer et garantir qui a produit le défaut
    corrigé par TASK-065.
    """

    CONSTRAINT = "wms_stock_snapshot_unique_snapshot_line"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Snapshot Owner"})
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.location = warehouse.lot_stock_id
        cls.product = cls.env["product.product"].create(
            {
                "name": "Snapshot Uniqueness Product",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.lot = cls.env["stock.lot"].create(
            {"name": "LOT-UNIQ-001", "product_id": cls.product.id}
        )

    def _vals(self, **overrides):
        vals = {
            "date": fields.Date.today(),
            "owner_id": self.owner.id,
            "location_id": self.location.id,
            "product_id": self.product.id,
            "lot_id": False,
            "qty": 1.0,
        }
        vals.update(overrides)
        return vals

    def test_constraint_exists_in_database(self):
        """La contrainte est présente dans pg_constraint, pas seulement déclarée."""
        self.env.cr.execute(
            """
            SELECT contype FROM pg_constraint
            WHERE conrelid = 'wms_stock_snapshot'::regclass
              AND conname = %s
            """,
            (self.CONSTRAINT,),
        )
        row = self.env.cr.fetchone()
        self.assertTrue(
            row, "La contrainte d'unicité n'existe pas en base — elle est fantôme."
        )
        self.assertEqual(row[0], "u", "La contrainte doit être de type UNIQUE.")

    def test_duplicate_without_lot_is_refused(self):
        """Deux lignes identiques sans lot doivent être refusées (cas NULL).

        C'est le cas limite : en unicité classique, NULL n'égale jamais NULL
        et le doublon passerait. La contrainte est posée en NULLS NOT DISTINCT.
        """
        with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(self._vals())
        with self.assertRaises(IntegrityError):
            with mute_logger("odoo.sql_db"):
                with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
                    self._vals()
                )
                self.env.cr.flush()

    def test_duplicate_with_same_lot_is_refused(self):
        """Deux lignes identiques portant le même lot doivent être refusées."""
        with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
            self._vals(lot_id=self.lot.id)
        )
        with self.assertRaises(IntegrityError):
            with mute_logger("odoo.sql_db"):
                with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
                    self._vals(lot_id=self.lot.id)
                )
                self.env.cr.flush()

    def test_distinct_lot_is_accepted(self):
        """La contrainte ne doit pas être plus large qu'annoncé : un lot distinct passe."""
        other = self.env["stock.lot"].create(
            {"name": "LOT-UNIQ-002", "product_id": self.product.id}
        )
        first = with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
            self._vals(lot_id=self.lot.id)
        )
        second = with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
            self._vals(lot_id=other.id)
        )
        self.env.cr.flush()
        self.assertNotEqual(first.id, second.id)

    def test_distinct_date_is_accepted(self):
        """Une date distincte reste acceptée."""
        first = with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
            self._vals()
        )
        second = with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
            self._vals(date=fields.Date.today() - timedelta(days=1))
        )
        self.env.cr.flush()
        self.assertNotEqual(first.id, second.id)

    def test_constraint_covers_exactly_the_seven_key_columns(self):
        """La contrainte porte sur les sept colonnes annoncées, ni plus ni moins.

        Contrôler `conname` seul laisserait passer une contrainte correctement
        nommée mais posée sur les mauvaises colonnes : le nom n'est pas la garantie.

        `snapshot_type` est la septième depuis TASK-096. Sans elle, un relevé
        quotidien et un relevé mensuel de la même journée s'excluaient l'un
        l'autre, et le mensuel — la preuve de facturation — était celui qui
        restait vide. Les six autres sont inchangées : le vrai doublon, deux
        relevés du même type sur la même clé, reste interdit.
        """
        self.env.cr.execute(
            """
            SELECT array_agg(att.attname ORDER BY att.attname)
            FROM pg_constraint con
            JOIN unnest(con.conkey) AS k(attnum) ON TRUE
            JOIN pg_attribute att
              ON att.attrelid = con.conrelid AND att.attnum = k.attnum
            WHERE con.conrelid = 'wms_stock_snapshot'::regclass
              AND con.conname = %s
            """,
            (self.CONSTRAINT,),
        )
        (columns,) = self.env.cr.fetchone()
        self.assertEqual(
            sorted(columns),
            sorted(
                [
                    "company_id",
                    "date",
                    "location_id",
                    "lot_id",
                    "owner_id",
                    "product_id",
                    "snapshot_type",
                ]
            ),
        )

    def test_distinct_owner_is_accepted(self):
        """Un propriétaire distinct reste accepté."""
        other = self.env["res.partner"].create({"name": "Autre Propriétaire"})
        self._assert_pair_accepted(self._vals(), self._vals(owner_id=other.id))

    def test_distinct_location_is_accepted(self):
        """Un emplacement distinct reste accepté."""
        other = self.env["stock.location"].create(
            {
                "name": "Emplacement Unicité",
                "usage": "internal",
                "location_id": self.location.location_id.id or self.location.id,
            }
        )
        self._assert_pair_accepted(self._vals(), self._vals(location_id=other.id))

    def test_distinct_product_is_accepted(self):
        """Un article distinct reste accepté."""
        other = self.env["product.product"].create(
            {
                "name": "Autre Article Unicité",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(self.env),
            }
        )
        self._assert_pair_accepted(self._vals(), self._vals(product_id=other.id))

    def test_distinct_company_is_accepted(self):
        """Une société distincte reste acceptée — la contrainte est multi-société."""
        other = self.env["res.company"].create({"name": "Snapshot Unicité SA"})
        # Un emplacement sans société : un relevé ne cite que celui de sa société.
        shared = self.env["stock.location"].create(
            {"name": "Emplacement commun", "usage": "internal", "company_id": False}
        )
        self._assert_pair_accepted(
            self._vals(location_id=shared.id),
            self._vals(location_id=shared.id, company_id=other.id),
        )

    def _assert_pair_accepted(self, first_vals, second_vals):
        """Deux lignes ne différant que par un champ de la clé doivent coexister."""
        first = with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
            first_vals
        )
        second = with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
            second_vals
        )
        self.env.cr.flush()
        self.assertNotEqual(first.id, second.id)


@tagged("at_install", "-post_install")
class TestWmsStockSnapshotTask019(SnapshotFixtureMixin, TransactionCase):
    # Ces tests attendent wms_3pl_billing, installé après ce module : la
    # sous-classe post_install ci-dessous les exécute. Le repli sans billing
    # (test_threshold_alert_skipped_without_billing_module) tourne ici.
    _NEEDS_BILLING = (
        "test_threshold_alert_emails_once_per_owner_per_day",
        "test_threshold_alert_silent_below_threshold",
        "test_threshold_alert_reads_the_version_in_force_today",
    )

    def setUp(self):
        super().setUp()
        if (
            type(self) is TestWmsStockSnapshotTask019
            and self._testMethodName in self._NEEDS_BILLING
        ):
            self.skipTest("rejoué en post_install")

    """TASK-019 : snapshot quotidien + rétention, e-mail DLC réel, alerte de seuil."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()
        cls.Mail = cls.env["mail.mail"]
        cls.Params = cls.env["ir.config_parameter"].sudo()

    # ------------------------------------------------------------------
    # Fabriques
    # ------------------------------------------------------------------
    def _snapshot_row(self, **overrides):
        vals = {
            "date": fields.Date.today(),
            "owner_id": self.owner.id,
            "location_id": self.location.id,
            "product_id": self.product.id,
            "qty": 1.0,
            "snapshot_type": "daily",
        }
        vals.update(overrides)
        # La pièce figée se fabrique par le chemin serveur ; un test qui en pose
        # une simule ce chemin et le dit, plutôt que d'être exempté de la garde.
        return with_snapshot_creation_capability(self.Snapshot).create(vals)

    def _store_pallets(self, owner, count):
        """Met ``count`` palettes en stock pour ``owner``.

        Avec ``wms_pallet`` installé, ce sont de vraies ``wms.pallet`` en état
        ``stored`` (la définition que l'alerte partage avec
        ``wms_forfait_overrun``) ; sinon le repli est la quantité en stock issue
        d'une réception validée.
        """
        if "wms.pallet" not in self.env:
            self._make_done_picking(float(count), owner=owner)
            return
        product = self.env["product.product"].create(
            {
                "name": "Article palettisé seuil",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(self.env),
            }
        )
        location = self.env.ref("stock.stock_location_stock")
        packages = self.env["stock.package"].create(
            [{"name": f"PACK-SEUIL-{owner.id}-{i}"} for i in range(count)]
        )
        self.env["stock.quant"].create(
            [
                {
                    "product_id": product.id,
                    "location_id": location.id,
                    "quantity": 1.0,
                    "package_id": pkg.id,
                }
                for pkg in packages
            ]
        )
        now = fields.Datetime.now()
        self.env["wms.pallet"].create(
            [
                {
                    "owner_id": owner.id,
                    "product_id": product.id,
                    "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                    "carton_qty": 1,
                    "package_id": pkg.id,
                    "reception_datetime": now - timedelta(seconds=count - i),
                    "declared_value": 100.0,
                    "state": "stored",
                }
                for i, pkg in enumerate(packages)
            ]
        )

    def _owner_with_forfait(self, name, threshold):
        owner = self.env["res.partner"].create({"name": name})
        contract = self.env["contract.contract"].create(
            {
                "name": f"Contrat {name}",
                "partner_id": owner.id,
                "date_start": fields.Date.today() - timedelta(days=30),
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "forfait",
                "forfait_threshold": threshold,
            }
        ).action_validate()
        return owner

    def _mails_for(self, model, res_id):
        return self.Mail.search([("model", "=", model), ("res_id", "=", res_id)])

    # ------------------------------------------------------------------
    # (a) snapshot quotidien
    # ------------------------------------------------------------------
    def test_daily_snapshot_creates_daily_rows(self):
        self._make_done_picking(4.0)
        created = self.Snapshot.action_run_daily_snapshot()
        rows = self.Snapshot.search(
            [
                ("date", "=", fields.Date.today()),
                ("owner_id", "=", self.owner.id),
                ("snapshot_type", "=", "daily"),
            ]
        )
        self.assertGreaterEqual(created, 1)
        self.assertTrue(rows, "Le cron quotidien doit créer des lignes de type daily")
        self.assertAlmostEqual(sum(rows.mapped("qty")), 4.0, places=2)

    # ------------------------------------------------------------------
    # (b) rétention : seules les lignes daily anciennes disparaissent
    # ------------------------------------------------------------------
    def test_prune_removes_only_old_daily_rows(self):
        today = fields.Date.today()
        old_daily = self._snapshot_row(date=today - timedelta(days=100))
        recent_daily = self._snapshot_row(date=today - timedelta(days=10))
        old_monthly = self._snapshot_row(
            date=today - timedelta(days=101), snapshot_type="monthly"
        )
        old_manual = self._snapshot_row(
            date=today - timedelta(days=102), snapshot_type="manual"
        )

        pruned = self.Snapshot._prune_daily_snapshots()

        self.assertEqual(pruned, 1)
        self.assertFalse(old_daily.exists(), "Une ligne daily au-delà de 90 jours est purgée")
        self.assertTrue(recent_daily.exists(), "Une ligne daily récente est conservée")
        self.assertTrue(old_monthly.exists(), "Les lignes monthly ne sont jamais purgées")
        self.assertTrue(old_manual.exists(), "Les lignes manual ne sont jamais purgées")

    def test_prune_horizon_is_ninety_days(self):
        self.assertEqual(self.Snapshot.DAILY_RETENTION_DAYS, 90)
        today = fields.Date.today()
        boundary = self._snapshot_row(date=today - timedelta(days=90))
        beyond = self._snapshot_row(date=today - timedelta(days=91))
        self.Snapshot._prune_daily_snapshots()
        self.assertTrue(boundary.exists(), "J-90 est encore dans l'horizon")
        self.assertFalse(beyond.exists(), "J-91 est au-delà de l'horizon")

    # ------------------------------------------------------------------
    # (c) l'alerte DLC envoie un e-mail réel, une seule fois par lot
    # ------------------------------------------------------------------
    def test_dlc_alert_sends_one_email_per_lot(self):
        product_tracked = self.env["product.product"].create(
            {
                "name": "DLC Product Mail",
                "type": "consu",
                "tracking": "lot",
                "use_expiration_date": True,
                "categ_id": self.product.categ_id.id,
                **_wms_category_vals(self.env, xmlid="wms_onssa_ma.cat_paoa_04"),
            }
        )
        lot = self._wms_dlc_lot(product_tracked, "LOT-DLC-MAIL-001", 2)
        responsible = self.Snapshot._dlc_responsible_partner()
        before = len(self._mails_for("stock.lot", lot.id))

        self.Snapshot.action_run_dlc_alert()
        mails = self._mails_for("stock.lot", lot.id)
        self.assertEqual(len(mails) - before, 1, "Un e-mail réel doit être généré pour le lot")
        self.assertIn(responsible, mails[0].recipient_ids)
        self.assertIn("LOT-DLC-MAIL-001", mails[0].subject)

        # Le lot déjà alerté (activité présente) ne reçoit pas de second e-mail.
        self.Snapshot.action_run_dlc_alert()
        self.assertEqual(len(self._mails_for("stock.lot", lot.id)) - before, 1)

    # ------------------------------------------------------------------
    # (d) alerte de dépassement de seuil
    # ------------------------------------------------------------------
    def test_alert_recipients_default_to_company_partner(self):
        self.Params.set_str(self.Snapshot.ALERT_RECIPIENTS_PARAM, "")
        self.assertEqual(self.Snapshot._alert_recipients(), self.env.company.partner_id)

    def test_alert_recipients_read_from_parameter(self):
        direction = self.env["res.partner"].create({"name": "Direction Test"})
        commercial = self.env["res.partner"].create({"name": "Commercial Test"})
        self.Params.set_str(
            self.Snapshot.ALERT_RECIPIENTS_PARAM, f"{direction.id}, {commercial.id}"
        )
        self.assertEqual(
            self.Snapshot._alert_recipients(), direction | commercial
        )

    def test_threshold_alert_emails_once_per_owner_per_day(self):
        if "wms.tariff.config" not in self.env:
            self.skipTest("wms_3pl_billing absent : alerte de seuil non installée")
        owner = self._owner_with_forfait("Client Seuil Dépassé", 2.0)
        self._store_pallets(owner, 3)
        direction = self.env["res.partner"].create(
            {"name": "Direction Test", "email": "direction@example.com"}
        )
        self.Params.set_str(self.Snapshot.ALERT_RECIPIENTS_PARAM, str(direction.id))
        self.Params.set_str(self.Snapshot.THRESHOLD_ALERT_LOG_PARAM, "{}")
        before = len(self._mails_for("res.partner", owner.id))

        sent = self.Snapshot.action_run_threshold_alert()

        self.assertGreaterEqual(sent, 1)
        mails = self._mails_for("res.partner", owner.id)
        self.assertEqual(len(mails) - before, 1, "Un e-mail par client en dépassement")
        self.assertIn(direction, mails[0].recipient_ids)
        self.assertIn("Client Seuil Dépassé", mails[0].subject)
        self.assertIn(">3<", mails[0].body_html.replace(" ", ""))

        # Deuxième passage le même jour : aucune nouvelle alerte pour ce client.
        self.assertEqual(self.Snapshot.action_run_threshold_alert(), 0)
        self.assertEqual(len(self._mails_for("res.partner", owner.id)) - before, 1)

    def test_threshold_alert_silent_below_threshold(self):
        if "wms.tariff.config" not in self.env:
            self.skipTest("wms_3pl_billing absent : alerte de seuil non installée")
        owner = self._owner_with_forfait("Client Sous Seuil", 5.0)
        self._store_pallets(owner, 3)
        self.Params.set_str(self.Snapshot.THRESHOLD_ALERT_LOG_PARAM, "{}")
        before = len(self._mails_for("res.partner", owner.id))

        self.Snapshot.action_run_threshold_alert()

        self.assertEqual(len(self._mails_for("res.partner", owner.id)), before)

    def test_threshold_alert_reads_the_version_in_force_today(self):
        if "wms.tariff.config" not in self.env:
            self.skipTest("wms_3pl_billing absent : alerte de seuil non installée")
        owner = self._owner_with_forfait("Client Seuil Versionné", 5.0)
        tariff = self.env["wms.tariff.config"].search(
            [("contract_id.partner_id", "=", owner.id)]
        )
        version = tariff.browse(tariff.action_new_version()["res_id"])
        version.forfait_threshold = 50.0
        # Un brouillon n'est pas en vigueur.
        self.assertEqual(self.Snapshot._forfait_thresholds()[owner], 5.0)
        # Validée aujourd'hui, la version ne vaut qu'au mois prochain.
        version.action_validate()
        self.assertEqual(self.Snapshot._forfait_thresholds()[owner], 5.0)
        next_month = version.effective_month
        with freeze_time(f"{next_month} 12:00:00"):
            self.assertEqual(self.Snapshot._forfait_thresholds()[owner], 50.0)

    def test_threshold_alert_skipped_without_billing_module(self):
        if "wms.tariff.config" in self.env:
            self.skipTest(
                "wms_3pl_billing installé : le repli sans modèle tarifaire n'est pas exerçable"
            )
        self.assertEqual(self.Snapshot._forfait_thresholds(), {})
        self.assertEqual(self.Snapshot.action_run_threshold_alert(), 0)


@tagged("post_install", "-at_install")
class TestWmsStockSnapshotTask019PostInstall(TestWmsStockSnapshotTask019):
    """Les tests de l'alerte de seuil, une fois ``wms_3pl_billing`` installé.

    À l'installation de ce module, ``wms.tariff.config`` n'existe pas encore :
    les tests de l'alerte de seuil s'y sautent. Rejoués ici, ils s'exécutent.
    Les autres restent en at_install : en post_install, les gardes des modules
    installés après celui-ci (fiche de contrôle de réception) s'appliqueraient
    à leurs fixtures. Le repli sans ``wms_3pl_billing`` y reste aussi : il veut
    le module absent, ce qu'il est toujours à l'installation de ce module, dont
    ``wms_3pl_billing`` dépend.
    """

    # Le chargeur d'Odoo ne collecte que les méthodes de la classe elle-même.
    allow_inherited_tests_method = True

    def setUp(self):
        super().setUp()
        name = self._testMethodName
        if (
            not name.startswith("test_threshold_alert_")
            or name == "test_threshold_alert_skipped_without_billing_module"
        ):
            self.skipTest("déjà exécuté en at_install")


class TestWmsSnapshotAlertRecipientsSetting(TransactionCase):
    """L'écran de réglage et le paramètre système disent la même chose.

    Le cron lit `wms_stock_snapshot.alert_recipient_ids` ; l'écran écrit ce même
    paramètre. Un écart entre les deux enverrait l'alerte à personne sans que
    l'utilisateur puisse le voir, d'où les deux sens vérifiés ici.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Settings = cls.env["res.config.settings"]
        cls.Params = cls.env["ir.config_parameter"].sudo()
        cls.param = cls.env["wms.stock.snapshot"].ALERT_RECIPIENTS_PARAM
        cls.partners = cls.env["res.partner"].create(
            [{"name": "Direction Test"}, {"name": "Commercial Test"}]
        )

    def test_setting_writes_the_parameter(self):
        settings = self.Settings.create({"wms_alert_recipient_ids": [(6, 0, self.partners.ids)]})
        settings.execute()

        stored = self.Params.get_str(self.param, "")
        self.assertEqual(
            sorted(int(tok) for tok in stored.split(",")),
            sorted(self.partners.ids),
        )

    def test_parameter_shows_up_in_the_setting(self):
        self.Params.set_str(self.param, ",".join(str(i) for i in self.partners.ids))

        settings = self.Settings.create({})

        self.assertEqual(settings.wms_alert_recipient_ids, self.partners)

    def test_deleted_contact_is_dropped_not_crashing(self):
        gone = self.env["res.partner"].create({"name": "Contact supprimé"})
        self.Params.set_str(self.param, f"{self.partners[0].id};{gone.id}")
        gone.unlink()

        settings = self.Settings.create({})

        self.assertEqual(settings.wms_alert_recipient_ids, self.partners[0])

    def test_empty_selection_clears_the_parameter(self):
        self.Params.set_str(self.param, str(self.partners[0].id))
        settings = self.Settings.create({"wms_alert_recipient_ids": [(5, 0, 0)]})
        settings.execute()

        # set_str("") vide le paramètre (vide vaut non défini) : absent ou vide, le lecteur du
        # cron retombe dans les deux cas sur une liste de destinataires vide.
        self.assertFalse(self.Params.get_str(self.param, ""))
        # Liste vide : le modèle retombe sur le contact de la société.
        self.assertEqual(
            self.env["wms.stock.snapshot"]._alert_recipients(),
            self.env.company.partner_id,
        )


@tagged("at_install", "-post_install")
class TestWmsMonthlySnapshotImmutability(SnapshotFixtureMixin, TransactionCase):
    """Le relevé mensuel est figé (« données immuables »).

    Avant cette série, l'immuabilité était une convention : un commentaire
    disait que les lignes mensuelles ne sont jamais purgées, et rien dans la
    base ne l'empêchait. Une pièce qui justifie une facture ne peut pas
    reposer sur une consigne.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()
        # Article distinct conservé pour que ces tests restent lisibles :
        # ils portent sur des cas où deux lignes doivent rester distinctes par
        # autre chose que le type. Depuis TASK-098, l'unicité inclut
        # ``snapshot_type`` (INV-149), si bien qu'une ligne mensuelle et une
        # ligne quotidienne du même article le même jour coexistent — ce que
        # vérifie TestWmsSnapshotTypeIsPartOfIdentity, sans contournement.
        cls.other_product = cls.env["product.product"].create(
            {
                "name": "Test Product Snapshot bis",
                "type": "consu",
                "categ_id": cls.product.categ_id.id,
                **_wms_category_vals(cls.env),
            }
        )

    def _row(self, snapshot_type="monthly", **overrides):
        vals = {
            "date": fields.Date.today(),
            "owner_id": self.owner.id,
            "location_id": self.location.id,
            "product_id": self.product.id,
            "qty": 3.0,
            "snapshot_type": snapshot_type,
        }
        vals.update(overrides)
        # La pièce figée se fabrique par le chemin serveur ; un test qui en pose
        # une simule ce chemin et le dit, plutôt que d'être exempté de la garde.
        return with_snapshot_creation_capability(self.Snapshot).create(vals)

    # ── Le refus ─────────────────────────────────────────────────────────

    def test_monthly_row_refuses_any_write(self):
        row = self._row()
        with self.assertRaises(UserError):
            row.qty = 99.0
        self.assertEqual(row.qty, 3.0, "la quantité n'a pas bougé après le refus")

    def test_monthly_row_refuses_a_write_even_in_sudo(self):
        """Le verrou est celui de la pièce, pas celui des droits."""
        row = self._row()
        with self.assertRaises(UserError):
            row.sudo().write({"qty": 42.0})

    def test_monthly_row_cannot_be_relabelled_to_escape_the_lock(self):
        """Requalifier en quotidien rendrait la ligne effaçable."""
        row = self._row()
        with self.assertRaises(UserError):
            row.write({"snapshot_type": "daily"})
        self.assertEqual(row.snapshot_type, "monthly")

    def test_a_daily_row_cannot_be_promoted_into_the_lock(self):
        """Requalifier en mensuel rendrait la ligne définitivement immuable.

        Combiné au droit de création, cela permettrait d'injecter dans un mois
        une ligne que la facturation rejetterait ensuite pour toujours.
        """
        daily = self._row(snapshot_type="daily", qty=1.0)
        with self.assertRaises(UserError):
            daily.write({"snapshot_type": "monthly"})
        self.assertEqual(daily.snapshot_type, "daily")

    def test_monthly_row_refuses_unlink(self):
        row = self._row()
        with self.assertRaises(UserError):
            row.unlink()
        self.assertTrue(row.exists())

    def test_a_mixed_batch_is_refused_whole(self):
        """Une écriture qui touche une ligne figée est refusée en bloc."""
        monthly = self._row()
        daily = self._row(
            snapshot_type="daily", qty=1.0, product_id=self.other_product.id
        )
        with self.assertRaises(UserError):
            (monthly | daily).write({"qty": 7.0})
        self.assertEqual(daily.qty, 1.0, "la ligne quotidienne n'a pas été écrite non plus")

    # ── Ce qui reste permis ──────────────────────────────────────────────

    def test_daily_rows_stay_writable_and_prunable(self):
        daily = self._row(snapshot_type="daily", qty=1.0)
        daily.qty = 5.0
        self.assertEqual(daily.qty, 5.0)
        daily.unlink()
        self.assertFalse(daily.exists())

    def test_manual_rows_stay_writable(self):
        """Une édition à la demande n'est pas le relevé de fin de mois."""
        manual = self._row(snapshot_type="manual", qty=2.0)
        manual.qty = 4.0
        self.assertEqual(manual.qty, 4.0)
        manual.unlink()
        self.assertFalse(manual.exists())

    def test_pruning_daily_rows_is_unaffected(self):
        old = fields.Date.today() - timedelta(days=200)
        self._row(snapshot_type="daily", date=old, qty=1.0)
        self._row(
            snapshot_type="monthly",
            date=old,
            qty=1.0,
            product_id=self.other_product.id,
        )

        self.Snapshot._prune_daily_snapshots()

        self.assertFalse(
            self.Snapshot.search(
                [("date", "=", old), ("snapshot_type", "=", "daily")]
            )
        )
        self.assertTrue(
            self.Snapshot.search(
                [("date", "=", old), ("snapshot_type", "=", "monthly")]
            ),
            "la purge ne touche jamais une ligne mensuelle",
        )

    # ── La porte ─────────────────────────────────────────────────────────

    def test_regeneration_replaces_the_whole_statement(self):
        """Seule porte du verrou : reprendre le relevé, pas le retoucher."""
        day = fields.Date.today()
        stale = self._row(date=day, qty=999.0)
        self._make_done_picking(6.0, owner=self.owner)

        created = self.Snapshot.action_wms_regenerate_monthly_snapshot(day)

        self.assertFalse(stale.exists(), "l'ancienne ligne a été retirée")
        self.assertGreaterEqual(created, 1)
        rebuilt = self.Snapshot.search(
            [("date", "=", day), ("snapshot_type", "=", "monthly")]
        )
        self.assertTrue(rebuilt)
        self.assertNotIn(999.0, rebuilt.mapped("qty"))

    def test_regeneration_refuses_a_missing_date(self):
        with self.assertRaises(UserError):
            self.Snapshot.action_wms_regenerate_monthly_snapshot()

    def test_regeneration_is_reserved_to_stock_managers(self):
        day = fields.Date.today()
        self._row(date=day)
        plain = self.env["res.users"].create(
            {
                "name": "Magasinier sans droits",
                "login": "magasinier_releve",
                "group_ids": [(6, 0, [self.env.ref("stock.group_stock_user").id])],
            }
        )
        with self.assertRaises(AccessError):
            self.Snapshot.with_user(plain).action_wms_regenerate_monthly_snapshot(day)

    def test_the_refusal_names_who_may_resume(self):
        plain = self.env["res.users"].create(
            {
                "name": "Magasinier refusé",
                "login": "magasinier_refuse",
                "group_ids": [(6, 0, [self.env.ref("stock.group_stock_user").id])],
            }
        )
        with self.assertRaises(AccessError) as refusal:
            self.Snapshot.with_user(plain).action_wms_regenerate_monthly_snapshot(
                fields.Date.today()
            )
        self.assertEqual(
            str(refusal.exception),
            self.Snapshot._wms_regenerate_refusal_message(),
        )
        self.assertIn("gestionnaire de stock", str(refusal.exception))

    def test_the_capability_is_not_reachable_by_hand(self):
        """Poser la clé dans le contexte à la main ne déverrouille rien."""
        row = self._row()
        with self.assertRaises(UserError):
            row.with_context(_wms_snapshot_regen_capability=True).unlink()
        self.assertTrue(row.exists())


@tagged("at_install", "-post_install")
class TestWmsSnapshotTypeIsPartOfIdentity(SnapshotFixtureMixin, TransactionCase):
    """Un relevé n'est identifié qu'avec son type (TASK-096).

    Avant cette série, la clé d'unicité et le contrôle d'idempotence portaient
    sur (date, client, emplacement, article, lot, société) — sans le type. Le
    relevé quotidien du dernier jour du mois prenait donc la place du relevé
    mensuel : celui-ci restait vide, la facturation refusait de tourner sur un
    relevé incomplet, et le mois passait sans une seule facture.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()

    def _rows(self, day, snapshot_type):
        return self.Snapshot.search(
            [("date", "=", day), ("snapshot_type", "=", snapshot_type)]
        )

    # ── FLOW-100 / FLOW-101 : les deux relevés du même jour coexistent ────

    def test_daily_then_monthly_both_exist(self):
        """Le cas observé : le quotidien passe d'abord, le mensuel doit suivre."""
        day = fields.Date.today()
        self._make_done_picking(10.0)

        created_daily = self.Snapshot._create_snapshot(day, snapshot_type="daily")
        created_monthly = self.Snapshot._create_snapshot(day, snapshot_type="monthly")

        self.assertGreaterEqual(created_daily, 1)
        self.assertGreaterEqual(
            created_monthly,
            1,
            "le relevé mensuel doit produire ses lignes même si le quotidien "
            "du même jour est passé avant lui",
        )
        self.assertTrue(self._rows(day, "daily"))
        self.assertTrue(self._rows(day, "monthly"))

    def test_monthly_then_daily_both_exist(self):
        """L'ordre inverse donne le même résultat."""
        day = fields.Date.today()
        self._make_done_picking(10.0)

        created_monthly = self.Snapshot._create_snapshot(day, snapshot_type="monthly")
        created_daily = self.Snapshot._create_snapshot(day, snapshot_type="daily")

        self.assertGreaterEqual(created_monthly, 1)
        self.assertGreaterEqual(created_daily, 1)
        self.assertTrue(self._rows(day, "monthly"))
        self.assertTrue(self._rows(day, "daily"))

    def test_a_manual_statement_coexists_too(self):
        day = fields.Date.today()
        self._make_done_picking(10.0)

        self.Snapshot._create_snapshot(day, snapshot_type="monthly")
        created_manual = self.Snapshot._create_snapshot(day, snapshot_type="manual")

        self.assertGreaterEqual(created_manual, 1)
        self.assertTrue(self._rows(day, "manual"))

    # ── INV-150 : l'idempotence reste garantie, type par type ────────────

    def test_idempotent_within_one_type(self):
        day = fields.Date.today()
        self._make_done_picking(10.0)

        first = self.Snapshot._create_snapshot(day, snapshot_type="monthly")
        second = self.Snapshot._create_snapshot(day, snapshot_type="monthly")

        self.assertGreaterEqual(first, 1)
        self.assertEqual(
            second, 0, "deux exécutions mensuelles consécutives ne dupliquent rien"
        )

    # ── Le vrai doublon reste interdit ───────────────────────────────────

    def test_two_monthly_rows_on_the_same_key_are_still_refused(self):
        """Élargir la clé ne doit pas rouvrir la porte au doublon réel."""
        day = fields.Date.today()
        vals = {
            "date": day,
            "owner_id": self.owner.id,
            "location_id": self.location.id,
            "product_id": self.product.id,
            "qty": 5.0,
            "snapshot_type": "monthly",
        }
        with_snapshot_creation_capability(self.Snapshot).create(vals)

        with self.assertRaises(IntegrityError), mute_logger("odoo.sql_db"):
            with self.env.cr.savepoint():
                with_snapshot_creation_capability(self.Snapshot).create(dict(vals, qty=9.0))

    def test_nulls_not_distinct_is_preserved(self):
        """Deux lignes sans lot pour la même clé restent un doublon."""
        day = fields.Date.today()
        vals = {
            "date": day,
            "owner_id": self.owner.id,
            "location_id": self.location.id,
            "product_id": self.product.id,
            "lot_id": False,
            "qty": 1.0,
            "snapshot_type": "daily",
        }
        with_snapshot_creation_capability(self.Snapshot).create(vals)

        with self.assertRaises(IntegrityError), mute_logger("odoo.sql_db"):
            with self.env.cr.savepoint():
                with_snapshot_creation_capability(self.Snapshot).create(dict(vals, qty=2.0))

    # ── INV-151 : la purge reste bornée à son type ───────────────────────

    def test_pruning_spares_the_monthly_row_on_the_same_key(self):
        """C'est le cas que l'élargissement de la clé rend possible."""
        old = fields.Date.today() - timedelta(days=200)
        common = {
            "date": old,
            "owner_id": self.owner.id,
            "location_id": self.location.id,
            "product_id": self.product.id,
            "qty": 1.0,
        }
        with_snapshot_creation_capability(self.Snapshot).create(
            dict(common, snapshot_type="daily")
        )
        with_snapshot_creation_capability(self.Snapshot).create(
            dict(common, snapshot_type="monthly")
        )

        self.Snapshot._prune_daily_snapshots()

        self.assertFalse(self._rows(old, "daily"))
        self.assertTrue(
            self._rows(old, "monthly"),
            "la purge quotidienne ne touche jamais une ligne mensuelle, "
            "fût-elle sur la même clé",
        )

    # ── FLOW-102 : la porte de reprise guérit désormais ce cas ───────────

    def test_regeneration_now_cures_a_month_taken_by_the_daily_rows(self):
        day = fields.Date.today()
        self._make_done_picking(10.0)
        self.Snapshot._create_snapshot(day, snapshot_type="daily")
        self.assertFalse(
            self._rows(day, "monthly"), "prémisse : le mensuel n'existe pas encore"
        )

        created = self.Snapshot.action_wms_regenerate_monthly_snapshot(day)

        self.assertGreaterEqual(created, 1)
        self.assertTrue(self._rows(day, "monthly"))
        self.assertTrue(
            self._rows(day, "daily"), "et le relevé quotidien reste en place"
        )

    # ── Le cloisonnement par société n'est pas entamé ────────────────────

    def test_two_companies_stay_separated(self):
        day = fields.Date.today()
        other = self.env["res.company"].create({"name": "Snapshot Société B"})
        # Un emplacement sans société : un relevé ne cite que celui de sa société.
        shared = self.env["stock.location"].create(
            {"name": "Emplacement commun", "usage": "internal", "company_id": False}
        )
        vals = {
            "date": day,
            "owner_id": self.owner.id,
            "location_id": shared.id,
            "product_id": self.product.id,
            "qty": 1.0,
            "snapshot_type": "monthly",
        }
        first = with_snapshot_creation_capability(self.Snapshot).create(vals)
        second = with_snapshot_creation_capability(self.Snapshot).create(
            dict(vals, company_id=other.id)
        )

        self.assertNotEqual(first.company_id, second.company_id)
        self.assertEqual(len(self._rows(day, "monthly")), 2)

    def test_the_snapshot_screen_does_not_add_two_types_together(self):
        """L'écran des relevés pose un type par défaut.

        Conséquence directe d'INV-149 : depuis qu'une ligne mensuelle coexiste
        avec la ligne quotidienne du même jour, une vue sans filtre de type
        additionnerait deux fois le même stock. Or la liste porte un
        ``sum="Total Qty"`` et le pivot mesure ``qty``, sur un écran que
        ``wms_billing_stock_basis`` désigne comme preuve d'inventaire.

        Ce test garde le défaut contre un retrait silencieux ; il ne prétend
        pas que la facette soit verrouillée — elle reste levable d'un clic.
        """
        action = self.env.ref("wms_stock_snapshot.action_wms_stock_snapshot")
        context = action.context or "{}"
        if isinstance(context, str):
            context = ast.literal_eval(context)

        self.assertTrue(
            context.get("search_default_monthly"),
            "l'écran des relevés doit poser un type par défaut, sinon son "
            "total additionne le relevé mensuel et le relevé quotidien du "
            "même jour",
        )
        # Le filtre invoqué doit exister dans la vue de recherche, sinon le
        # défaut est silencieusement ignoré par le client web.
        search = self.env.ref("wms_stock_snapshot.view_wms_stock_snapshot_search")
        self.assertIn('name="monthly"', search.arch)

    def test_the_wizard_screen_does_not_add_two_types_together_either(self):
        """L'assistant de relevé manuel pose un type sur l'écran qu'il ouvre.

        L'assistant ne passe pas par l'action déclarée : il construit la
        sienne, sur la même liste (``sum="Total Qty"``) et le même pivot.
        Poser le défaut sur l'action fenêtre seule laissait donc ce chemin
        ouvert — et c'est le chemin le plus exposé, puisque l'assistant vient
        précisément d'ajouter une troisième ligne sur la clé du jour.
        """
        day = fields.Date.today()
        # Du stock réel : l'assistant calcule depuis les mouvements et refuse
        # d'ouvrir quoi que ce soit s'il n'a rien créé.
        self._make_done_picking(10.0)
        self.Snapshot._create_snapshot(day, snapshot_type="daily")
        wizard = self.env["wms.snapshot.wizard"].create({"date": day})
        action = wizard.action_create_snapshot()

        context = action.get("context") or {}
        posed = [key for key in context if key.startswith("search_default_")
                 and key != "search_default_date"]
        self.assertTrue(
            posed,
            "l'écran ouvert par l'assistant doit poser un type par défaut, "
            "sinon son total additionne les relevés mensuel, quotidien et "
            "manuel de la même date",
        )
        # Un search_default_ visant un filtre absent est ignoré en silence par
        # le client web : le défaut doit exister dans la vue de recherche.
        search = self.env.ref("wms_stock_snapshot.view_wms_stock_snapshot_search")
        for key in posed:
            self.assertIn('name="%s"' % key[len("search_default_"):], search.arch)


@tagged("at_install", "-post_install")
class TestWmsSnapshotCreationIsGuarded(SnapshotFixtureMixin, TransactionCase):
    """La troisième direction du verrou : on ne fabrique pas une preuve à la main.

    `write()` et `unlink()` étaient gardés ; `create()` ne l'était par rien, et
    le défaut de `snapshot_type` est précisément le type figé. Le chemin le plus
    court produisait donc la pièce la plus protégée (INV-156).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()

    def _vals(self, **overrides):
        vals = {
            "date": fields.Date.today(),
            "owner_id": self.owner.id,
            "location_id": self.location.id,
            "product_id": self.product.id,
            "qty": 3.0,
        }
        vals.update(overrides)
        return vals

    def test_a_direct_monthly_creation_is_refused(self):
        with self.assertRaises(UserError):
            self.Snapshot.create(self._vals(snapshot_type="monthly"))
        self.assertFalse(
            self.Snapshot.search([("date", "=", fields.Date.today())]),
            "aucune ligne n'a été écrite",
        )

    def test_a_creation_without_an_explicit_type_is_refused(self):
        """Le défaut est `monthly` : c'est le cas le plus facile à manquer."""
        with self.assertRaises(UserError):
            self.Snapshot.create(self._vals())

    def test_a_direct_monthly_creation_is_refused_in_superuser_mode(self):
        """Le cas des tâches planifiées : elles tournent en superutilisateur.

        Le harnais de test tourne déjà sous le superutilisateur, si bien qu'un
        `.sudo()` y serait sans effet et que ce test serait le jumeau du
        précédent. Il est nommé pour ce qu'il prouve : la garde tient en mode
        superutilisateur, là où ni une ACL ni une règle d'enregistrement ne
        s'appliquent.
        """
        self.assertTrue(self.env.su, "le harnais tourne bien en superutilisateur")
        with self.assertRaises(UserError):
            self.Snapshot.create(self._vals(snapshot_type="monthly"))

    def test_a_direct_monthly_creation_is_refused_for_a_stock_manager(self):
        """Et le cas qui manquait : un utilisateur réel, non superutilisateur."""
        manager = self.env["res.users"].create(
            {
                "name": "Gestionnaire de stock",
                "login": "wms_guard_manager",
                "group_ids": [(4, self.env.ref("stock.group_stock_manager").id)],
            }
        )
        as_manager = self.Snapshot.with_user(manager)
        self.assertFalse(as_manager.env.su, "cet utilisateur n'est pas superutilisateur")
        with self.assertRaises(UserError) as refus:
            as_manager.create(self._vals(snapshot_type="monthly"))
        # `AccessError` hérite de `UserError` : sans le message, ce test serait
        # satisfait par un refus d'ACL et ne prouverait pas la garde.
        self.assertIn("ne se saisit pas", str(refus.exception))
        self.assertFalse(
            self.Snapshot.search([("date", "=", fields.Date.today())]),
            "aucune ligne n'a été écrite",
        )

    def test_the_monthly_entry_point_is_closed_to_a_plain_user(self):
        """La porte par laquelle le serveur fabrique légitimement (M-1).

        Elle détient la capacité ; sans contrôle de groupe, elle rendait la
        garde de `create()` sans objet pour quiconque pouvait l'appeler.
        """
        plain = self.env["res.users"].create(
            {
                "name": "Magasinier",
                "login": "wms_guard_plain",
                "group_ids": [(4, self.env.ref("stock.group_stock_user").id)],
            }
        )
        with self.assertRaises(AccessError) as refus:
            self.Snapshot.with_user(plain).action_run_monthly_snapshot()
        # L'ACL du modèle lèverait le même type depuis `create()` : seul le
        # message atteste que c'est bien la garde de la porte qui a refusé.
        self.assertIn("déclencher le relevé mensuel", str(refus.exception))

    def test_the_capability_is_not_reachable_by_hand(self):
        """Poser la clé dans le contexte à la main ne déverrouille rien."""
        with self.assertRaises(UserError):
            self.Snapshot.with_context(
                _wms_snapshot_creation_capability=True
            ).create(self._vals(snapshot_type="monthly"))

    def test_a_daily_creation_is_still_allowed(self):
        """La garde ne déborde pas : seules les pièces figées sont protégées."""
        row = self.Snapshot.create(self._vals(snapshot_type="daily"))
        self.assertTrue(row.exists())

    def test_a_batch_is_refused_whole_when_one_row_is_frozen(self):
        """Une garde qui ne lit que le premier dictionnaire laisse passer le reste."""
        with self.assertRaises(UserError):
            self.Snapshot.create(
                [
                    self._vals(snapshot_type="daily"),
                    self._vals(snapshot_type="monthly"),
                ]
            )
        self.assertFalse(
            self.Snapshot.search([("date", "=", fields.Date.today())]),
            "le lot entier est refusé, pas seulement la ligne fautive",
        )

    def test_the_capability_lets_the_server_path_create(self):
        row = with_snapshot_creation_capability(self.Snapshot).create(
            self._vals(snapshot_type="monthly")
        )
        self.assertTrue(row.exists())
        self.assertEqual(row.snapshot_type, "monthly")

    def test_create_snapshot_still_produces_monthly_rows(self):
        """Le chemin serveur pose la capacité lui-même."""
        self._make_done_picking(10.0)
        created = self.Snapshot._create_snapshot(
            fields.Date.today(), snapshot_type="monthly"
        )
        self.assertGreaterEqual(created, 1)

    def test_the_monthly_cron_still_takes_its_snapshot(self):
        """Le mode de panne à prouver absent : un mois sans relevé, donc sans facture.

        On appelle la tâche planifiée elle-même, pas `_create_snapshot` : c'est
        l'écart entre les deux qui produirait la panne silencieuse.
        """
        # La preuve doit vivre dans le mois que le relevé date — le mois
        # révolu. La placer « aujourd'hui » rendrait un relevé légitimement
        # vide, et ce test mesurerait alors l'inverse de ce qu'il annonce.
        mois_revolu = fields.Date.today().replace(day=1) - timedelta(days=5)
        with freeze_time(mois_revolu):
            self._make_done_picking(10.0)
        self.Snapshot.action_run_monthly_snapshot()
        self.assertTrue(
            self.Snapshot.search([("snapshot_type", "=", "monthly")]),
            "la tâche planifiée mensuelle a bien produit son relevé",
        )


@tagged("at_install", "-post_install")
class TestWmsSnapshotRegenerationNeverLosesEvidence(
    SnapshotFixtureMixin, TransactionCase
):
    """Une reprise supprime puis recrée. Si elle ne recrée rien, elle ne valide pas.

    Avant ce correctif, la transaction validait avec le relevé disparu et la
    seule trace était un avertissement au journal (INV-157).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()

    def _frozen_row(self, day, **overrides):
        vals = {
            "date": day,
            "owner_id": self.owner.id,
            "location_id": self.location.id,
            "product_id": self.product.id,
            "qty": 3.0,
            "snapshot_type": "monthly",
        }
        vals.update(overrides)
        return with_snapshot_creation_capability(self.Snapshot).create(vals)

    @mute_logger("odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot")
    def test_a_regeneration_that_recreates_nothing_refuses_to_commit(self):
        """Une date sans mouvement : la source ne produit plus rien."""
        barren = fields.Date.today() - timedelta(days=3650)
        self._frozen_row(barren)

        with self.assertRaises(UserError):
            self.Snapshot.action_wms_regenerate_monthly_snapshot(barren)

    @mute_logger("odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot")
    def test_the_evidence_is_still_there_after_the_refusal(self):
        barren = fields.Date.today() - timedelta(days=3650)
        self._frozen_row(barren)
        self.env.flush_all()

        with self.assertRaises(UserError):
            self.Snapshot.action_wms_regenerate_monthly_snapshot(barren)
        self.env.invalidate_all()

        self.assertTrue(
            self.Snapshot.search(
                [("date", "=", barren), ("snapshot_type", "=", "monthly")]
            ),
            "le relevé supprimé est revenu avec le rollback",
        )

    @mute_logger("odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot")
    def test_a_regeneration_on_a_date_without_any_snapshot_does_not_raise(self):
        """`removed = 0` : rien n'a été détruit, il n'y a rien à refuser."""
        barren = fields.Date.today() - timedelta(days=3650)
        created = self.Snapshot.action_wms_regenerate_monthly_snapshot(barren)
        self.assertEqual(created, 0)

    def _spare_location(self):
        return self.env["stock.location"].create(
            {
                "name": "REPRISE-BIS",
                "usage": "internal",
                "location_id": self.location.location_id.id or False,
            }
        )

    @mute_logger("odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot")
    def test_a_regeneration_that_recreates_fewer_lines_is_refused(self):
        """INV-157 : « au moins autant de lignes qu'avant », pas « au moins une ».

        Deux lignes figées, dont une sans contrepartie dans l'historique : la
        reprise en recrée moins qu'elle n'en a supprimé, et cela ne doit pas
        valider.
        """
        day = fields.Date.today()
        self._make_done_picking(10.0)
        self._frozen_row(day)
        self._frozen_row(day, location_id=self._spare_location().id, qty=7.0)

        with self.assertRaises(UserError) as refus:
            self.Snapshot.action_wms_regenerate_monthly_snapshot(day)
        self.assertIn("L'opération entière est annulée", str(refus.exception))

    @mute_logger("odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot")
    def test_the_refusal_names_the_whole_operation_not_just_one_date(self):
        """L'action serveur boucle sur plusieurs dates dans une seule transaction.

        Le message doit dire que les autres dates sont annulées aussi, sans quoi
        le gestionnaire croira avoir repris celles qui ont précédé.
        """
        barren = fields.Date.today() - timedelta(days=3650)
        self._frozen_row(barren)
        with self.assertRaises(UserError) as refus:
            self.Snapshot.action_wms_regenerate_monthly_snapshot(barren)
        message = str(refus.exception)
        self.assertIn("y compris les autres dates de la sélection", message)

    @mute_logger("odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot")
    def test_a_client_losing_its_evidence_is_refused_even_when_the_total_grows(self):
        """Le cas que la comparaison des totaux laissait passer.

        Un client perd toutes ses lignes pendant qu'un autre en gagne
        davantage : le total augmente, et la facturation du premier partirait
        à zéro sans que rien ne le signale.
        """
        day = fields.Date.today()
        # Deux clients ont du stock réel ; un troisième n'en a plus.
        second = self.env["res.partner"].create({"name": "Client entrant"})
        evince = self.env["res.partner"].create({"name": "Client évincé"})
        self._make_done_picking(10.0)
        self._make_done_picking(4.0, owner=second)
        # Avant : une ligne pour le premier client, une pour l'évincé — deux.
        # Après : une pour le premier, une pour l'entrant — deux aussi.
        self._frozen_row(day)
        self._frozen_row(day, owner_id=evince.id, qty=5.0)

        with self.assertRaises(UserError) as refus:
            self.Snapshot.action_wms_regenerate_monthly_snapshot(day)
        message = str(refus.exception)
        self.assertIn("client(s) avec moins de lignes", message)
        # Le total ne diminue pas : l'ancienne comparaison globale ne levait
        # pas ici. C'est ce que ce test éprouve, et rien d'autre.
        self.assertIn("2 supprimée(s), 2 recréée(s)", message)

    @mute_logger("odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot")
    def test_an_explicit_acceptance_allows_a_shorter_snapshot(self):
        """La sortie de la remise à zéro légitime — explicite, jamais silencieuse."""
        day = fields.Date.today()
        self._make_done_picking(10.0)
        self._frozen_row(day)
        self._frozen_row(day, location_id=self._spare_location().id, qty=7.0)

        created = self.Snapshot.action_wms_regenerate_monthly_snapshot(
            day, accept_fewer_lines=True
        )
        self.assertGreaterEqual(created, 1)

    @mute_logger("odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot")
    def test_a_normal_regeneration_still_replaces_the_rows(self):
        day = fields.Date.today()
        self._make_done_picking(10.0)
        self._frozen_row(day, qty=99.0)

        created = self.Snapshot.action_wms_regenerate_monthly_snapshot(day)

        self.assertGreaterEqual(created, 1)
        rebuilt = self.Snapshot.search(
            [("date", "=", day), ("snapshot_type", "=", "monthly")]
        )
        self.assertTrue(rebuilt)
        self.assertNotIn(99.0, rebuilt.mapped("qty"))


class TestWmsSnapshotCompanyIsolation(TransactionCase):
    """Le relevé était le seul modèle `wms_*` de son espèce sans règle d'enregistrement.

    Une règle ne lève pas : elle lit moins. C'est le mode de panne propre à cette
    couche, et c'est pourquoi les trois voies de lecture sont vérifiées une par
    une, l'agrégat compris (INV-158).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Snapshot = cls.env["wms.stock.snapshot"]
        cls.company_a = cls.env["res.company"].create({"name": "Snapshot Isolation A"})
        cls.company_b = cls.env["res.company"].create({"name": "Snapshot Isolation B"})
        cls.owner = cls.env["res.partner"].create({"name": "Client isolation"})
        cls.product = cls.env["product.product"].create(
            {"name": "Article isolation", "type": "consu"}
        )
        cls.location_a = cls.env["stock.location"].create(
            {
                "name": "ISO-A",
                "usage": "internal",
                "company_id": cls.company_a.id,
            }
        )
        cls.location_b = cls.env["stock.location"].create(
            {
                "name": "ISO-B",
                "usage": "internal",
                "company_id": cls.company_b.id,
            }
        )
        cls.row_a = cls._daily_row(cls.company_a, cls.location_a, 11.0)
        cls.row_b = cls._daily_row(cls.company_b, cls.location_b, 22.0)
        cls.user_a = cls.env["res.users"].create(
            {
                "name": "Magasinier société A",
                "login": "wms_iso_a",
                "company_id": cls.company_a.id,
                "company_ids": [(6, 0, [cls.company_a.id])],
                "group_ids": [(4, cls.env.ref("stock.group_stock_user").id)],
            }
        )
        cls.user_ab = cls.env["res.users"].create(
            {
                "name": "Magasinier deux sociétés",
                "login": "wms_iso_ab",
                "company_id": cls.company_a.id,
                "company_ids": [(6, 0, [cls.company_a.id, cls.company_b.id])],
                "group_ids": [(4, cls.env.ref("stock.group_stock_user").id)],
            }
        )

    @classmethod
    def _daily_row(cls, company, location, qty):
        """Type `daily` à dessein : la règle d'isolation ignore le type."""
        return cls.env["wms.stock.snapshot"].create(
            {
                "date": fields.Date.today(),
                "owner_id": cls.owner.id,
                "location_id": location.id,
                "product_id": cls.product.id,
                "qty": qty,
                "snapshot_type": "daily",
                "company_id": company.id,
            }
        )

    def _as_a(self):
        return self.Snapshot.with_user(self.user_a).with_company(self.company_a)

    def test_search_does_not_return_another_company_rows(self):
        visible = self._as_a().search([])
        self.assertIn(self.row_a, visible)
        self.assertNotIn(self.row_b, visible)

    def test_reading_another_company_row_is_refused(self):
        with self.assertRaises(AccessError):
            self._as_a().browse(self.row_b.id).read(["qty"])

    def test_a_row_cites_only_a_location_of_its_company(self):
        """Un relevé de A ne compte pas un emplacement de B, même écrit par le
        serveur."""
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self._daily_row(self.company_a, self.location_b, 5.0)
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self.row_a.write({"location_id": self.location_b.id})
        self.assertEqual(self.row_a.location_id, self.location_a)

    def test_read_group_does_not_leak_another_company(self):
        """Un agrégat est la fuite la plus discrète : la somme dirait tout."""
        groups = self._as_a()._read_group(
            [], groupby=["owner_id"], aggregates=["qty:sum"]
        )
        total = sum(aggregate for _owner, aggregate in groups)
        self.assertEqual(total, 11.0, "la quantité de la société B n'entre pas")

    def test_a_multi_company_user_sees_both_enabled_companies(self):
        """`company_ids` désigne les sociétés **activées**, pas la seule courante.

        Sans sélecteur explicite, l'ensemble activé est celui des sociétés
        autorisées de l'utilisateur : la règle ne l'enferme donc pas dans sa
        société courante.
        """
        visible = self.Snapshot.with_user(self.user_ab).search([])
        self.assertIn(self.row_a, visible)
        self.assertIn(self.row_b, visible)

    def test_narrowing_the_enabled_companies_narrows_what_is_read(self):
        """Le corollaire, et il est voulu : le sélecteur de société filtre aussi.

        Le sélecteur pose ``allowed_company_ids``. Odoo 20 ``with_company``
        ne fait que placer la société en tête des sociétés activées, sans
        retirer les autres : il ne restreint plus rien.
        """
        visible = (
            self.Snapshot.with_user(self.user_ab)
            .with_context(allowed_company_ids=[self.company_a.id])
            .search([])
        )
        self.assertIn(self.row_a, visible)
        self.assertNotIn(self.row_b, visible)
