# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""L'en-tête de la demande de sortie ne montre que ce qui peut agir.

Relevé du 29 octobre 2026 sur la copie du client : en brouillon, sept boutons, dont
ceux qui ne pouvaient rien faire (proposer, générer, rapport d'import sans
aucune ligne ; import refusé dès qu'une ligne existe). Et « Proposer les
palettes » sans ligne acceptée passait la demande en « Proposée », où plus
aucune ligne ne s'ajoute : seule l'annulation restait.
"""

from lxml import etree

from odoo.exceptions import UserError
from odoo.tests.common import tagged
from odoo.tools.safe_eval import safe_eval

from ..models.security import with_server_guard
from .common import HEADER, OutboundRequestCase

IMPORT = "action_open_import_wizard"
SAMPLE = "action_download_import_sample"
PROPOSE = "action_propose_pallets"
GENERATE = "action_generate_picking_and_open"
REPORT = "action_open_import_report"
URGENT = "action_urgent_change"
CANCEL = "action_cancel"


@tagged("at_install", "-post_install")
class TestHeaderButtons(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        arch = cls.env["wms.outbound.request"].get_view(view_type="form")["arch"]
        cls.header = etree.fromstring(arch).xpath("//header/button")

    def _shown(self, request):
        """Names of the header buttons shown for ``request``: each ``invisible``
        is evaluated on the record's values, as the web client does."""
        values = {
            "id": request.id,
            "state": request.state,
            "line_ids": request.line_ids.ids,
            "picking_id": request.picking_id.id,
            "picking_state": request.picking_state,
        }
        shown = set()
        for button in self.header:
            condition = button.get("invisible")
            if not (condition and safe_eval(condition, dict(values))):
                shown.add(button.get("name"))
        return shown

    def _request_with_line(self, product_code="PA-082", name="Article A 082"):
        request = self._make_request()
        rows = [list(HEADER), ["REF-H", product_code, name, 10, "carton", "", "", ""]]
        return self._import(request, rows)

    def _refusal_of_proposal(self, request):
        """The refusal of the proposal, or None; the request is read again after,
        without the savepoint of assertRaises that would hide a partial write."""
        try:
            request.action_propose_pallets()
        except UserError as error:
            refusal = str(error)
        else:
            refusal = None
        request.invalidate_recordset()
        return refusal

    def test_draft_without_line_shows_only_how_to_fill_it(self):
        shown = self._shown(self._make_request())
        self.assertTrue({IMPORT, SAMPLE, CANCEL} <= shown, shown)
        self.assertFalse({PROPOSE, GENERATE, REPORT} & shown, shown)

    def test_draft_with_lines_hides_the_import(self):
        request = self._request_with_line()
        self.assertTrue(request.line_ids)
        shown = self._shown(request)
        self.assertFalse({IMPORT, SAMPLE} & shown, shown)
        self.assertTrue({PROPOSE, GENERATE, REPORT, CANCEL} <= shown, shown)

    def test_proposed_and_done_requests_keep_their_buttons(self):
        request = self._request_with_line()
        request.action_propose_pallets()
        self.assertEqual(request.state, "proposed")
        self.assertEqual(self._shown(request), {PROPOSE, GENERATE, REPORT, CANCEL})
        request.action_generate_picking()
        self.assertEqual(request.state, "done")
        shown = self._shown(request)
        # « Modification urgente » porte un groupe : elle dépend du lecteur.
        self.assertEqual(shown - {URGENT}, {REPORT})

    def test_empty_requests_outside_draft_keep_their_buttons(self):
        # Une demande vide passée en « Proposée » par l'ancien code reste
        # possible en base : ses boutons ne changent pas, ni ceux d'une annulée.
        proposed = self._make_request()
        with_server_guard(proposed).write({"state": "proposed"})
        self.assertEqual(self._shown(proposed), {PROPOSE, GENERATE, REPORT, CANCEL})
        self.assertIsNone(self._refusal_of_proposal(proposed))
        self.assertEqual(proposed.state, "proposed")
        cancelled = self._make_request()
        cancelled.action_cancel()
        self.assertEqual(cancelled.state, "cancel")
        self.assertIn(REPORT, self._shown(cancelled))

    def test_proposing_without_any_line_is_refused(self):
        request = self._make_request()
        refusal = self._refusal_of_proposal(request)
        self.assertEqual(request.state, "draft", "la demande garde l'ajout de lignes")
        self.assertIn(request.name, refusal or "")

    def test_proposing_only_rejected_lines_is_refused(self):
        # Alpha ne possède aucun article B : la ligne est rejetée à l'import.
        request = self._request_with_line("PB-082", "Article B 082")
        self.assertEqual(request.line_ids.mapped("state"), ["rejected"])
        refusal = self._refusal_of_proposal(request)
        self.assertEqual(request.state, "draft")
        self.assertFalse(request.line_ids.proposed_pallet_ids)
        self.assertIn(request.name, refusal or "")

    def test_refusal_reads_in_french(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["wms_outbound_request"], ["fr_FR"], overwrite=True
        )
        request = self._make_request().with_context(lang="fr_FR")
        refusal = self._refusal_of_proposal(request)
        expected = "La demande %s n'a aucune ligne acceptée : rien à proposer."
        self.assertEqual(refusal, expected % request.name)
