# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
#
# TASK-072 note on domain vocabulary: TestWmsPackageLabelPrintOrder and
# TestWmsPackageLabelNoLocation below exercise stock.package identity only --
# they never create or assert against wms.pallet, so they touch none of the
# Pallet reference data (Référentiel palette) itself, only the stock.package
# each Palette wraps. They also never exercise the Location proposal engine
# (moteur de proposition d'emplacement): depth and direction fixtures are
# written directly onto stock.location to simulate a destination that has
# already been decided, exactly as this task's own scope excludes recomputing
# or ranking that engine.

import json
from io import BytesIO
from unittest.mock import patch

from psycopg2.errors import SerializationFailure
from werkzeug.exceptions import InternalServerError

from odoo import SUPERUSER_ID, api
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Command
from odoo.tests.common import HttpCase, TransactionCase, tagged
from odoo.tools.safe_eval import safe_eval

from odoo.addons.web.controllers.report import ReportController
from odoo.addons.wms_package_label.controllers.report import WmsPackageLabelReportController


def _sanitary_vals(env, key):
    """Product values for the sanitary category wms_onssa_ma requires on every
    storable product, once that module is installed (post_install classes)."""
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env["wms.zone.category"].create(
        {"name": "TASK-079 sanitary %s" % key, "code": "TASK079-%s" % key}
    )
    return {"wms_zone_category_id": category.id}


_POST_INSTALL_TESTS = {
    # Tests that need a module installed after this one (a dependent): they run in
    # the post_install subclass of their class, and skip in the at_install one.
    "TestWmsPackageLabelPrintOrder": {
        "test_flow_067_sorts_by_reception_destination_before_putaway",
        "test_task_071_chambers_separate_positions_with_a_shared_parent",
        "test_task_071_direction_conflict_raises_validation_error",
    },
    "TestWmsLabelTemplateResolution": {"test_onssa_category_priority_below_client"},
    "TestWmsPackageLabelInstitutionalBlock": {
        "test_dlc_comes_from_the_pallet_never_from_stock_lot"
    },
}


class _InstallSplit:
    """Runs each test of ``_POST_INSTALL_TESTS`` in the post_install subclass of
    its class, and every other test in the at_install class, once each."""

    _post_install_run = False
    _split_key = None

    def setUp(self):
        super().setUp()
        key = self._split_key if self._post_install_run else type(self).__name__
        if (self._testMethodName in _POST_INSTALL_TESTS.get(key, ())) != self._post_install_run:
            self.skipTest(
                "déjà exécuté en at_install"
                if self._post_install_run
                else "rejoué en post_install"
            )


class TestWmsPackageLabel(TransactionCase):
    """Tests for wms_package_label.

    Test contract (TASK-024, numbering moved to qs_stock_pallet on 27/10):
    1. a package of a pallet type created without a name is numbered by the
       socle (GS1 SSCC), the module adding no numbering of its own.
    2. the barcode generator fields are gone from stock.package.
    3. grep check: no product.packaging / packaging_id / packaging_ids in module.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Package = cls.env["stock.package"]

    def test_pallet_is_numbered_by_the_socle(self):
        """TC-1: the pallet number is the socle's 18-digit SSCC."""
        self.env.company.qs_gs1_company_prefix = "6111234"
        pallet_type = self.env["stock.package.type"].create(
            {"name": "Pallet (label test)", "qs_is_pallet": True}
        )
        pkg = self.Package.create({"package_type_id": pallet_type.id})
        self.assertEqual(len(pkg.name), 18, pkg.name)
        self.assertTrue(pkg.name.startswith("06111234"), pkg.name)
        self.assertTrue(pkg.valid_sscc)

    def test_an_explicit_pallet_name_is_kept(self):
        """TC-1b: a pallet named by its creator (a reception's WMS pallet
        number) keeps that name; the SSCC only fills a missing one."""
        self.env.company.qs_gs1_company_prefix = "6111234"
        pallet_type = self.env["stock.package.type"].create(
            {"name": "Pallet (named)", "qs_is_pallet": True}
        )
        pkg = self.Package.create({"name": "PAL-000042", "package_type_id": pallet_type.id})
        self.assertEqual(pkg.name, "PAL-000042")

    def test_barcode_generator_is_gone(self):
        """TC-2: the package no longer carries the OCA generator fields."""
        for field in ("barcode_rule_id", "barcode_base"):
            self.assertNotIn(field, self.Package._fields)

    def test_no_product_packaging_reference(self):
        """TC-3: Static check — non-test source files must not reference the
        CE-19 removed product.packaging model or its relational fields.

        Scans models/, views/, report/, data/ and __manifest__.py only.
        Excludes the tests/ directory (the test itself contains those strings
        as documentation, which must not trigger a false positive).
        """
        import os
        import re

        module_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        # Only scan production source directories, not tests/
        scan_dirs = ["models", "views", "report", "data"]
        scan_roots = [os.path.join(module_dir, d) for d in scan_dirs]
        scan_roots.append(module_dir)  # for __manifest__.py

        # Pattern matches the forbidden CE-19 API in Python / XML source
        forbidden = re.compile(
            r"product\.packaging|['\"]packaging_id['\"]|['\"]packaging_ids['\"]",
            re.IGNORECASE,
        )
        violations = []
        for scan_root in scan_roots:
            if not os.path.exists(scan_root):
                continue
            # Walk only one level for module_dir itself to catch __manifest__.py
            if scan_root == module_dir:
                entries = [
                    os.path.join(module_dir, f)
                    for f in os.listdir(module_dir)
                    if f.endswith((".py", ".xml", ".csv"))
                ]
            else:
                entries = []
                for root, dirs, files in os.walk(scan_root):
                    dirs[:] = [d for d in dirs if d != "__pycache__"]
                    for fname in files:
                        if fname.endswith((".py", ".xml", ".csv")):
                            entries.append(os.path.join(root, fname))
            for fpath in entries:
                with open(fpath, encoding="utf-8", errors="replace") as fh:
                    for lineno, line in enumerate(fh, 1):
                        if forbidden.search(line):
                            violations.append(f"{fpath}:{lineno}: {line.rstrip()}")
        self.assertFalse(
            violations,
            "CE-19 hazard: forbidden packaging reference found in production sources:\n"
            + "\n".join(violations),
        )

    def test_single_print_action_unaffected_by_batch_wizard(self):
        """Regression: the plain per-package 'Pallet Label' report action
        keeps its own report binding on stock.package -- single-pallet
        printing does not require the new batch wizard (TASK-072 explicitly
        excludes it: 'unitary printing stays unchanged, no imposed wizard')."""
        report = self.env.ref("wms_package_label.action_report_package_pallet_label")
        self.assertEqual(report.model, "stock.package")
        self.assertEqual(report.binding_type, "report")
        self.assertTrue(report.binding_model_id)

    def test_only_pallet_label_serialization_reaches_odoo_retry(self):
        cause = SerializationFailure("stale pallet row")
        wrapped = InternalServerError()
        wrapped.__cause__ = cause
        controller = WmsPackageLabelReportController()
        other_report = json.dumps(["/report/pdf/stock.report_delivery/42", "qweb-pdf"])
        with patch.object(ReportController, "report_download", side_effect=wrapped):
            for report_type in (
                "qweb-pdf", "qweb-pdf-wkhtmltopdf", "qweb-pdf-paper-muncher",
            ):
                own_report = json.dumps([
                    "/report/pdf/wms_package_label.report_package_pallet_label/42",
                    report_type,
                ])
                with self.subTest(report_type=report_type):
                    with self.assertRaises(SerializationFailure):
                        controller.report_download(own_report)
            with self.assertRaises(InternalServerError):
                controller.report_download(other_report)


