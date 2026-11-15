# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""The upgrade replaces the old index and fills the new stored key."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from odoo import SUPERUSER_ID, api
from odoo.tests.common import tagged

from psycopg2.errors import SerializationFailure

from .common import ReceptionListingCase, make_csv

_MIGRATIONS = Path(__file__).parents[1] / "migrations" / "20.0.2.4.0"


def _migration(step):
    path = _MIGRATIONS / f"{step}-migrate.py"
    spec = importlib.util.spec_from_file_location(
        f"wms_reception_listing_duplicate_{step}_migrate", path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate


@tagged("post_install", "-at_install")
class TestDuplicateKeyMigration(ReceptionListingCase):
    def _lock_one_duplicate_key(self, env, owner_id, pallet_key):
        """Exercise the confirmation lock path without persistent fixtures."""
        model = env["wms.reception.listing.line"]
        identity = SimpleNamespace(id=owner_id)
        line = SimpleNamespace(
            company_id=identity,
            owner_id=identity,
            product_id=identity,
            duplicate_lot_key="lot",
            duplicate_client_ref_key="client",
            duplicate_pallet_ref_key=pallet_key,
        )

        class Lines:
            def __init__(self):
                self.env = env

            def __iter__(self):
                return iter((line,))

            def _fence_duplicate_owners(self, owner_ids):
                model._fence_duplicate_owners(owner_ids)

        type(model)._lock_duplicate_keys(Lines())

    def test_owner_fence_rejects_stale_second_transaction(self):
        """Both referenced and unreferenced keys need a fresh snapshot."""
        owner_id = self.env.ref("base.main_partner").id
        for pallet_key in ("", "pal-1"):
            with self.subTest(pallet_key=pallet_key):
                with self.registry.cursor() as first_cr, self.registry.cursor() as second_cr:
                    first_env = api.Environment(first_cr, SUPERUSER_ID, {})
                    second_env = api.Environment(second_cr, SUPERUSER_ID, {})
                    # Both cursors take a REPEATABLE READ snapshot before writing.
                    for cr in (first_cr, second_cr):
                        cr.execute("SELECT xmin FROM res_partner WHERE id = %s", [owner_id])
                    stale_version = second_cr.fetchone()[0]
                    self._lock_one_duplicate_key(first_env, owner_id, pallet_key)
                    # Commit the first real transaction so the second can
                    # observe PostgreSQL's serialization rule.
                    first_cr.commit()
                    with self.assertRaises(SerializationFailure):
                        self._lock_one_duplicate_key(second_env, owner_id, pallet_key)
                    second_cr.rollback()
                    second_cr.execute(
                        "SELECT xmin FROM res_partner WHERE id = %s", [owner_id]
                    )
                    self.assertNotEqual(second_cr.fetchone()[0], stale_version)

    def test_pre_migrate_drops_old_index_even_without_orm_comment(self):
        index = "wms_reception_listing_line_imported_duplicate_uniq"
        self.env.cr.execute("DROP INDEX wms_reception_listing_line_imported_duplicate_uniq")
        self.env.cr.execute(
            "CREATE UNIQUE INDEX wms_reception_listing_line_imported_duplicate_uniq "
            "ON wms_reception_listing_line "
            "(company_id, owner_id, product_id, duplicate_lot_key, "
            "duplicate_client_ref_key) WHERE state = 'imported'"
        )
        pre_migrate = _migration("pre")
        pre_migrate(self.env.cr, "20.0.2.3.2")
        pre_migrate(self.env.cr, "20.0.2.3.2")
        self.env.cr.execute(
            "SELECT count(*) FROM pg_indexes WHERE indexname = %s", [index]
        )
        self.assertEqual(self.env.cr.fetchone()[0], 0)

    def test_post_migrate_backfills_existing_normalized_references(self):
        header = ["client_ref", "product_ref", "quantity", "lot", "pallet_ref"]
        listing = self._import(make_csv([
            header,
            ["ARRIVAL-MIG", "PA-001", 10, "LOT-MIG", " PaL-MiG "],
            ["ARRIVAL-MIG", "PA-001", 10, "LOT-MIG", ""],
        ]), "migration.csv")
        listing.action_confirm()
        lines = listing.line_ids.sorted("sequence")
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE wms_reception_listing_line "
            "SET duplicate_pallet_ref_key = NULL WHERE id IN %s",
            [tuple(lines.ids)],
        )
        self.env["wms.reception.listing.line"].invalidate_model(
            ["duplicate_pallet_ref_key"]
        )
        post_migrate = _migration("post")
        post_migrate(self.env.cr, "20.0.2.3.2")
        post_migrate(self.env.cr, "20.0.2.3.2")
        self.assertEqual(
            lines.mapped("duplicate_pallet_ref_key"), ["pal-mig", ""]
        )
        self.assertEqual(set(lines.mapped("state")), {"imported"})
