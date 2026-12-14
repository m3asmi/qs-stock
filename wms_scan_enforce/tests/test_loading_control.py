# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""TASK-083 — Le contrôle au chargement, le dernier point de contrôle.

Le contrôle exige un match sur six dimensions entre la demande du client et le
chargement physique, et refuse le BL définitif « sans traitement de
l'anomalie ». Ces tests couvrent les six dimensions une à une, le blocage,
puis — tout aussi important — le chemin de sortie : l'acceptation motivée par
un utilisateur habilité, et son annulation.

Le décor vient de ``wms_outbound_request`` (TASK-082) : la demande est la
référence de comparaison, et elle est serveur-managée précisément pour cela.
Importer sa fixture plutôt que la recopier évite que la référence des tests
diverge de la référence du produit.
"""

import ast
from datetime import date

from lxml import etree

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import HEADER, OutboundRequestCase
from odoo.addons.wms_scan_enforce.models.wms_loading_discrepancy import (
    _INTERNAL_WRITE_KEY as INTERNAL_WRITE_KEY,
)

ACCEPT_GROUP = "wms_scan_enforce.group_loading_discrepancy_accept"


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestWmsLoadingControl(OutboundRequestCase):
    """Six dimensions, un blocage, une issue tracée."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Article dédié : les palettes de la fixture partagée n'ont pas de lot,
        # or FLOW-091 compare précisément le lot.
        cls.product_lot = cls._make_product("Article Lot 083", "PL-083")
        cls.lot_001 = cls.env["stock.lot"].create(
            {"name": "LOT-001", "product_id": cls.product_lot.id}
        )
        cls.lot_002 = cls.env["stock.lot"].create(
            {"name": "LOT-002", "product_id": cls.product_lot.id}
        )
        cls.pallet_lot_001 = cls._make_pallet(
            cls.product_lot,
            30,
            owner=cls.alpha,
            expiry_date=date(2027, 3, 1),
            lot=cls.lot_001,
            name="L01",
        )
        cls.pallet_lot_002 = cls._make_pallet(
            cls.product_lot,
            30,
            owner=cls.alpha,
            expiry_date=date(2027, 9, 1),
            lot=cls.lot_002,
            name="L02",
        )
        cls.coordinator = cls._make_user(
            "coordinateur.083", ["wms_security.group_coordinateur_logistique"]
        )
        cls.receptionist = cls._make_user(
            "receptionniste.083", ["wms_security.group_cariste"]
        )

    # ------------------------------------------------------------------
    # Fabriques
    # ------------------------------------------------------------------
    @classmethod
    def _make_user(cls, login, group_xmlids):
        groups = [cls.env.ref("base.group_user").id]
        groups += [cls.env.ref(xmlid).id for xmlid in group_xmlids]
        return cls.env["res.users"].create(
            {
                "name": login,
                "login": login,
                "email": "%s@example.org" % login,
                "group_ids": [(6, 0, groups)],
                "company_ids": [(6, 0, [cls.env.company.id])],
                "company_id": cls.env.company.id,
            }
        )

    def _row(self, product_ref, qty, lot="", dlc="", pallet=""):
        return ["REF-083", product_ref, "", qty, "carton", pallet, lot, dlc]

    def _prepared_picking(self, rows, owner=None):
        """Demande importée → picking généré → réservé, quantités servies."""
        request = self._make_request(owner=owner)
        self._import(request, [list(HEADER)] + rows)
        picking = request.action_generate_picking()
        # Ces tests font d'un manque un écart : sur une sortie 3PL qui fait des
        # reliquats, le manque part au reliquat sans écart (CDC v3 §7.2,
        # test_outbound_auto_backorder.py). Sans reliquat, il reste un écart.
        picking.picking_type_id.create_backorder = "never"
        picking.action_assign()
        picking.move_ids.picked = True
        return request, picking

    def _validate(self, picking):
        # TASK-104 : ces tests portent sur le contrôle au chargement,
        # pas sur le scan bloquant (prouvé par ses propres tests dans
        # test_wms_scan_enforce.py) ; `_prepared_picking` ne scanne pas, donc
        # la garde du scan refuserait la validation avant le contrôle.
        # On scanne donc pour de vrai — `barcode_scanned`, le signal qu'un
        # magasinier produit — plutôt que de forcer l'état calculé qu'il
        # dérive : forcer `barcode_scan_state` masquerait une régression du
        # calcul `barcode_scanned -> done` dans toute cette classe, y compris
        # dans les tests de points de contrôle qui, eux, scannent honnêtement.
        picking.move_line_ids.write({"barcode_scanned": True})
        return picking.with_context(skip_backorder=True).button_validate()

    def _open_discrepancies(self, picking):
        return picking.wms_loading_discrepancy_ids.filtered(
            lambda gap: gap.state == "open"
        )

    def _render_bl(self, picking):
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_delivery_note", picking.ids
        )
        return html.decode() if isinstance(html, bytes) else html

    def _run_from_list(self, picking, user=None):
        wizard = (
            self.env["wms.loading.control.wizard"]
            .with_user(user or self.receptionist)
            .create({"picking_id": picking.id})
        )
        return wizard.action_run()

    def test_loading_control_list_new_runs_existing_comparison(self):
        view = self.env.ref("wms_scan_enforce.wms_loading_discrepancy_view_list")
        arch = etree.fromstring(view.arch_db.encode())
        buttons = arch.xpath("./header/button[@string='New'][@display='always']")
        self.assertEqual(len(buttons), 1)
        self.assertEqual(arch.get("create"), "0")
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        action = self._run_from_list(picking)
        self.assertEqual(action["res_model"], "wms.loading.discrepancy")
        self.assertEqual(action["domain"], [("picking_id", "=", picking.id)])
        gap = self._open_discrepancies(picking)
        self.assertEqual(gap.mapped("dimension"), ["quantity"])
        self.assertEqual((gap.requested_value, gap.loaded_value), ("10", "9"))

    def test_loading_control_list_new_accepts_validated_exit(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        action = self._run_from_list(picking)
        self.assertEqual(action["tag"], "display_notification")
        self.assertFalse(picking.wms_loading_discrepancy_ids)

    def test_loading_control_list_new_refuses_exit_without_request(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            }
        )
        with self.assertRaisesRegex(UserError, "n'est rattaché à aucune demande"):
            self._run_from_list(picking)
        self.assertFalse(picking.wms_loading_discrepancy_ids)

    def test_loading_control_list_new_requires_stock_user(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        outsider = self._make_user("outside.loading.control", [])
        with self.assertRaises(AccessError):
            self._run_from_list(picking, user=outsider)

    # ------------------------------------------------------------------
    # Le cas nominal — rien ne doit changer quand tout correspond
    # ------------------------------------------------------------------
    def test_matching_load_validates_without_any_gap(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.wms_loading_discrepancy_ids)

    def test_open_pallet_is_not_a_gap(self):
        """Une palette entamée fait diverger cartons et palettes.

        10 cartons pris sur une palette de 50 : le compte de cartons et le
        compte de palettes ne se ressemblent pas, et c'est le cas nominal.
        """
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        self.assertFalse(self._open_discrepancies(picking))
        self._validate(picking)
        self.assertEqual(picking.state, "done")

    def test_missing_dlc_on_both_sides_is_not_a_gap(self):
        """Une DLC absente des deux côtés n'est pas un écart."""
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        self.assertFalse(picking.wms_outbound_request_id.line_ids.expiry_date)
        self.assertFalse(
            self._open_discrepancies(picking).filtered(
                lambda gap: gap.dimension == "expiry"
            )
        )

    # ------------------------------------------------------------------
    # FLOW-090 — l'écart bloque, puis se traite
    # ------------------------------------------------------------------
    def test_flow_090_quantity_gap_blocks_validation(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        with self.assertRaises(UserError) as ctx:
            self._validate(picking)
        message = str(ctx.exception)
        self.assertIn(picking.name, message)
        self.assertIn("Quantité", message)
        # La garde ne fait que lire : c'est l'écran de contrôle qui
        # matérialise les écarts, une validation qui lève défaisant de toute
        # façon ce qu'elle aurait écrit.
        gaps = picking._wms_refresh_loading_discrepancies()
        self.assertEqual(gaps.mapped("dimension"), ["quantity"])
        self.assertEqual(gaps.requested_value, "10")
        self.assertEqual(gaps.loaded_value, "9")

    def test_flow_090_accepted_gap_unblocks_and_is_traced(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        with self.assertRaises(UserError):
            self._validate(picking)
        gap = picking._wms_refresh_loading_discrepancies()
        gap.with_user(self.coordinator).write(
            {"acceptance_reason": "Accord client pour 9 cartons."}
        )
        gap.with_user(self.coordinator).action_accept()
        self.assertEqual(gap.state, "accepted")
        self.assertEqual(gap.accepted_by_id, self.coordinator)
        self.assertTrue(gap.accepted_datetime)
        self._validate(picking)
        self.assertEqual(picking.state, "done")

    def test_acceptance_is_recorded_in_the_gap_chatter(self):
        """La fiche de l'écart affiche son fil de discussion, et l'acceptation
        y laisse son auteur : le changement d'état est suivi."""
        arch = self.env["wms.loading.discrepancy"].get_views([(False, "form")])
        self.assertIn("<chatter", arch["views"]["form"]["arch"])
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        gap = picking._wms_refresh_loading_discrepancies()
        # Le suivi d'Odoo ne trace pas un enregistrement créé dans la même
        # transaction : chaque « requête » se termine ici par son précommit.
        self.env.flush_all()
        self.env.cr.flush()
        gap.with_user(self.coordinator).write(
            {"acceptance_reason": "Accord client pour 9 cartons."}
        )
        gap.with_user(self.coordinator).action_accept()
        self.env.flush_all()
        self.env.cr.flush()
        tracked = self.env["mail.message"].search(
            [
                ("model", "=", "wms.loading.discrepancy"),
                ("res_id", "=", gap.id),
                ("body", "ilike", "Accepté"),
            ]
        )
        self.assertEqual(len(tracked), 1)
        self.assertEqual(tracked.author_id, self.coordinator.partner_id)

    def test_acceptance_follows_the_exploitation_levels(self):
        """Le Coordinateur accepte, le Responsable logistique aussi par la
        chaîne des niveaux ; l'Opérateur et le Chef d'équipe non."""
        for level, allowed in {
            "wms_security.group_cariste": False,
            "wms_security.group_chef_equipe": False,
            "wms_security.group_coordinateur_logistique": True,
            "wms_security.group_responsable_logistique": True,
        }.items():
            user = self._make_user(f"accept.{level.split('.')[1]}", [level])
            self.assertEqual(user.has_group(ACCEPT_GROUP), allowed, level)

    def test_acceptance_requires_a_reason(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        gap = picking._wms_refresh_loading_discrepancies()
        with self.assertRaises(UserError):
            gap.with_user(self.coordinator).action_accept()

    def test_unprivileged_user_cannot_accept_a_gap(self):
        """L'opérateur constate l'écart, il ne l'accepte pas."""
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        gap = picking._wms_refresh_loading_discrepancies()
        self.assertFalse(self.receptionist.has_group(ACCEPT_GROUP))
        gap.with_user(self.receptionist).write({"acceptance_reason": "Je constate."})
        with self.assertRaises(AccessError):
            gap.with_user(self.receptionist).action_accept()
        self.assertEqual(gap.state, "open")

    def test_revoked_acceptance_blocks_again(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        gap = picking._wms_refresh_loading_discrepancies()
        gap.acceptance_reason = "Accord client."
        gap.with_user(self.coordinator).action_accept()
        gap.with_user(self.coordinator).action_revoke_acceptance()
        self.assertEqual(gap.state, "open")
        self.assertFalse(gap.accepted_by_id)
        with self.assertRaises(UserError):
            self._validate(picking)

    def test_unprivileged_user_cannot_revoke_an_acceptance(self):
        """Annuler l'acceptation relève du même droit que l'accepter : le
        cariste, qui a l'écriture sur l'écart, ne rouvre pas la décision du
        coordinateur."""
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        gap = picking._wms_refresh_loading_discrepancies()
        gap.acceptance_reason = "Accord client."
        gap.with_user(self.coordinator).action_accept()
        self.assertFalse(self.receptionist.has_group(ACCEPT_GROUP))
        with self.assertRaisesRegex(AccessError, "même droit que l'accepter"):
            gap.with_user(self.receptionist).action_revoke_acceptance()
        self.assertEqual(gap.state, "accepted")
        self.assertEqual(gap.accepted_by_id, self.coordinator)

    def test_acceptance_does_not_cover_a_later_larger_gap(self):
        """Accepter 9 sur 10 n'autorise pas à en charger 5."""
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        gap = picking._wms_refresh_loading_discrepancies()
        gap.acceptance_reason = "Accord client pour 9."
        gap.with_user(self.coordinator).action_accept()
        picking.move_line_ids[0].qty_picked = 5
        with self.assertRaises(UserError):
            self._validate(picking)
        self.assertEqual(
            picking._wms_refresh_loading_discrepancies().loaded_value, "5"
        )
        self.assertEqual(gap.state, "resolved")

    def test_state_and_identity_are_never_written_directly(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        gap = picking._wms_refresh_loading_discrepancies()
        for vals in (
            {"state": "accepted"},
            {"accepted_by_id": self.coordinator.id},
            {"dimension": "lot"},
        ):
            with self.assertRaises(UserError):
                gap.write(vals)

    def test_internal_flag_alone_never_confers_the_right_to_accept(self):
        """Le drapeau interne est dans le contexte, donc il est fourni par
        l'appelant : un utilisateur peut le poser lui-même en RPC.

        S'il suffisait à ouvrir les champs de décision, le cariste qui a
        chargé accepterait son propre écart et se délivrerait le BL — la
        séparation des rôles ne tiendrait plus qu'à la bonne volonté du client
        RPC. Le droit se vérifie donc aussi à l'écriture, pas seulement dans
        ``action_accept``.
        """
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        gap = picking._wms_refresh_loading_discrepancies()
        self.assertFalse(self.receptionist.has_group(ACCEPT_GROUP))
        forged = gap.with_user(self.receptionist).with_context(
            **{INTERNAL_WRITE_KEY: True}
        )
        with self.assertRaises(AccessError):
            forged.write(
                {
                    "state": "accepted",
                    "acceptance_reason": "Contourné.",
                    "accepted_by_id": self.receptionist.id,
                    "accepted_datetime": fields.Datetime.now(),
                }
            )
        self.assertEqual(gap.state, "open")
        self.assertFalse(gap.accepted_by_id)
        # Et le blocage du contrôle au chargement tient toujours.
        with self.assertRaises(UserError):
            self._validate(picking)

    def test_context_defaults_never_decide_a_new_gap(self):
        """Odoo remplit les champs absents depuis les clés ``default_`` du
        contexte : le contrôle de chargement lancé par un cariste avec une
        décision dans son contexte constate l'écart, à décider."""
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        picking.with_user(self.receptionist).with_context(
            default_state="accepted",
            default_accepted_by_id=self.receptionist.id,
            default_accepted_datetime=fields.Datetime.now(),
            default_acceptance_reason="Contourné.",
        ).action_wms_loading_control()
        gap = picking.wms_loading_discrepancy_ids
        self.assertEqual(gap.mapped("state"), ["open"])
        self.assertFalse(gap.accepted_by_id)
        self.assertFalse(gap.accepted_datetime)
        self.assertFalse(gap.acceptance_reason)
        with self.assertRaises(UserError):
            self._validate(picking)

    def test_personal_defaults_never_decide_a_new_gap(self):
        """Une valeur par défaut personnelle (``ir.default``) du cariste ne
        décide pas davantage l'écart : il naît ouvert, sans motif ni auteur.

        Sans droit de création sur l'écart, le cariste ne peut poser lui-même
        ces valeurs : elles le sont pour lui, comme le ferait un administrateur.
        """
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        defaults = self.env["ir.default"].sudo()
        user_id = self.receptionist.id
        for name, value in (
            ("state", "accepted"),
            ("accepted_by_id", user_id),
            ("accepted_datetime", fields.Datetime.now()),
            ("acceptance_reason", "Contourné."),
        ):
            defaults.set("wms.loading.discrepancy", name, value, user_id=user_id)
        picking.with_user(self.receptionist).action_wms_loading_control()
        gap = picking.wms_loading_discrepancy_ids
        self.assertEqual(gap.mapped("state"), ["open"])
        self.assertFalse(gap.accepted_by_id)
        self.assertFalse(gap.accepted_datetime)
        self.assertFalse(gap.acceptance_reason)
        with self.assertRaises(UserError):
            self._validate(picking)

    def test_a_context_flag_never_rewrites_an_accepted_gap(self):
        """Une acceptation couvre l'écart exact présenté au coordinateur.

        Le contexte vient de l'appelant : un cariste qui y pose la clé interne
        (``True``, ``1`` ou ``"1"``, tout ce que JSON transporte) ne réécrit
        pas la valeur chargée, la dimension ni le bon d'un écart accepté — sans
        quoi une seule acceptation couvrirait n'importe quel écart.
        """
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        _request2, other = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        gap = picking._wms_refresh_loading_discrepancies()
        gap.with_user(self.coordinator).write(
            {"acceptance_reason": "Accord client pour 9 cartons."}
        )
        gap.with_user(self.coordinator).action_accept()
        key = gap._wms_match_key()
        for forged_value in (True, 1, "1"):
            forged = gap.with_user(self.receptionist).with_context(
                **{INTERNAL_WRITE_KEY: forged_value}
            )
            for vals in (
                {"loaded_value": "1"},
                {"dimension": "product"},
                {"picking_id": other.id},
            ):
                with self.assertRaises(UserError):
                    forged.write(vals)
        gap.invalidate_recordset()
        self.assertEqual(gap._wms_match_key(), key)
        self.assertEqual(gap.picking_id, picking)
        self.assertEqual(gap.state, "accepted")

    # ------------------------------------------------------------------
    # Les six dimensions, une à une
    # ------------------------------------------------------------------
    def test_flow_091_lot_gap_at_equal_quantity(self):
        """LOT-002 demandé, LOT-001 chargé, quantité juste : écart de lot."""
        _request, picking = self._prepared_picking(
            [self._row("PL-083", 10, lot="LOT-002")]
        )
        line = picking.move_line_ids[0]
        self.assertEqual(line.lot_id, self.lot_002)
        # Le cariste charge la mauvaise palette : `restrict_lot_id` est la
        # contrainte de réservation, pas la trace de la demande — celle-ci
        # vit sur la ligne de demande, et c'est elle qui reste opposable.
        picking.move_ids.restrict_lot_id = False
        line.lot_id = self.lot_001
        line.package_id = self.pallet_lot_001.package_id
        gaps = picking._wms_refresh_loading_discrepancies()
        lot_gaps = gaps.filtered(lambda gap: gap.dimension == "lot")
        self.assertTrue(lot_gaps, "l'écart de lot doit être détecté")
        self.assertEqual(lot_gaps.requested_value, "LOT-002")
        self.assertEqual(lot_gaps.loaded_value, "LOT-001")
        with self.assertRaises(UserError):
            self._validate(picking)

    def test_expiry_gap_is_detected(self):
        _request, picking = self._prepared_picking(
            [self._row("PL-083", 10, lot="LOT-001", dlc="2028-01-31")]
        )
        gaps = picking._wms_refresh_loading_discrepancies()
        expiry_gaps = gaps.filtered(lambda gap: gap.dimension == "expiry")
        self.assertTrue(expiry_gaps, "la DLC chargée diverge de la DLC demandée")
        self.assertEqual(expiry_gaps.requested_value, "2028-01-31")
        self.assertIn("2027-03-01", expiry_gaps.loaded_value)

    def test_product_gap_is_detected_on_an_unrequested_move(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "picking_type_id": picking.picking_type_id.id,
                "product_id": self.product_b.id,
                "product_uom_qty": 3,
                "location_id": picking.location_id.id,
                "location_dest_id": picking.location_dest_id.id,
            }
        )
        gaps = picking._wms_refresh_loading_discrepancies()
        product_gaps = gaps.filtered(lambda gap: gap.dimension == "product")
        self.assertTrue(product_gaps, "un article non demandé est un écart")
        self.assertIn(self.product_b.display_name, product_gaps.loaded_value)

    def test_carton_gap_when_the_load_is_not_traced_on_a_pallet(self):
        """Tout carton chargé doit sortir d'une palette identifiée."""
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].package_id = False
        gaps = picking._wms_refresh_loading_discrepancies()
        carton_gaps = gaps.filtered(lambda gap: gap.dimension == "carton")
        self.assertTrue(carton_gaps)
        self.assertEqual(carton_gaps.loaded_value, "0")

    def test_pallet_gap_when_the_pallet_count_differs(self):
        """FLOW-090 : la demande porte deux palettes, une seule est chargée."""
        _request, picking = self._prepared_picking([self._row("PA-082", 60)])
        line = picking.wms_outbound_request_id.line_ids
        self.assertEqual(len(line.proposed_pallet_ids), 2)
        # Le cariste ne charge qu'une palette : 50 cartons au lieu de 60.
        moves_lines = picking.move_line_ids
        moves_lines[1:].unlink()
        moves_lines[0].qty_picked = 50
        gaps = picking._wms_refresh_loading_discrepancies()
        pallet_gaps = gaps.filtered(lambda gap: gap.dimension == "pallet")
        self.assertTrue(pallet_gaps)
        self.assertEqual(pallet_gaps.requested_value, "2")
        self.assertEqual(pallet_gaps.loaded_value, "1")

    def test_two_move_lines_on_one_pallet_are_one_pallet(self):
        """Deux lignes tirées du même colis ne font pas deux palettes.

        C'est le cas courant d'une palette multi-lots : compter les lignes
        plutôt que les palettes bloquerait un chargement conforme.
        """
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        first = picking.move_line_ids[0]
        first.quantity = 5
        first.qty_picked = 5
        first.copy({"quantity": 5, "qty_picked": 5})
        self.assertEqual(len(picking.move_line_ids), 2)
        self.assertEqual(len(picking.move_line_ids.mapped("package_id")), 1)
        self.assertFalse(picking._wms_refresh_loading_discrepancies())

    def test_a_reserved_line_nobody_took_is_not_loaded(self):
        """Deux lignes réservées de 5 cartons, une seule prise au scan : la
        validation d'Odoo supprime l'autre (``stock.move._action_done``). Le
        chargement est de 5 pour 10 demandés, pas de 10 (relecture du
        1er novembre 2026)."""
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        first = picking.move_line_ids[0]
        first.quantity = 5
        second = first.copy({"quantity": 5})
        first.qty_picked = 5
        # Comme l'écran de scan : la ligne prise seule est « prélevée ».
        second.picked = False
        self.assertEqual(picking.move_line_ids.mapped("picked"), [True, False])
        gaps = picking._wms_refresh_loading_discrepancies()
        quantity_gaps = gaps.filtered(lambda gap: gap.dimension == "quantity")
        self.assertTrue(quantity_gaps, "la ligne non prise ne sort pas")
        self.assertEqual(quantity_gaps.loaded_value, "5")

    def test_named_pallet_reference_must_be_loaded(self):
        _request, picking = self._prepared_picking(
            [self._row("PL-083", 10, lot="LOT-001", pallet=self.pallet_lot_001.name)]
        )
        # L'import refuse une palette qui ne porte pas le lot demandé : l'écart
        # se provoque après la réservation, comme au chargement réel.
        line = picking.move_line_ids[0]
        picking.move_ids.restrict_lot_id = False
        line.lot_id = self.lot_002
        line.package_id = self.pallet_lot_002.package_id
        gaps = picking._wms_refresh_loading_discrepancies()
        pallet_gaps = gaps.filtered(lambda gap: gap.dimension == "pallet")
        self.assertTrue(pallet_gaps, "la palette nommée par le client est opposable")
        self.assertEqual(pallet_gaps.requested_value, self.pallet_lot_001.name)

    def test_pallet_named_by_its_client_reference_and_loaded_is_no_gap(self):
        """Le fichier nomme la palette par la référence du client : l'import
        la résout, le chargement de cette palette ne fait pas d'écart."""
        self.pallet_lot_001.client_ref = "CLI-L01-473"
        _request, picking = self._prepared_picking(
            [self._row("PL-083", 10, lot="LOT-001", pallet="CLI-L01-473")]
        )
        self.assertEqual(
            picking.move_line_ids.package_id, self.pallet_lot_001.package_id
        )
        gaps = picking._wms_refresh_loading_discrepancies()
        self.assertFalse(gaps.filtered(lambda gap: gap.dimension == "pallet"))

    def test_pallet_named_by_its_client_reference_loaded_with_another_is_a_gap(self):
        self.pallet_lot_001.client_ref = "CLI-L01-473"
        _request, picking = self._prepared_picking(
            [self._row("PL-083", 10, lot="LOT-001", pallet="CLI-L01-473")]
        )
        line = picking.move_line_ids[0]
        picking.move_ids.restrict_lot_id = False
        line.lot_id = self.lot_002
        line.package_id = self.pallet_lot_002.package_id
        gaps = picking._wms_refresh_loading_discrepancies()
        pallet_gaps = gaps.filtered(lambda gap: gap.dimension == "pallet")
        self.assertTrue(pallet_gaps)
        self.assertEqual(pallet_gaps.requested_value, self.pallet_lot_001.name)

    def test_imposed_pallet_loaded_with_another_pallet_is_a_gap(self):
        """Le scan de sortie accepte une palette libre de l'article : chargée
        avec la palette imposée sur la même ligne, elle reste un écart."""
        _request, picking = self._prepared_picking(
            [self._row("PL-083", 10, lot="LOT-001", pallet=self.pallet_lot_001.name)]
        )
        picking.move_ids.restrict_lot_id = False
        first = picking.move_line_ids[0]
        first.quantity = 5
        first.qty_picked = 5
        first.copy(
            {
                "quantity": 5,
                "qty_picked": 5,
                "lot_id": self.lot_002.id,
                "package_id": self.pallet_lot_002.package_id.id,
            }
        )
        gaps = picking._wms_refresh_loading_discrepancies()
        pallet_gaps = gaps.filtered(lambda gap: gap.dimension == "pallet")
        self.assertTrue(pallet_gaps, "une autre palette que l'imposée est chargée")
        self.assertEqual(pallet_gaps.requested_value, self.pallet_lot_001.name)
        self.assertIn(self.pallet_lot_002.name, pallet_gaps.loaded_value)

    def test_several_gaps_on_one_line_are_all_listed(self):
        _request, picking = self._prepared_picking(
            [self._row("PL-083", 10, lot="LOT-002", dlc="2028-01-31")]
        )
        line = picking.move_line_ids[0]
        picking.move_ids.restrict_lot_id = False
        line.lot_id = self.lot_001
        line.package_id = self.pallet_lot_001.package_id
        line.qty_picked = 8
        gaps = picking._wms_refresh_loading_discrepancies()
        self.assertEqual(
            set(gaps.mapped("dimension")), {"quantity", "lot", "expiry"}
        )

    # ------------------------------------------------------------------
    # INV-131 — le BL porte le chargé, et signale l'écart accepté
    # ------------------------------------------------------------------
    def test_delivery_note_shows_the_loaded_quantity_and_the_accepted_gap(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        gap = picking._wms_refresh_loading_discrepancies()
        gap.acceptance_reason = "Accord client pour 9 cartons."
        gap.with_user(self.coordinator).action_accept()
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        html = self._render_bl(picking)
        self.assertIn("Écarts au chargement acceptés", html)
        self.assertIn("Accord client pour 9 cartons.", html)
        self.assertIn("9", html)
        self.assertEqual(picking.move_ids.quantity, 9)

    # ------------------------------------------------------------------
    # Régressions — le périmètre du blocage
    # ------------------------------------------------------------------
    def test_picking_without_request_is_never_compared(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.shelf.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": self.alpha.id,
                "owner_id": self.alpha.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product_a.id,
                            "product_uom_qty": 5,
                            "location_id": self.shelf.id,
                            "location_dest_id": self.customer_loc.id,
                        },
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.picked = True
        self.assertFalse(picking._wms_loading_reference())
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.wms_loading_discrepancy_ids)

    def test_a_second_picking_of_the_same_request_is_not_compared(self):
        """Le reliquat porte le lien, mais la référence est le picking d'origine.

        Comparer un reliquat à la demande entière signalerait comme manquant
        tout ce que le premier chargement a déjà emporté — un blocage à quai
        pour une préparation pourtant conforme.
        """
        request, picking = self._prepared_picking([self._row("PA-082", 10)])
        backorder = picking.copy({"wms_outbound_request_id": request.id})
        self.assertEqual(backorder.wms_outbound_request_id, request)
        self.assertFalse(backorder._wms_loading_reference())

    def test_list_loading_selector_excludes_request_backorder(self):
        # Hors société 3PL : le reliquat d'une sortie 3PL, lui, se compare au
        # reste de la demande (test_outbound_auto_backorder).
        self.env.company.wms_3pl = False
        request, picking = self._prepared_picking([self._row("PA-082", 10)])
        backorder = picking._create_backorder_picking()
        self.assertEqual(backorder.backorder_id, picking)
        self.assertEqual(backorder.wms_outbound_request_id, request)
        view = self.env.ref("wms_scan_enforce.view_wms_loading_control_wizard_form")
        arch = etree.fromstring(view.arch_db.encode())
        field = arch.xpath(".//field[@name='picking_id']")[0]
        domain = ast.literal_eval(field.get("domain"))
        eligible = self.env["stock.picking"].search(
            domain + [("id", "in", (picking | backorder).ids)]
        )
        self.assertEqual(eligible, picking)
        wizard = self.env["wms.loading.control.wizard"].create(
            {"picking_id": backorder.id}
        )
        with self.assertRaisesRegex(UserError, "n'est rattaché à aucune demande"):
            wizard.action_run()

    def test_a_request_that_produced_a_picking_can_never_be_cancelled(self):
        """Le cas « demande annulée après préparation » est structurellement
        impossible : ``action_cancel`` le refuse (TASK-082). La comparaison
        n'a donc jamais de référence orpheline."""
        request, _picking = self._prepared_picking([self._row("PA-082", 10)])
        with self.assertRaises(UserError):
            request.action_cancel()

    # ------------------------------------------------------------------
    # Le scan bloquant seul, sans point de contrôle (décision de Rachid du
    # 12 novembre 2026)
    # ------------------------------------------------------------------
    def test_an_armed_exit_with_an_unscanned_line_is_refused(self):
        """C4, I1 : la ligne non scannée refuse la validation, même message."""
        self.picking_type_out.wms_scan_required = True
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        self.assertTrue(picking._wms_exit_scan_required())
        products = ", ".join(
            picking._wms_leaving_lines().mapped("product_id.display_name")
        )
        with self.assertRaises(UserError) as ctx:
            picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(
            str(ctx.exception),
            "Impossible de valider le bon de sortie '%s' : les lignes suivantes "
            "n'ont pas été scannées : %s. Veuillez scanner tous les articles "
            "avant de valider la sortie." % (picking.name, products),
        )
        self.assertNotEqual(picking.state, "done")

    def test_a_scanned_armed_exit_validates_without_any_confirmation(self):
        """Q1 : plus aucun point ni confirmation ; scanné, le bon part."""
        self.assertNotIn("wms_scan_point", self.picking_type_out._fields)
        for name in (
            "wms_scan_handler_user_id",
            "wms_scan_handler_datetime",
            "wms_scan_receptionist_user_id",
            "wms_scan_receptionist_datetime",
            "action_wms_confirm_scan_handler",
            "action_wms_confirm_scan_receptionist",
            "_wms_confirm_scan_point",
        ):
            self.assertFalse(hasattr(self.env["stock.picking"], name), name)
        self.picking_type_out.wms_scan_required = True
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        self._validate(picking)
        self.assertEqual(picking.state, "done")

    # ------------------------------------------------------------------
    # Le bouton « Comparer à la demande client »
    # ------------------------------------------------------------------
    # Recette du 29 octobre 2026 : sans écart, le bouton quittait le bon
    # pour une liste d'écarts vide (guide du client, fiche C.5).
    def _assert_stays_on_picking(self, action, picking):
        """Rien à traiter : une notification, puis la fermeture d'action, que le
        client web suit en rechargeant la fiche du bon."""
        self.assertEqual(action["type"], "ir.actions.client")
        self.assertEqual(action["tag"], "display_notification")
        params = action["params"]
        self.assertEqual(params["type"], "success")
        self.assertIn(picking.name, params["message"])
        self.assertIn(picking.wms_outbound_request_id.name, params["message"])
        self.assertEqual(params["next"], {"type": "ir.actions.act_window_close"})

    def test_compare_without_gap_stays_on_the_picking(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        action = picking.action_wms_loading_control()
        self._assert_stays_on_picking(action, picking)
        self.assertFalse(picking.wms_loading_discrepancy_ids)

    def test_compare_with_an_open_gap_opens_the_gap_list(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        action = picking.action_wms_loading_control()
        self.assertEqual(action["type"], "ir.actions.act_window")
        self.assertEqual(action["res_model"], "wms.loading.discrepancy")
        self.assertEqual(action["view_mode"], "list,form")
        self.assertEqual(action["domain"], [("picking_id", "=", picking.id)])
        self.assertEqual(action["context"], {"default_picking_id": picking.id})
        self.assertEqual(
            self._open_discrepancies(picking).mapped("dimension"), ["quantity"]
        )

    def test_compare_after_correction_stays_on_the_picking(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        picking.action_wms_loading_control()
        gap = self._open_discrepancies(picking)
        self.assertTrue(gap)
        picking.move_line_ids[0].qty_picked = 10
        action = picking.action_wms_loading_control()
        self._assert_stays_on_picking(action, picking)
        self.assertEqual(gap.state, "resolved")

    def test_compare_with_only_accepted_gaps_stays_on_the_picking(self):
        _request, picking = self._prepared_picking([self._row("PA-082", 10)])
        picking.move_line_ids[0].qty_picked = 9
        picking.action_wms_loading_control()
        gap = self._open_discrepancies(picking)
        gap.with_user(self.coordinator).write(
            {"acceptance_reason": "Accord client pour 9 cartons."}
        )
        gap.with_user(self.coordinator).action_accept()
        action = picking.action_wms_loading_control()
        self._assert_stays_on_picking(action, picking)
        self.assertEqual(gap.state, "accepted")

    def test_compare_notice_reads_in_french(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        request, picking = self._prepared_picking([self._row("PA-082", 10)])
        action = picking.with_context(lang="fr_FR").action_wms_loading_control()
        self.assertEqual(action["params"]["title"], "Contrôle au chargement")
        self.assertEqual(
            action["params"]["message"],
            f"Aucun écart à traiter entre la demande {request.name} et le "
            f"chargement de {picking.name}.",
        )