@tagged("post_install", "-at_install")
class TestPalletLabelReprintTrace(TransactionCase):
    """A PDF generation, not an action or HTML preview, records a print."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if "wms.pallet" not in cls.env:
            return
        cls.operator = cls.env["res.users"].create({
            "name": "Pallet label operator",
            "login": "pallet_label_reprint_operator",
            "group_ids": [Command.set([cls.env.ref("stock.group_stock_user").id])],
        })
        cls.owner = cls.env["res.partner"].create({"name": "Label client"})
        cls.product = cls.env["product.product"].create({
            "name": "Label article", "is_storable": True,
            **_sanitary_vals(cls.env, "REPRINT"),
        })
        cls.package = cls.env["stock.package"].create({"name": "PAL-REPRINT-01"})
        cls.pallet = cls.env["wms.pallet"].create({
            "name": cls.package.name,
            "owner_id": cls.owner.id,
            "product_id": cls.product.id,
            "carton_qty": 1,
            "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
            "package_id": cls.package.id,
        })
        cls.report = cls.env.ref("wms_package_label.action_report_package_pallet_label")
        cls.evidence_subtype = cls.env.ref(
            "wms_package_label.mt_pallet_label_print_audit"
        )

    def setUp(self):
        super().setUp()
        if "wms.pallet" not in self.env:
            self.skipTest("wms_pallet is an optional dependent module")

    def _print_pdf(self, package_ids=None):
        report = self.report.with_user(self.operator).with_context(
            force_report_rendering=True
        )
        ids = package_ids or self.package.ids
        streams = {tuple(ids): {"stream": BytesIO(b"%PDF-1.4 test"), "attachment": None}}
        with patch.object(type(report), "_pre_render_qweb_pdf", return_value=(streams, "pdf")):
            return report._render_qweb_pdf(self.report.report_name, ids)

    def _print_messages(self):
        return self.env["mail.message"].search([
            ("model", "=", "wms.pallet"),
            ("res_id", "=", self.pallet.id),
            ("subtype_id", "=", self.evidence_subtype.id),
        ], order="id")

    def test_ordinary_note_cannot_qualify_as_first_print(self):
        self.pallet.with_user(self.operator).message_post(
            body="ordinary note", subject="Pallet Label PDF",
            subtype_xmlid="mail.mt_note",
        )
        self._print_pdf()
        evidence = self._print_messages()
        self.assertEqual(len(evidence), 1)
        self.assertIn("first printed", evidence.body)

    def test_stock_user_cannot_forge_or_mutate_evidence(self):
        self.assertTrue(self.pallet.with_user(self.operator).has_access("write"))
        Message = self.env["mail.message"].with_user(self.operator)
        vals = {
            "model": "wms.pallet", "res_id": self.pallet.id,
            "body": "forged print", "subtype_id": self.evidence_subtype.id,
        }
        with self.assertRaisesRegex(AccessError, "Pallet label print evidence"):
            Message.create(vals)
        with self.assertRaisesRegex(AccessError, "Pallet label print evidence"):
            Message.with_context(default_subtype_id=self.evidence_subtype.id).create({
                "model": "wms.pallet", "res_id": self.pallet.id,
                "body": "forged default print",
            })
        with self.assertRaisesRegex(AccessError, "Pallet label print evidence"):
            Message.with_context(wms_package_label_print_token=True).create(vals)
        with self.assertRaisesRegex(AccessError, "Pallet label print evidence"):
            self.pallet.with_user(self.operator).message_post(
                body="forged subtype",
                subtype_xmlid="wms_package_label.mt_pallet_label_print_audit",
            )

        ordinary = self.pallet.with_user(self.operator).message_post(
            body="ordinary note", subtype_xmlid="mail.mt_note"
        )
        with self.assertRaisesRegex(AccessError, "Pallet label print evidence"):
            ordinary.write({"subtype_id": self.evidence_subtype.id})

        self._print_pdf()
        evidence = self._print_messages()
        for values in (
            {"subject": "changed"}, {"body": "changed"},
            {"author_id": self.owner.id}, {"date": "2026-01-01 00:00:00"},
        ):
            with self.subTest(values=values):
                with self.assertRaisesRegex(AccessError, "Pallet label print evidence"):
                    evidence.with_user(self.operator).write(values)
        # /mail/message/update_content passes a sudoed message to mail.thread.
        with self.assertRaisesRegex(AccessError, "Pallet label print evidence"):
            evidence.sudo().write({"body": "HTTP edit"})
        with self.assertRaisesRegex(AccessError, "Pallet label print evidence"):
            evidence.with_user(self.operator).unlink()
        self.assertTrue(evidence.exists())

        # mail.thread deletes a pallet's messages through sudo before unlinking.
        self.pallet.unlink()
        self.assertFalse(evidence.exists())

    def test_two_pdf_prints_leave_one_reprint_with_actor_and_time(self):
        self.report.with_user(self.operator).report_action(self.package)
        self.assertFalse(self._print_messages())
        html, kind = self.report.with_user(self.operator)._render_qweb_html(
            self.report.report_name, self.package.ids
        )
        self.assertTrue(html)
        self.assertEqual(kind, "html")
        self.assertFalse(self._print_messages())

        first_pdf, kind = self._print_pdf()
        self.assertEqual((first_pdf, kind), (b"%PDF-1.4 test", "pdf"))
        initial = self._print_messages()
        self.assertEqual(len(initial), 1)
        self.assertIn("first printed", initial.body)
        self.assertNotIn("reprinted", initial.body)

        self._print_pdf()
        messages = self._print_messages()
        self.assertEqual(len(messages), 2)
        reprint = messages - initial
        self.assertEqual(len(reprint), 1)
        self.assertIn("reprinted", reprint.body)
        self.assertEqual(reprint.author_id, self.operator.partner_id)
        self.assertTrue(reprint.date)

    def test_failed_pdf_does_not_create_print_evidence(self):
        report = self.report.with_user(self.operator).with_context(
            force_report_rendering=True
        )
        with patch.object(
            type(report), "_pre_render_qweb_pdf",
            side_effect=UserError("render failed"),
        ):
            with self.assertRaises(UserError):
                report._render_qweb_pdf(self.report.report_name, self.package.ids)
        self.assertFalse(self._print_messages())

    def test_batch_print_records_each_pallet_separately(self):
        package = self.env["stock.package"].create({"name": "PAL-REPRINT-02"})
        pallet = self.env["wms.pallet"].create({
            "name": package.name,
            "owner_id": self.owner.id,
            "product_id": self.product.id,
            "carton_qty": 1,
            "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
            "package_id": package.id,
        })
        packages = self.package | package
        action = packages.with_user(self.operator)._wms_action_print_labels()
        self.assertEqual(action["report_name"], self.report.report_name)
        ids = action["context"]["active_ids"]
        for _ in range(2):
            self._print_pdf(ids)
        for current in (self.pallet, pallet):
            messages = self.env["mail.message"].search([
                ("model", "=", "wms.pallet"),
                ("res_id", "=", current.id),
                ("subtype_id", "=", self.evidence_subtype.id),
            ], order="id")
            self.assertEqual(len(messages), 2)
            self.assertIn("first printed", messages[0].body)
            self.assertIn("reprinted", messages[1].body)

    def test_stale_transaction_retries_as_reprint(self):
        # Two independent committed transactions are necessary here: the
        # TransactionCase fixture itself is invisible to another cursor.
        with self.registry.cursor() as fixture_cr:
            fixture_env = api.Environment(fixture_cr, SUPERUSER_ID, {})
            owner = fixture_env["res.partner"].create({"name": "TX label client"})
            product = fixture_env["product.product"].create({
                "name": "TX label article", "is_storable": True,
                **_sanitary_vals(fixture_env, "TX"),
            })
            package = fixture_env["stock.package"].create({
                "name": "PAL-TX-REPRINT",
            })
            pallet = fixture_env["wms.pallet"].create({
                "name": package.name,
                "owner_id": owner.id,
                "product_id": product.id,
                "carton_qty": 1,
                "dimension_id": fixture_env.ref("wms_pallet.pallet_dimension_euro").id,
                "package_id": package.id,
            })
            owner_id, product_id = owner.id, product.id
            package_id, pallet_id = package.id, pallet.id
            category_id = (
                product.wms_zone_category_id.id
                if "wms_zone_category_id" in product._fields else False
            )
            fixture_cr.commit()

        def fake_pdf(*_args, **_kwargs):
            return {
                (package_id,): {
                    "stream": BytesIO(b"%PDF-1.4 tx"), "attachment": None,
                },
            }, "pdf"

        try:
            with self.registry.cursor() as first_cr, self.registry.cursor() as stale_cr:
                first_env = api.Environment(first_cr, SUPERUSER_ID, {})
                stale_env = api.Environment(stale_cr, SUPERUSER_ID, {})
                # The second request's snapshot predates the first print.
                stale_cr.execute("SELECT id FROM wms_pallet WHERE id = %s", [pallet_id])
                report_id = "wms_package_label.action_report_package_pallet_label"
                with patch.object(
                    type(first_env["ir.actions.report"]),
                    "_pre_render_qweb_pdf", side_effect=fake_pdf,
                ):
                    first_env.ref(report_id).with_context(
                        force_report_rendering=True
                    )._render_qweb_pdf(
                        "wms_package_label.report_package_pallet_label", [package_id]
                    )
                    first_cr.commit()
                    with self.assertRaises(SerializationFailure):
                        stale_env.ref(report_id).with_context(
                            force_report_rendering=True
                        )._render_qweb_pdf(
                            "wms_package_label.report_package_pallet_label", [package_id]
                        )
                stale_cr.rollback()

            with self.registry.cursor() as retry_cr:
                retry_env = api.Environment(retry_cr, SUPERUSER_ID, {})
                with patch.object(
                    type(retry_env["ir.actions.report"]),
                    "_pre_render_qweb_pdf", side_effect=fake_pdf,
                ):
                    retry_env.ref(report_id).with_context(
                        force_report_rendering=True
                    )._render_qweb_pdf(
                        "wms_package_label.report_package_pallet_label", [package_id]
                    )
                retry_cr.commit()

            with self.registry.cursor() as verify_cr:
                verify_env = api.Environment(verify_cr, SUPERUSER_ID, {})
                messages = verify_env["mail.message"].search([
                    ("model", "=", "wms.pallet"),
                    ("res_id", "=", pallet_id),
                    ("subtype_id", "=", verify_env.ref(
                        "wms_package_label.mt_pallet_label_print_audit"
                    ).id),
                ], order="id")
                self.assertEqual(len(messages), 2)
                self.assertIn("first printed", messages[0].body)
                self.assertIn("reprinted", messages[1].body)
        finally:
            # These rows were committed solely to exercise two real snapshots.
            with self.registry.cursor() as cleanup_cr:
                cleanup_env = api.Environment(cleanup_cr, SUPERUSER_ID, {})
                cleanup_env["mail.message"].search([
                    ("model", "=", "wms.pallet"),
                    ("res_id", "=", pallet_id),
                ]).unlink()
                cleanup_env["wms.pallet"].browse(pallet_id).unlink()
                cleanup_env["stock.package"].browse(package_id).unlink()
                cleanup_env["product.product"].browse(product_id).unlink()
                cleanup_env["res.partner"].browse(owner_id).unlink()
                if category_id:
                    cleanup_env["wms.zone.category"].browse(category_id).unlink()
                cleanup_cr.commit()


@tagged("post_install", "-at_install")
class TestPalletLabelReportDownload(HttpCase):
    """The browser's normal download route must persist the print note."""

    def test_report_download_writes_print_note(self):
        if "wms.pallet" not in self.env:
            self.skipTest("wms_pallet is an optional dependent module")
        owner = self.env["res.partner"].create({"name": "HTTP label client"})
        product = self.env["product.product"].create({
            "name": "HTTP label article", "is_storable": True,
            **_sanitary_vals(self.env, "HTTP"),
        })
        package = self.env["stock.package"].create({"name": "PAL-HTTP-REPRINT"})
        pallet = self.env["wms.pallet"].create({
            "name": package.name,
            "owner_id": owner.id,
            "product_id": product.id,
            "carton_qty": 1,
            "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
            "package_id": package.id,
        })
        report = self.env.ref("wms_package_label.action_report_package_pallet_label")
        self.authenticate("admin", "admin")

        def fake_pdf(*_args, **_kwargs):
            return {
                (package.id,): {
                    "stream": BytesIO(b"%PDF-1.4 route"), "attachment": None,
                },
            }, "pdf"

        with patch.object(type(report), "_pre_render_qweb_pdf", side_effect=fake_pdf):
            response = self.url_open("/report/download", data={
                "data": json.dumps([
                    f"/report/pdf/{report.report_name}/{package.id}", "qweb-pdf",
                ]),
                "csrf_token": self.csrf_token(),
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"%PDF-1.4 route")
        messages = self.env["mail.message"].search([
            ("model", "=", "wms.pallet"),
            ("res_id", "=", pallet.id),
            ("subtype_id", "=", self.env.ref(
                "wms_package_label.mt_pallet_label_print_audit"
            ).id),
        ])
        self.assertEqual(len(messages), 1)
        self.assertIn("first printed", messages.body)


# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
@tagged("at_install", "-post_install")
class TestWmsPackageLabelPrintOrder(_InstallSplit, TransactionCase):
    """FLOW-067 (INV-101, UAT-25) -- the batch pallet label print order
    follows the declared racking direction, defaulting to wall-to-corridor
    (TASK-072, G-15).

    Neither depth-position source named by decision 18
    (`wms_depth_position` from wms_warehouse_plan, `posy` from
    stock_location_position) is a manifest dependency of wms_package_label,
    and neither module is installed under the isolated
    wms_package_label-only run these tests are meant to pass
    under -- so neither field exists on stock.location's registry class
    here. These tests therefore substitute the wizard's raw depth lookup
    (`_resolve_target_depth`) with a plain id->depth map recorded by
    `_position()` below, while every other piece of the algorithm -- rack
    grouping via the real location hierarchy, direction resolution via the
    real (always-present) `wms_print_direction` field, the sort itself, the
    stable tie-break, and the unknown-depth tail-append -- runs unmodified,
    real ORM code. `test_depth_cascade_resolution_matches_registry_state`
    separately exercises the real, unmocked field readings."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Location = cls.env["stock.location"]
        cls.Package = cls.env["stock.package"]
        cls.Quant = cls.env["stock.quant"]
        cls.Wizard = cls.env["wms.package.label.print.wizard"]
        cls.stock_loc = cls.env.ref("stock.stock_location_stock")
        cls.product = cls.env["product.product"].create(
            {
                "name": "TASK-072 print-order test product",
                "is_storable": True,
                **_sanitary_vals(cls.env, "PO"),
            }
        )
        cls.rack_a = cls.Location.create(
            {"name": "Rack A", "usage": "internal", "location_id": cls.stock_loc.id}
        )
        cls.rack_b = cls.Location.create(
            {"name": "Rack B", "usage": "internal", "location_id": cls.stock_loc.id}
        )
        # TASK-072 repair cycle 1: fixtures for the optional wms_pallet /
        # wms_reception_control destination cascade. Only built when both
        # models are actually registered -- the isolated
        # wms_package_label-only run has neither, and the test
        # that consumes these skips itself in that case.
        cls.reception_control_available = (
            "wms.pallet" in cls.env and "wms.reception.control.line" in cls.env
        )
        if cls.reception_control_available:
            cls.destination_owner = cls.env["res.partner"].create(
                {"name": "TASK-072 destination client"}
            )
            cls.destination_dimension = cls.env.ref(
                "wms_pallet.pallet_dimension_euro", raise_if_not_found=False
            ) or cls.env["wms.pallet.dimension"].search([], limit=1)
            cls.destination_warehouse = cls.env.ref("stock.warehouse0")
            cls.destination_supplier = cls.env.ref("stock.stock_location_suppliers")

    def setUp(self):
        super().setUp()
        self._depth_by_location_id = {}

    def _position(self, rack, depth, name=None):
        """Create a depth-position location under `rack` and remember its
        depth out-of-band (see class docstring)."""
        location = self.Location.create(
            {
                "name": name or "%s-P%02d" % (rack.name, depth),
                "usage": "internal",
                "location_id": rack.id,
            }
        )
        self._depth_by_location_id[location.id] = depth
        return location

    def _package_at(self, location, name):
        pkg = self.Package.create({"name": name})
        # stock.package.location_id is computed from its quants in Odoo 19;
        # a package only "has" a location once it holds stock.
        self.Quant.create(
            {
                "product_id": self.product.id,
                "location_id": location.id,
                "quantity": 1.0,
                "package_id": pkg.id,
            }
        )
        return pkg

    def _wizard_for(self, packages):
        wizard = self.Wizard.create({"package_ids": [(6, 0, packages.ids)]})
        depth_map = dict(self._depth_by_location_id)
        wizard_cls = type(wizard)
        original_resolver = wizard_cls._resolve_target_depth

        def _patched_resolver(self, location, _map=depth_map, _orig=original_resolver):
            if location.id in _map:
                return _map[location.id]
            return _orig(self, location)

        wizard_cls._resolve_target_depth = _patched_resolver
        self.addCleanup(setattr, wizard_cls, "_resolve_target_depth", original_resolver)
        return wizard

    def _ordered_names(self, wizard):
        ordered_ids = wizard._sorted_package_ids()
        # browse() preserves the exact id order passed in -- the same
        # property action_print_labels()/report_action() relies on.
        return self.Package.browse(ordered_ids).mapped("name")

    def _assign_reception_destination(self, package, destination):
        """Attach `package` to a pallet whose reception-control line has
        already validated `destination` -- the already-decided target the
        batch print resolution must read instead of `location_id`
        (Required change 1, TASK-072 repair cycle 1)."""
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.destination_owner.id,
                "product_id": self.product.id,
                "dimension_id": self.destination_dimension.id,
                "carton_qty": 1,
                "company_id": self.env.company.id,
                "package_id": package.id,
            }
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.destination_warehouse.in_type_id.id,
                "location_id": self.destination_supplier.id,
                "location_dest_id": self.stock_loc.id,
            }
        )
        control = self.env["wms.reception.control"].create(
            {
                "picking_id": picking.id,
                "owner_id": self.destination_owner.id,
                "company_id": self.env.company.id,
            }
        )
        self.env["wms.reception.control.line"].create(
            {
                "control_id": control.id,
                "pallet_id": pallet.id,
                "product_id": self.product.id,
                "quantity": 1.0,
                "uom_id": self.product.uom_id.id,
                "carton_qty": 1,
                "validated_location_id": destination.id,
            }
        )

    def test_flow_067_default_direction_prints_wall_to_corridor(self):
        """Success path: P1..P10, default direction -> P10, P9, ..., P1.
        Pinned to the concrete sequence rather than a "reversed(x)==y" style
        assertion that a wrong orientation could also satisfy."""
        packages = self.Package.browse()
        for depth in range(1, 11):
            position = self._position(self.rack_a, depth)
            packages |= self._package_at(position, "P%02d" % depth)
        wizard = self._wizard_for(packages)
        self.assertEqual(
            self._ordered_names(wizard),
            ["P10", "P09", "P08", "P07", "P06", "P05", "P04", "P03", "P02", "P01"],
        )

    def test_flow_067_reversed_direction_is_expected_configured_behavior(self):
        """Error/alternate path: setting couloir_vers_mur on the chamber
        flips the sequence to P1..P10. This is the task's own stated
        expected behavior for that configuration, not a defect."""
        self.rack_a.wms_print_direction = "couloir_vers_mur"
        packages = self.Package.browse()
        for depth in range(1, 11):
            position = self._position(self.rack_a, depth)
            packages |= self._package_at(position, "P%02d" % depth)
        wizard = self._wizard_for(packages)
        self.assertEqual(
            self._ordered_names(wizard),
            ["P01", "P02", "P03", "P04", "P05", "P06", "P07", "P08", "P09", "P10"],
        )

    def test_direction_is_a_field_not_a_python_constant(self):
        """The dossier explicitly warns against a hard-coded reverse=True:
        direction must be readable/writable per chamber location, with no
        ORM-level default forcing every location to declare one."""
        self.assertFalse(self.rack_a.wms_print_direction)
        self.rack_a.wms_print_direction = "couloir_vers_mur"
        self.assertEqual(self.rack_a.wms_print_direction, "couloir_vers_mur")

    def test_direction_is_exposed_on_internal_location_form(self):
        """Operators can configure the reversible direction through the UI."""
        view = self.env.ref(
            "wms_package_label.stock_location_view_form_inherit_package_label"
        )
        self.assertIn("wms_print_direction", view.arch_db)

    def test_two_packages_same_depth_tie_break_by_pallet_reference(self):
        """INV-101 determinism: equal depth breaks stably by pallet
        reference (stock.package.name), independent of creation order."""
        position = self._position(self.rack_a, 5)
        pkg_b = self._package_at(position, "PALLET-B")
        pkg_a = self._package_at(position, "PALLET-A")
        wizard = self._wizard_for(pkg_b | pkg_a)
        self.assertEqual(self._ordered_names(wizard), ["PALLET-A", "PALLET-B"])

    def test_two_computations_of_the_same_batch_are_identical(self):
        """INV-101: two computations of the same batch produce the same
        sequence."""
        packages = self.Package.browse()
        for depth in range(1, 5):
            position = self._position(self.rack_a, depth)
            packages |= self._package_at(position, "P%02d" % depth)
        wizard = self._wizard_for(packages)
        first_run = wizard._sorted_package_ids()
        second_run = wizard._sorted_package_ids()
        self.assertEqual(first_run, second_run)

    def test_multi_rack_batch_sorted_rack_by_rack(self):
        """Edge case: a batch spanning several racks sorts rack by rack;
        racks are never interleaved with one another."""
        pkg_a10 = self._package_at(self._position(self.rack_a, 10), "A10")
        pkg_a1 = self._package_at(self._position(self.rack_a, 1), "A01")
        pkg_b3 = self._package_at(self._position(self.rack_b, 3), "B03")
        pkg_b1 = self._package_at(self._position(self.rack_b, 1), "B01")
        # Interleaved input order on purpose: A1, B1, A10, B3.
        packages = pkg_a1 | pkg_b1 | pkg_a10 | pkg_b3
        wizard = self._wizard_for(packages)
        ordered_names = self._ordered_names(wizard)
        idx = {name: i for i, name in enumerate(ordered_names)}
        self.assertLess(idx["A10"], idx["A01"], "rack A must print wall-to-corridor")
        self.assertLess(idx["B03"], idx["B01"], "rack B must print wall-to-corridor")
        rack_a_span = sorted((idx["A10"], idx["A01"]))
        rack_b_span = sorted((idx["B03"], idx["B01"]))
        self.assertTrue(
            rack_a_span[1] < rack_b_span[0] or rack_b_span[1] < rack_a_span[0],
            "a multi-rack batch must not interleave racks: got %s" % ordered_names,
        )

    def test_unknown_depth_packages_print_last_in_natural_order_with_warning(self):
        """Edge case: a partially informed batch. Unknown-depth packages are
        never interleaved into the sorted run -- they print last, in
        natural order, and the wizard exposes an explicit warning."""
        pkg_known = self._package_at(self._position(self.rack_a, 4), "KNOWN")
        unknown_loc = self.Location.create(
            {
                "name": "Unbound reception buffer",
                "usage": "internal",
                "location_id": self.stock_loc.id,
            }
        )
        pkg_unknown_1 = self._package_at(unknown_loc, "UNKNOWN-1")
        pkg_unknown_2 = self._package_at(unknown_loc, "UNKNOWN-2")
        wizard = self._wizard_for(pkg_unknown_2 | pkg_known | pkg_unknown_1)
        self.assertTrue(wizard.has_unknown_depth)
        self.assertEqual(wizard.unknown_depth_count, 2)
        wizard.invalidate_recordset(["package_ids"])
        self.assertEqual(
            self._ordered_names(wizard),
            ["KNOWN", "UNKNOWN-1", "UNKNOWN-2"],
        )

    def _make_task_071_positions(self):
        """Shared TASK-071 fixture: two real chambers under a shared parent,
        each with two depth positions, position_a1 pre-declared
        wall-to-corridor. Skips when the optional wms_warehouse_plan chamber
        field is not registered."""
        if "wms_chamber_id" not in self.Location._fields:
            self.skipTest("wms_warehouse_plan is not installed in this registry")

        category = self.env["wms.zone.category"].create(
            {"name": "TASK-072 chamber integration category", "code": "TASK072-CAT"}
        )

        # Une chambre est un emplacement-zone : les positions naissent dessous
        # et leur appartenance se lit dans l'arbre (tâche 004).
        def _chamber(code, name):
            return self.Location.create(
                {
                    "name": name,
                    "usage": "internal",
                    "location_id": self.stock_loc.id,
                    "is_zone": True,
                    "wms_is_chamber": True,
                    "wms_chamber_code": code,
                    "wms_chamber_type": "storage",
                    "wms_wall_position": 10,
                    "wms_zone_category_id": category.id,
                }
            )

        chamber_a = _chamber("TASK072-A", "TASK-072 Chamber A")
        chamber_b = _chamber("TASK072-B", "TASK-072 Chamber B")

        def _real_position(chamber, depth, name):
            return self.Location.create(
                {
                    "name": name,
                    "usage": "internal",
                    "location_id": chamber.id,
                    "wms_depth_position": depth,
                }
            )

        position_a1 = _real_position(chamber_a, 1, "A-P01")
        position_a2 = _real_position(chamber_a, 2, "A-P02")
        position_b1 = _real_position(chamber_b, 1, "B-P01")
        position_b2 = _real_position(chamber_b, 2, "B-P02")
        position_a1.wms_print_direction = "couloir_vers_mur"
        return chamber_a, chamber_b, position_a1, position_a2, position_b1, position_b2

    def test_task_071_chambers_separate_positions_with_a_shared_parent(self):
        """Full-suite integration: real chamber identity beats shared parent."""
        (
            _chamber_a,
            _chamber_b,
            position_a1,
            position_a2,
            position_b1,
            position_b2,
        ) = self._make_task_071_positions()

        packages = (
            self._package_at(position_a1, "A01")
            | self._package_at(position_b1, "B01")
            | self._package_at(position_a2, "A02")
            | self._package_at(position_b2, "B02")
        )
        wizard = self.Wizard.create({"package_ids": [(6, 0, packages.ids)]})
        self.assertEqual(self._ordered_names(wizard), ["A01", "A02", "B02", "B01"])

    def test_task_071_direction_conflict_raises_validation_error(self):
        """A position's direction may not conflict with its chamber's already
        declared direction, and a position may not switch chambers once that
        would create such a conflict -- both raise ValidationError."""
        (
            chamber_a,
            _chamber_b,
            _position_a1,
            position_a2,
            position_b1,
            _position_b2,
        ) = self._make_task_071_positions()

        with self.assertRaises(ValidationError):
            position_a2.wms_print_direction = "mur_vers_couloir"

        position_b1.wms_print_direction = "mur_vers_couloir"
        with self.assertRaises(ValidationError):
            position_b1.wms_chamber_id = chamber_a

    def test_flow_067_sorts_by_reception_destination_before_putaway(self):
        """Reviewer-required regression (TASK-072 repair cycle 1, required
        change 2): on the real FLOW-067 path, batch printing happens before
        putaway (task Assumptions, S12 etape 5) -- every package's
        location_id is still the reception location at print time, which
        carries no depth. The batch must sort by each pallet's
        already-decided reception-control destination, never by the shared
        reception location both packages' only quant actually sits in.
        Skips when the optional wms_pallet/wms_reception_control chain is
        not installed; runs for real under the full e2e suite where it is."""
        if not self.reception_control_available:
            self.skipTest(
                "wms_pallet/wms_reception_control is not installed in this "
                "registry"
            )

        reception_loc = self.Location.create(
            {
                "name": "TASK-072 reception buffer",
                "usage": "internal",
                "location_id": self.stock_loc.id,
            }
        )
        # Names are deliberately picked so alphabetical order (stock.package's
        # own `_order = "name, id"`, which decides the natural/unresolved
        # fallback order) is the *opposite* of the correct depth order:
        # pre-fix code treats both packages as unresolved (their shared
        # reception location has no depth) and would print AAA-NEAR-DEST
        # before ZZZ-FAR-DEST -- the wrong order -- which proves this test
        # exercises the real defect rather than coinciding with it.
        pkg_near = self._package_at(reception_loc, "AAA-NEAR-DEST")
        pkg_far = self._package_at(reception_loc, "ZZZ-FAR-DEST")

        destination_near = self._position(self.rack_b, 1, "TASK-072 dest near")
        destination_far = self._position(self.rack_b, 10, "TASK-072 dest far")
        self._assign_reception_destination(pkg_near, destination_near)
        self._assign_reception_destination(pkg_far, destination_far)

        wizard = self._wizard_for(pkg_near | pkg_far)
        self.assertEqual(
            self._ordered_names(wizard),
            ["ZZZ-FAR-DEST", "AAA-NEAR-DEST"],
            "sort must follow each pallet's reception-control destination "
            "depth, not the shared reception location both packages "
            "physically sit in",
        )

    def test_no_unknown_depth_reports_no_warning(self):
        pkg = self._package_at(self._position(self.rack_a, 2), "SOLO")
        wizard = self._wizard_for(pkg)
        self.assertFalse(wizard.has_unknown_depth)
        self.assertEqual(wizard.unknown_depth_count, 0)

    def test_action_print_labels_requires_at_least_one_package(self):
        wizard = self.Wizard.create({})
        with self.assertRaises(UserError):
            wizard.action_print_labels()

    def test_action_print_labels_hands_report_the_sorted_ids_in_order(self):
        """Wiring check: action_print_labels() must pass the report the
        exact sorted id order, not the wizard's raw package_ids order.

        On a fresh test database the superuser has no external report
        layout configured, so ir.actions.report wraps its own action in a
        "configure external report layout" act_window the first time an
        admin prints -- harmless in real usage since ordinary stock users
        are never admins, but this test unwraps either shape to reach the
        real report action.
        """
        packages = self.Package.browse()
        for depth in range(1, 4):
            position = self._position(self.rack_a, depth)
            packages |= self._package_at(position, "P%02d" % depth)
        wizard = self._wizard_for(packages)
        action = wizard.action_print_labels()
        if action["type"] == "ir.actions.act_window":
            report_action = action["context"]["report_action"]
        else:
            report_action = action
        self.assertEqual(report_action["type"], "ir.actions.report")
        self.assertEqual(
            report_action["context"]["active_ids"], wizard._sorted_package_ids()
        )

    def test_bound_action_prepopulates_wizard_from_selected_packages(self):
        """Codex review blocker: the bound action on stock.package's list
        view (`action_wms_package_label_print_wizard`, binding_view_types
        list) must prepopulate `package_ids` from the user's selection --
        the real path a réceptionniste takes for FLOW-067's "imprime les
        étiquettes d'un arrivage" journey is select packages in the list,
        then launch the action; it never constructs the wizard directly.

        Every other test in this class builds the wizard with
        `package_ids` already set at creation
        (`self.Wizard.create({"package_ids": [(6, 0, packages.ids)]})` in
        `_wizard_for`), which is precisely why they kept passing while the
        bound action shipped with no `context` and no `default_get`
        override: a user launching it from the list got an empty wizard
        and had to reselect every package by hand. This test instead goes
        through the action's own `context`, exactly as the web client
        would with `active_ids` set from the list selection, to close that
        gap for real."""
        pkg_a = self._package_at(self._position(self.rack_a, 3), "BOUND-A")
        pkg_b = self._package_at(self._position(self.rack_a, 7), "BOUND-B")
        action = self.env.ref(
            "wms_package_label.action_wms_package_label_print_wizard"
        )
        action_context = safe_eval(
            action.context or "{}", {"active_ids": (pkg_a | pkg_b).ids}
        )
        wizard = self.Wizard.with_context(**action_context).create({})
        self.assertEqual(set(wizard.package_ids.ids), {pkg_a.id, pkg_b.id})

    def test_depth_cascade_resolution_matches_registry_state(self):
        """Decision 18, exercised with the real, unpatched
        `_resolve_target_depth`: exactly one of three registry states is
        true for any given run of this suite --

        - wms_warehouse_plan installed -> wms_depth_position is
          authoritative (a fresh location's value is 0 -> unknown).
        - only stock_location_position installed -> posy is used the same
          way.
        - neither installed (the case for this isolated
          wms_package_label-only run, since neither module is a
          dependency of wms_package_label) -> depth is always unknown; the
          wizard must degrade gracefully, never raise. This is exactly
          decision 18's "no manifest dependency" contract in the state this
          task actually ships in.
        """
        location = self.Location.create(
            {
                "name": "Cascade probe location",
                "usage": "internal",
                "location_id": self.rack_a.id,
            }
        )
        wizard = self.Wizard.create({})
        if "wms_depth_position" in self.Location._fields:
            location.wms_depth_position = 7
            self.assertEqual(wizard._resolve_target_depth(location), 7)
        elif "posy" in self.Location._fields:
            location.posy = 6
            self.assertEqual(wizard._resolve_target_depth(location), 6)
        else:
            self.assertIsNone(
                wizard._resolve_target_depth(location),
                "with neither optional depth field installed, depth must "
                "degrade to 'unknown', never raise",
            )

    def test_stock_user_can_create_batch_print_wizard(self):
        """The explicit TransientModel ACL grants the intended stock user."""
        stock_user = self.env["res.users"].create(
            {
                "name": "TASK-072 stock user",
                "login": "task-072-stock-user",
                "group_ids": [
                    (6, 0, [self.env.ref("stock.group_stock_user").id])
                ],
            }
        )
        wizard = self.Wizard.with_user(stock_user).create({})
        self.assertTrue(wizard.exists())


@tagged("at_install", "-post_install")
class TestWmsPackageLabelNoLocation(TransactionCase):
    """FLOW-068 (INV-102, UAT-24) -- the rendered pallet label never carries
    a location (TASK-072, G-16).

    This locks in a pre-existing property of report/package_label_report.xml
    (no location field was ever added to that template) so that a future
    change cannot reintroduce one silently: see the comment above the
    template in that file for the rationale against a conditional hide."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Location = cls.env["stock.location"]
        cls.Package = cls.env["stock.package"]
        cls.Quant = cls.env["stock.quant"]
        cls.stock_loc = cls.env.ref("stock.stock_location_stock")
        cls.product = cls.env["product.product"].create(
            {"name": "TASK-072 label-render test product", "is_storable": True}
        )

    def test_rendered_label_never_shows_the_storage_location(self):
        location = self.Location.create(
            {
                "name": "C1-R10-E3-P07",
                "usage": "internal",
                "location_id": self.stock_loc.id,
            }
        )
        pkg = self.Package.create({"name": "PACK-LABEL-072"})
        self.Quant.create(
            {
                "product_id": self.product.id,
                "location_id": location.id,
                "quantity": 1.0,
                "package_id": pkg.id,
            }
        )
        self.assertEqual(pkg.location_id, location)

        report = self.env.ref("wms_package_label.action_report_package_pallet_label")
        html, _report_type = report._render_qweb_html(
            "wms_package_label.report_package_pallet_label", [pkg.id]
        )
        rendered = html.decode() if isinstance(html, bytes) else html

        self.assertNotIn(
            "C1-R10-E3-P07",
            rendered,
            "INV-102: the rendered pallet label must never show a location",
        )
        self.assertIn("PACK-LABEL-072", rendered)


@tagged("at_install", "-post_install")
class TestWmsLabelTemplateResolution(_InstallSplit, TransactionCase):
    """TASK-079 -- INV-121, FLOW-083, Decisions 28-30: the applicable
    wms.label.template always resolves, following flux > client > catégorie
    > défaut, ties broken by `sequence`."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Template = cls.env["wms.label.template"]
        cls.Package = cls.env["stock.package"]
        cls.Quant = cls.env["stock.quant"]
        cls.stock_loc = cls.env.ref("stock.stock_location_stock")
        cls.default_template = cls.env.ref(
            "wms_package_label.wms_label_template_default"
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "TASK-079 template-resolution test product",
                "is_storable": True,
                **_sanitary_vals(cls.env, "TR"),
            }
        )

    def _package_for(self, owner=None):
        pkg = self.Package.create({"name": "TASK-079-PKG-%s" % (len(self.Package.search([])) + 1)})
        self.Quant.create(
            {
                "product_id": self.product.id,
                "location_id": self.stock_loc.id,
                "quantity": 1.0,
                "package_id": pkg.id,
                "owner_id": owner.id if owner else False,
            }
        )
        return pkg

    def test_default_template_is_protected_from_deletion(self):
        with self.assertRaises(UserError):
            self.default_template.unlink()

    def test_default_template_is_protected_from_archival(self):
        """INV-121 requires a template to always resolve: an archived
        default would stop matching just as surely as a deleted one."""
        with self.assertRaises(UserError):
            self.default_template.write({"active": False})

    def test_flow_083_client_without_dedicated_template_gets_the_default(self):
        partner = self.env["res.partner"].create({"name": "TASK-079 no-template client"})
        pkg = self._package_for(partner)
        self.assertEqual(pkg._wms_get_label_template(), self.default_template)

    def test_flow_083_client_with_dedicated_template_gets_it(self):
        partner = self.env["res.partner"].create({"name": "TASK-079 dedicated client"})
        dedicated = self.Template.create(
            {"name": "TASK-079 dedicated template", "partner_id": partner.id}
        )
        pkg = self._package_for(partner)
        self.assertEqual(pkg._wms_get_label_template(), dedicated)

        other_partner = self.env["res.partner"].create({"name": "TASK-079 other client"})
        other_pkg = self._package_for(other_partner)
        self.assertEqual(other_pkg._wms_get_label_template(), self.default_template)

    def test_tie_break_by_sequence_not_by_id_or_insertion_order(self):
        """Decision 29: two templates equally specific for the same context
        (both target the same client, nothing else) resolve deterministically
        via `sequence`, never by id or creation order."""
        partner = self.env["res.partner"].create({"name": "TASK-079 tie-break client"})
        later_created_lower_sequence = self.Template.create(
            {"name": "Second created, sequence 1", "partner_id": partner.id, "sequence": 1}
        )
        self.Template.create(
            {"name": "First created, sequence 5", "partner_id": partner.id, "sequence": 5}
        )
        pkg = self._package_for(partner)
        self.assertEqual(pkg._wms_get_label_template(), later_created_lower_sequence)

    def test_priority_flux_beats_client(self):
        """Decision 29: flux outranks client when both are set on separate
        templates equally applicable to the same context."""
        partner = self.env["res.partner"].create({"name": "TASK-079 priority client"})
        client_template = self.Template.create(
            {"name": "TASK-079 client-only template", "partner_id": partner.id}
        )
        flow_template = self.Template.create(
            {"name": "TASK-079 flow-only template", "flow_type": "incoming"}
        )
        pkg = self._package_for(partner)
        picking_type = self.env.ref("stock.warehouse0").in_type_id
        supplier_loc = self.env.ref("stock.stock_location_suppliers")
        # picking_type_id on stock.move.line is computed from picking_id
        # (never move_id directly), and state is related to move_id.state
        # -- both need a real picking + move behind the line, forced to
        # 'done' directly rather than replaying the full validation
        # workflow, since only the flow classification is under test here.
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": supplier_loc.id,
                "location_dest_id": self.stock_loc.id,
            }
        )
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 1.0,
                "uom_id": self.product.uom_id.id,
                "location_id": supplier_loc.id,
                "location_dest_id": self.stock_loc.id,
                "picking_id": picking.id,
                "state": "done",
            }
        )
        self.env["stock.move.line"].create(
            {
                "move_id": move.id,
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "quantity": 1.0,
                "location_id": supplier_loc.id,
                "location_dest_id": self.stock_loc.id,
                "result_package_id": pkg.id,
            }
        )
        self.assertEqual(
            pkg._wms_get_label_template(),
            flow_template,
            "flux must outrank client (Decision 29), never the reverse",
        )
        self.assertNotEqual(pkg._wms_get_label_template(), client_template)

    def test_onssa_category_priority_below_client(self):
        """Test Requirements edge case: a template dedicated to an ONSSA
        category and another to the client, both applicable -- client wins
        (flux > client > catégorie > défaut). Skips when wms_onssa_ma is not
        installed in this registry (it never is under the isolated
        wms_package_label-only run this task ships under, per
        Decision 30's optional-field guard)."""
        if "wms_zone_category_id" not in self.env["product.template"]._fields:
            self.skipTest("wms_onssa_ma is not installed in this registry")
        category = self.env["wms.zone.category"].create(
            {"name": "TASK-079 test category", "code": "TASK079CAT"}
        )
        self.product.product_tmpl_id.wms_zone_category_id = category.id
        partner = self.env["res.partner"].create({"name": "TASK-079 category-vs-client client"})
        client_template = self.Template.create(
            {"name": "TASK-079 client template", "partner_id": partner.id}
        )
        self.Template.create(
            {"name": "TASK-079 category template", "onssa_category_code": category.code}
        )
        pkg = self._package_for(partner)
        self.assertEqual(pkg._wms_get_label_template(), client_template)


@tagged("at_install", "-post_install")
class TestWmsPackageLabelInstitutionalBlock(_InstallSplit, TransactionCase):
    """TASK-079 -- FLOW-082 (INV-120): the logistics block stays complete
    and scannable no matter the institutional zone's content, and the
    institutional zone itself degrades gracefully on missing data."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Template = cls.env["wms.label.template"]
        cls.Package = cls.env["stock.package"]
        cls.Quant = cls.env["stock.quant"]
        cls.Report = cls.env.ref("wms_package_label.action_report_package_pallet_label")
        cls.stock_loc = cls.env.ref("stock.stock_location_stock")
        cls.partner = cls.env["res.partner"].create({"name": "TASK-079 label client"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "TASK-079 institutional-block test article",
                "is_storable": True,
                "tracking": "lot",
                **_sanitary_vals(cls.env, "IB"),
            }
        )

    def _render(self, pkg):
        html, _report_type = self.Report._render_qweb_html(
            "wms_package_label.report_package_pallet_label", [pkg.id]
        )
        return html.decode() if isinstance(html, bytes) else html

    def test_flow_082_empty_institutional_zone_keeps_logistics_complete(self):
        empty_template = self.Template.create(
            {
                "name": "TASK-079 empty institutional template",
                "partner_id": self.partner.id,
                "show_logo": False,
                "show_signature": False,
                "show_address": False,
                "show_contact": False,
                "show_qr": False,
            }
        )
        lot = self.env["stock.lot"].create(
            {"name": "TASK-079-LOT-01", "product_id": self.product.id}
        )
        pkg = self.Package.create({"name": "PACK-FLOW-082"})
        self.Quant.create(
            {
                "product_id": self.product.id,
                "location_id": self.stock_loc.id,
                "quantity": 7.0,
                "package_id": pkg.id,
                "owner_id": self.partner.id,
                "lot_id": lot.id,
            }
        )
        self.assertEqual(pkg._wms_get_label_template(), empty_template)

        rendered = self._render(pkg)
        # Logistics block: pallet id / barcode source, client, article, lot,
        # quantity all present and untouched by the empty institutional zone.
        self.assertIn("PACK-FLOW-082", rendered, "pallet id / barcode source must render")
        self.assertIn(self.partner.name, rendered, "client must render")
        self.assertIn(self.product.name, rendered, "article must render")
        self.assertIn("TASK-079-LOT-01", rendered, "lot must render")
        self.assertIn("7.0", rendered, "quantity must render")
        # Institutional zone: no signature text rendered.
        self.assertNotIn("Stocké et géré par", rendered)

    def test_signature_without_text_names_the_company(self):
        """Sans texte propre, l'étiquette signe au nom de la société : aucun
        nom d'entrepositaire n'est écrit en dur dans le module."""
        template = self.Template.create(
            {
                "name": "Signature au nom de la société",
                "partner_id": self.partner.id,
                "show_logo": False,
                "show_signature": True,
                "show_address": False,
                "show_contact": False,
                "show_qr": False,
            }
        )
        self.assertFalse(template.signature_text)
        lot = self.env["stock.lot"].create(
            {"name": "SIGN-LOT-01", "product_id": self.product.id}
        )
        pkg = self.Package.create({"name": "PACK-SIGN-01"})
        self.Quant.create(
            {
                "product_id": self.product.id,
                "location_id": self.stock_loc.id,
                "quantity": 3.0,
                "package_id": pkg.id,
                "owner_id": self.partner.id,
                "lot_id": lot.id,
            }
        )
        self.assertEqual(pkg._wms_get_label_template(), template)
        rendered = self._render(pkg)
        self.assertIn(f"Stocké et géré par {self.env.company.name}", rendered)

        # La société de la palette, pas celle où l'utilisateur travaille : tout
        # le bloc institutionnel (signature, adresse) nomme la même société.
        self.assertEqual(pkg.company_id, self.env.company)
        pkg.company_id.street = "1 rue de la société de la palette"
        other = self.env["res.company"].create(
            {"name": "Société active d'impression", "street": "99 rue des Imprimeurs"}
        )
        self.env.user.company_ids |= other
        template.show_address = True
        html, _report_type = self.Report.with_company(other)._render_qweb_html(
            "wms_package_label.report_package_pallet_label", [pkg.id]
        )
        html = html.decode() if isinstance(html, bytes) else html
        self.assertIn(f"Stocké et géré par {pkg.company_id.name}", html)
        self.assertNotIn(f"Stocké et géré par {other.name}", html)
        self.assertIn("1 rue de la société de la palette", html)
        self.assertNotIn("99 rue des Imprimeurs", html)

        template.signature_text = "Signature saisie"
        rendered = self._render(pkg)
        self.assertIn("Signature saisie", rendered)
        self.assertNotIn("Stocké et géré par", rendered)

    def test_dlc_comes_from_the_pallet_never_from_stock_lot(self):
        """La DLC imprimée est celle de la palette réellement stockée.

        L'étiquette quitte l'entrepôt collée à la marchandise : sa DLC est
        opposable au client. Dans ce modèle, l'unité logistique est la
        palette et c'est elle qui porte la date ; `stock.lot.expiration_date`
        peut être vide ou diverger de la palette effectivement présente.
        `wms_reports._wms_lot_expiry` lit la même source pour le bon de
        livraison, pour la même raison.

        Le test fait diverger les deux sources exprès : si l'étiquette
        imprimait la date du `stock.lot`, il échouerait.
        """
        if "wms.pallet.lot" not in self.env:
            self.skipTest("wms_pallet is not installed in this registry")
        lot = self.env["stock.lot"].create(
            {"name": "TASK-079-DLC-01", "product_id": self.product.id}
        )
        if "expiration_date" in self.env["stock.lot"]._fields:
            # La mauvaise source, délibérément renseignée avec une autre date.
            lot.expiration_date = "2030-01-01"
        pkg = self.Package.create({"name": "PACK-DLC-01"})
        self.Quant.create(
            {
                "product_id": self.product.id,
                "location_id": self.stock_loc.id,
                "quantity": 4.0,
                "package_id": pkg.id,
                "owner_id": self.partner.id,
                "lot_id": lot.id,
            }
        )
        dimension = self.env["wms.pallet.dimension"].search([], limit=1) or self.env[
            "wms.pallet.dimension"
        ].create(
            {"name": "TASK-079 dim", "length_mm": 1200, "width_mm": 800, "height_mm": 1500}
        )
        pallet = self.env["wms.pallet"].create(
            {
                "product_id": self.product.id,
                "carton_qty": 4,
                "dimension_id": dimension.id,
                "owner_id": self.partner.id,
                "package_id": pkg.id,
            }
        )
        self.env["wms.pallet.lot"].create(
            {
                "pallet_id": pallet.id,
                "lot_id": lot.id,
                "expiry_date": "2027-03-15",
            }
        )

        lines = pkg._wms_label_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(str(lines[0]["expiry"]), "2027-03-15")

        # Imprimée au format de la langue de l'utilisateur : un cariste
        # francophone lit « 15/03/2027 », pas la date ISO d'un programme. Le
        # QR code, lu par une machine, garde la forme ISO.
        self.env["res.lang"]._activate_lang("fr_FR")
        html, _report_type = self.Report.with_context(lang="fr_FR")._render_qweb_html(
            "wms_package_label.report_package_pallet_label", [pkg.id]
        )
        html = html.decode() if isinstance(html, bytes) else html
        self.assertRegex(html, r"<td>\s*<span[^>]*>15/03/2027</span>\s*</td>")
        self.assertNotRegex(html, r"<td[^>]*>\s*(<span[^>]*>)?2027-03-15")

    def test_dlc_stays_empty_when_the_pallet_carries_none(self):
        """Une DLC absente rend une cellule vide, jamais une date d'ailleurs.

        Repli délibéré : mieux vaut ne rien imprimer qu'imprimer une date
        issue d'une source que ce projet tient pour non fiable.
        """
        lot = self.env["stock.lot"].create(
            {"name": "TASK-079-DLC-02", "product_id": self.product.id}
        )
        if "expiration_date" in self.env["stock.lot"]._fields:
            lot.expiration_date = "2030-01-01"
        pkg = self.Package.create({"name": "PACK-DLC-02"})
        self.Quant.create(
            {
                "product_id": self.product.id,
                "location_id": self.stock_loc.id,
                "quantity": 2.0,
                "package_id": pkg.id,
                "owner_id": self.partner.id,
                "lot_id": lot.id,
            }
        )

        lines = pkg._wms_label_lines()
        self.assertEqual(len(lines), 1)
        self.assertFalse(lines[0]["expiry"])

    def test_edge_case_company_without_logo_prints_without_error(self):
        self.env.company.logo = False
        pkg = self.Package.create({"name": "PACK-NO-LOGO"})
        self.Quant.create(
            {
                "product_id": self.product.id,
                "location_id": self.stock_loc.id,
                "quantity": 1.0,
                "package_id": pkg.id,
            }
        )
        rendered = self._render(pkg)
        self.assertIn("PACK-NO-LOGO", rendered)

    def test_qr_code_prints_without_any_company_url(self):
        """Decision of 9 October 2026: the company setting that gave the old
        QR code its web address (decision 28) is gone. The QR code carries
        the pallet (decision of 8 October 2026) and prints without it."""
        self.assertNotIn("wms_label_qr_url", self.env["res.company"]._fields)
        pkg = self.Package.create({"name": "PACK-NO-QR"})
        self.Quant.create(
            {
                "product_id": self.product.id,
                "location_id": self.stock_loc.id,
                "quantity": 1.0,
                "package_id": pkg.id,
            }
        )
        rendered = self._render(pkg)
        self.assertIn(pkg._wms_label_qr_src(), rendered)

    def test_edge_case_no_lot_no_dlc_renders_without_breaking_layout(self):
        pkg = self.Package.create({"name": "PACK-NO-LOT"})
        untracked_product = self.env["product.product"].create(
            {"name": "TASK-079 untracked product", "is_storable": True}
        )
        self.Quant.create(
            {
                "product_id": untracked_product.id,
                "location_id": self.stock_loc.id,
                "quantity": 3.0,
                "package_id": pkg.id,
            }
        )
        rendered = self._render(pkg)
        self.assertIn("PACK-NO-LOT", rendered)
        self.assertIn(untracked_product.name, rendered)

    def test_company_url_no_longer_reaches_the_qr_code(self):
        """The QR code never carries a web address, not even the company's
        own website: only the contact line shows it, when the template asks
        for it. Without that line, the label carries none at all."""
        self.env.company.website = "https://wms-logistic.example/pallet"
        template = self.Template.create(
            {
                "name": "No contact line",
                "partner_id": self.partner.id,
                "show_contact": False,
            }
        )
        pkg = self.Package.create({"name": "PACK-WITH-QR"})
        self.Quant.create(
            {
                "product_id": self.product.id,
                "location_id": self.stock_loc.id,
                "quantity": 1.0,
                "package_id": pkg.id,
                "owner_id": self.partner.id,
            }
        )
        self.assertEqual(pkg._wms_get_label_template(), template)
        rendered = self._render(pkg)
        self.assertIn(pkg._wms_label_qr_src(), rendered)
        self.assertNotIn("wms-logistic.example", rendered)
        self.assertNotIn("wms-logistic.example", pkg._wms_label_qr_payload())


@tagged("post_install", "-at_install")
class TestWmsPackageLabelPrintOrderPostInstall(TestWmsPackageLabelPrintOrder):
    """The tests of TestWmsPackageLabelPrintOrder that need a module installed after
    wms_package_label."""

    allow_inherited_tests_method = True
    _post_install_run = True
    _split_key = "TestWmsPackageLabelPrintOrder"


@tagged("post_install", "-at_install")
class TestWmsLabelTemplateResolutionPostInstall(TestWmsLabelTemplateResolution):
    """The tests of TestWmsLabelTemplateResolution that need a module installed after
    wms_package_label."""

    allow_inherited_tests_method = True
    _post_install_run = True
    _split_key = "TestWmsLabelTemplateResolution"


@tagged("post_install", "-at_install")
class TestWmsPackageLabelInstitutionalBlockPostInstall(TestWmsPackageLabelInstitutionalBlock):
    """The tests of TestWmsPackageLabelInstitutionalBlock that need a module installed
    after wms_package_label."""

    allow_inherited_tests_method = True
    _post_install_run = True
    _split_key = "TestWmsPackageLabelInstitutionalBlock"
