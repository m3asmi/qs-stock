# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'arrivée du camion laisse la réception annoncée prête au scan.

Le bouton de scan (stock_barcodes) ne paraît que sur une réception
confirmée : l'arrivée confirme donc la réception quand elle le peut. Une
confirmation refusée (la valeur déclarée de ``wms_reception_valuation``, par
exemple) n'annule pas l'arrivée : la fiche de contrôle reste, la réception
reste en brouillon et l'opérateur lit ce qu'il doit compléter.
"""

from datetime import date, datetime

from lxml import etree

from odoo.exceptions import ValidationError
from odoo.tests import Form, tagged
from odoo.tools.safe_eval import safe_eval

from odoo.addons.wms_reception_listing.tests.common import (
    ReceptionListingCase,
    make_xlsx,
)

HEADER = [
    "client_ref", "product_ref", "designation", "quantity", "pallet_ref",
    "cartons/palette", "lot", "dlc", "valeur declaree",
]


@tagged("post_install", "-at_install")
class TestReceptionArrival(ReceptionListingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.carrier = cls.env["res.partner"].create({"name": "Arrivée Transporteur"})

    def _announced(self, values=(1000, 800)):
        rows = [
            HEADER,
            ["AR-1", "PA-001", "Produit A", 60, "PAL-AR-1", 60, "L-AR1", date(2027, 3, 31),
             values[0]],
            ["AR-2", "PB-002", "Produit B", 48, "PAL-AR-2", 48, "L-AR2", date(2027, 2, 28),
             values[1]],
        ]
        listing = self._import(make_xlsx(rows), "arrival.xlsx")
        listing.action_confirm()
        picking = listing.picking_id
        self.assertEqual(picking.state, "draft", "annoncée, pas encore à faire")
        return picking

    def _register_arrival(self, picking):
        action = picking.action_wms_register_arrival()
        form = Form(self.env["wms.reception.arrival"].with_context(**action["context"]))
        form.truck_plate = "12345-A-6"
        form.carrier_id = self.carrier
        form.arrival_datetime = datetime(2026, 10, 19, 8, 0)
        return form.save().action_register()

    def test_arrival_makes_the_reception_ready_to_scan(self):
        picking = self._announced()
        action = self._register_arrival(picking)
        self.assertIn(picking.state, ("confirmed", "assigned"))
        control = picking.wms_reception_control_ids
        self.assertEqual(len(control), 1)
        self.assertEqual(action["res_model"], "wms.reception.control")
        self.assertEqual(action["res_id"], control.id, "la fiche s'ouvre")

    def test_refused_confirmation_keeps_the_arrival(self):
        picking = self._announced()

        def refuse(pickings):
            raise ValidationError("Saisissez la valeur déclarée de la réception.")

        # Le refus réel vient d'un module optionnel (wms_reception_valuation) ;
        # sa garde est remplacée ici par un refus de même nature.
        self.patch(type(picking), "action_confirm", refuse)
        action = self._register_arrival(picking)

        self.assertEqual(picking.state, "draft")
        control = picking.wms_reception_control_ids
        self.assertEqual(len(control), 1, "l'arrivée reste enregistrée")
        self.assertEqual(control.truck_plate, "12345-A-6")
        self.assertEqual(action["tag"], "display_notification")
        params = action["params"]
        self.assertEqual(params["type"], "warning")
        self.assertTrue(params["sticky"])
        self.assertIn("Saisissez la valeur déclarée de la réception.", params["message"])
        self.assertIn("Mark as To Do", params["message"])
        self.assertEqual(params["next"]["res_model"], "wms.reception.control")
        self.assertEqual(params["next"]["res_id"], control.id)
        self._assert_client_can_open(params["next"])

    def _assert_client_can_open(self, action):
        """L'action suivante d'une notification n'est pas nettoyée par le serveur.

        Le client web l'exécute telle quelle : ``_preprocessAction``
        (web/static/src/webclient/actions/action_plugin.js) lit
        ``action.views.map(...)`` ; sans ``views``, « Oups ! » s'ouvre.
        """
        self.assertEqual(action["type"], "ir.actions.act_window")
        self.assertEqual(action["views"], [(False, "form")])

    def test_zero_demand_wizard_keeps_the_arrival_and_says_why(self):
        picking = self._announced()

        def zero_demand(pickings):
            # Hors test, Odoo rend cet assistant sans confirmer quand une ligne
            # est à quantité zéro (contrôle sauté pendant les tests).
            return {"type": "ir.actions.act_window", "res_model": "stock.picking"}

        self.patch(type(picking), "action_confirm", zero_demand)
        action = self._register_arrival(picking)

        self.assertEqual(picking.state, "draft")
        self.assertEqual(len(picking.wms_reception_control_ids), 1)
        self.assertEqual(action["tag"], "display_notification")
        self.assertIn("has no quantity", action["params"]["message"])

    def test_reception_without_line_asks_for_its_lines(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_in").id,
                "partner_id": self.owner.id,
            }
        )
        self.assertFalse(picking.move_ids)

        def refuse(pickings):
            raise ValidationError("Saisissez la valeur déclarée de la réception.")

        # Un refus d'un module optionnel (wms_reception_valuation) ne doit pas
        # masquer le manque de lignes.
        self.patch(type(picking), "action_confirm", refuse)
        action = self._register_arrival(picking)

        self.assertEqual(picking.state, "draft")
        self.assertEqual(len(picking.wms_reception_control_ids), 1)
        message = action["params"]["message"]
        self.assertIn("has no line yet", message)
        self.assertNotIn("has no quantity", message)
        # Le cas du parcours de démo : la notification s'affichait, et la
        # fiche suivante ouvrait « Oups ! » faute de ``views``.
        self.assertEqual(
            action["params"]["next"]["res_id"], picking.wms_reception_control_ids.id
        )
        self._assert_client_can_open(action["params"]["next"])

    def test_arrival_does_not_hide_other_errors(self):
        picking = self._announced()

        def crash(pickings):
            raise RuntimeError("panne")

        self.patch(type(picking), "action_confirm", crash)
        with self.assertRaises(RuntimeError):
            self._register_arrival(picking)

    # ------------------------------------------------------------------
    # Transporteur : jamais le contact d'un utilisateur interne (recette
    # client du 29 octobre 2026 : Entrée retenait « Administrator »).
    # ------------------------------------------------------------------
    def _carrier_choices(self, model, values=None):
        """Les contacts que la liste du champ propose, domaine de vue compris."""
        description = self.env[model].get_views([(False, "form")])["models"][model]
        domain = description["fields"]["carrier_id"].get("domain") or []
        if isinstance(domain, str):
            domain = safe_eval(domain, values or {})
        return self.env["res.partner"].search(domain)

    def test_carrier_is_never_an_internal_user(self):
        internal = self.env.ref("base.user_admin").partner_id
        portal = self.env["res.users"].create(
            {
                "name": "Transporteur portail",
                "login": "carrier_portal",
                "group_ids": [(6, 0, [self.env.ref("base.group_portal").id])],
            }
        ).partner_id
        for model, values in (
            ("wms.reception.arrival", None),
            ("wms.reception.control", {"company_id": self.env.company.id}),
        ):
            choices = self._carrier_choices(model, values)
            self.assertNotIn(internal, choices, model)
            self.assertIn(self.carrier, choices, model)
            self.assertIn(portal, choices, model)

    def test_arrival_wizard_in_french(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["wms_reception_control"], ["fr_FR"], overwrite=True
        )
        wizard = self.env["wms.reception.arrival"].with_context(lang="fr_FR")
        labels = {
            name: description["string"]
            for name, description in wizard.fields_get(
                ["picking_id", "truck_plate", "arrival_datetime", "carrier_id"],
                ["string"],
            ).items()
        }
        self.assertEqual(
            labels,
            {
                "picking_id": "Réception",
                "truck_plate": "Matriculation camion",
                "arrival_datetime": "Arrivée",
                "carrier_id": "Transporteur",
            },
        )
        arch = etree.fromstring(wizard.get_view(view_type="form")["arch"])
        self.assertEqual(
            arch.xpath("//footer/button[@special='cancel']/@string"), ["Annuler"]
        )
        self.assertEqual(
            arch.xpath("//footer/button[@name='action_register']/@string"),
            ["Enregistrer l'arrivée"],
        )

    # ------------------------------------------------------------------
    # Réception en brouillon à quai : le bandeau dit quoi saisir et quoi
    # cliquer (recette client du 29 octobre 2026, REC-00008 → WH/IN/00007).
    # ------------------------------------------------------------------
    def _require_declared_value(self):
        if "wms_valeur_declaree" not in self.env["stock.picking"]._fields:
            self.skipTest("wms_reception_valuation n'est pas installé")
        # Une société logistique 3PL exige la valeur déclarée.
        self.env.company.wms_3pl = True

    def test_draft_reception_at_dock_says_what_to_enter(self):
        self._require_declared_value()
        picking = self._announced(values=(0, 0))
        self._register_arrival(picking)
        self.assertEqual(picking.state, "draft", "la valeur manque : refus réel")
        self.assertEqual(picking.wms_reception_stage, "at_dock")
        self.assertEqual(picking.wms_reception_next_step, "make_ready")
        blocker = picking.wms_reception_ready_blocker
        pallets = picking.wms_pallet_ids
        self.assertEqual(len(pallets), 2)
        for pallet in pallets:
            self.assertIn(pallet.name, blocker)
        control = picking.wms_reception_control_ids
        self.assertEqual(control.pallet_value_blocker, blocker)
        action = control.action_open_reception_pallets()
        self.assertEqual(action["res_model"], "wms.pallet")

        picking.wms_pallet_ids.write({"declared_value": 1000.0})
        self.assertFalse(picking.wms_reception_ready_blocker)
        self.assertFalse(control.pallet_value_blocker)
        self.assertEqual(picking.wms_reception_next_step, "make_ready")

        picking.action_confirm()
        self.assertIn(picking.state, ("confirmed", "assigned"))
        self.assertEqual(picking.wms_reception_next_step, "finish_control")
        self.assertFalse(picking.wms_reception_ready_blocker)

    def test_draft_reception_names_the_one_pallet_without_value(self):
        self._require_declared_value()
        picking = self._announced(values=(1000, 0))
        self._register_arrival(picking)
        self.assertEqual(picking.state, "draft")
        blocker = picking.wms_reception_ready_blocker
        pallets = picking.wms_pallet_ids
        missing = pallets.filtered(lambda pallet: pallet.declared_value <= 0)
        valued = pallets - missing
        self.assertEqual(len(missing), 1)
        self.assertEqual(len(valued), 1)
        self.assertIn(missing.name, blocker)
        self.assertNotIn(valued.name, blocker)
        self.assertEqual(picking.wms_reception_control_ids.pallet_value_blocker, blocker)

        missing.declared_value = 800
        self.assertFalse(picking.wms_reception_ready_blocker)

    def test_sheet_opened_by_hand_leaves_a_draft_to_mark(self):
        """Une fiche créée par « Nouveau » ne confirme pas la réception."""
        picking = self._announced()
        self.env["wms.reception.control"].create(
            {
                "picking_id": picking.id,
                "owner_id": self.owner.id,
                "listing_id": picking.wms_reception_listing_id.id,
                "company_id": picking.company_id.id,
            }
        )
        self.assertEqual(picking.state, "draft")
        self.assertEqual(picking.wms_reception_next_step, "make_ready")
        self.assertFalse(
            picking.wms_reception_ready_blocker, "valeur portée par le listing"
        )

    def test_empty_unannounced_reception_keeps_finishing_the_sheet(self):
        """Sans ligne, les lignes naissent du contrôle à la validation."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_in").id,
                "partner_id": self.owner.id,
            }
        )
        self._register_arrival(picking)
        self.assertEqual(picking.state, "draft")
        self.assertEqual(picking.wms_reception_next_step, "finish_control")

    def test_draft_banner_in_english(self):
        # Texte source en anglais, comme les autres bandeaux « Next step » du
        # dépôt ; le français vient de i18n/fr.po.
        pickings = self.env["stock.picking"].with_context(lang="en_US")
        arch = etree.fromstring(pickings.get_view(view_type="form")["arch"])
        banner = arch.xpath(
            "//div[@invisible=\"wms_reception_next_step != 'make_ready'\"]"
        )
        self.assertEqual(len(banner), 1)
        text = " ".join(" ".join(banner[0].itertext()).split())
        self.assertIn("Next step:", text)
        self.assertIn('"Mark as To Do"', text)

    def test_draft_banner_in_french(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["wms_reception_control"], ["fr_FR"], overwrite=True
        )
        pickings = self.env["stock.picking"].with_context(lang="fr_FR")
        description = pickings.fields_get(["wms_reception_next_step"], ["selection"])
        steps = dict(description["wms_reception_next_step"]["selection"])
        self.assertEqual(steps["make_ready"], "Ouvrir la réception au scan")
        arch = etree.fromstring(pickings.get_view(view_type="form")["arch"])
        banner = arch.xpath(
            "//div[@invisible=\"wms_reception_next_step != 'make_ready'\"]"
        )
        self.assertEqual(len(banner), 1)
        text = " ".join(" ".join(banner[0].itertext()).split())
        self.assertIn("Étape suivante", text)
        self.assertIn("pas encore ouverte au scan", text)
        self.assertIn("« Marquer comme à faire »", text)
        self.assertTrue(
            banner[0].xpath(".//field[@name='wms_reception_ready_blocker']")
        )
        # La fiche de contrôle reste ouvrable à cette étape.
        button = arch.xpath("//header/button[@name='action_wms_control_reception']")[0]
        self.assertIn("make_ready", button.get("invisible"))
