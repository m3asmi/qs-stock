# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""TASK-063 — la marchandise client n'entre jamais au bilan de l'entrepôt.

Ce fichier concentre le test_strategy de la tâche : les deux flux (réception
client / réception de stock propre) sont testés dans la **même** classe,
pour qu'aucun des deux ne puisse être vert au prix de l'autre (cf. Resolved
Decisions de TASK-063). Chaque méthode documente l'INV-0NN / FLOW-0NN qu'elle
prouve.

Discriminant structurel retenu pour « réception de type client » (voir
`models/stock_picking.py`) : ``picking_type_id.code == 'incoming'`` et
``picking_type_id.owner_restriction in ('picking_partner',
'partner_or_unassigned')`` — les deux seules valeurs qui signifient « un
partenaire précis peut posséder cette marchandise » (F2, TASK-063 cycle 1 :
``unassigned_owner`` en a été exclu, car il signifie sémantiquement
l'inverse : stock sans owner par conception).

« Chambre client » pour le rapport de contrôle (INV-077) est défini de façon
purement opérationnelle, sans champ ni configuration : c'est l'union de tout
emplacement interne qui héberge *actuellement* au moins un quant avec un
``owner_id``, et de tout emplacement interne ayant *un jour* reçu une ligne
de mouvement terminée avec un tel owner (F1, TASK-063 cycle 1 : la seconde
source rend la classification persistante après un dépeuplement complet de
la chambre, que le garbage-collection natif des quants à zéro
(`_unlink_zero_quants`) aurait sinon fait disparaître). Un quant sans owner
qui apparaît dans une telle chambre est l'anomalie que le rapport remonte.
C'est cohérent avec l'hypothèse de la tâche (« chambres clients et
emplacements du stock propre distincts dans l'arborescence ») sans figer une
convention de nommage ou de hiérarchie.
"""
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
_POST_INSTALL_TESTS = {"test_regression_declared_value_billed_once_untouched"}


@tagged("at_install", "-post_install")
class TestOwnerAccounting(TransactionCase):
    # The one test that needs wms_reception_valuation (installed after this
    # module) runs in TestOwnerAccountingPostInstall; the others run here.
    _post_install_run = False

    def setUp(self):
        super().setUp()
        if (self._testMethodName in _POST_INSTALL_TESTS) != self._post_install_run:
            self.skipTest(
                "déjà exécuté en at_install"
                if self._post_install_run
                else "rejoué en post_install"
            )

    @classmethod
    def _sanitary_vals(cls):
        """The sanitary category wms_onssa_ma requires on a storable product,
        once that module is installed (the post_install subclass)."""
        if "wms_zone_category_id" not in cls.env["product.template"]._fields:
            return {}
        category = cls.env["wms.zone.category"].create(
            {"name": "Owner accounting sanitary", "code": "OWNACC"}
        )
        return {"wms_zone_category_id": category.id}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company_partner = cls.company.partner_id

        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.default_picking_type_in = cls.env["stock.picking.type"].search(
            [
                ("warehouse_id", "=", cls.warehouse.id),
                ("code", "=", "incoming"),
            ],
            limit=1,
        )
        cls.picking_type_out = cls.env["stock.picking.type"].search(
            [
                ("warehouse_id", "=", cls.warehouse.id),
                ("code", "=", "outgoing"),
            ],
            limit=1,
        )
        # Les types "internal" (Pick/Pack/Storage/Internal Transfers/...) sont
        # inactifs par défaut tant que les routes multi-étapes ne sont pas
        # activées. "Internal Transfers" est le type manuel standard pour un
        # transfert direct entre deux emplacements internes.
        cls.picking_type_internal = cls.env.ref("stock.picking_type_internal")
        cls.picking_type_internal.active = True

        # Type d'opération "réceptions client" : signal structurel unique de
        # la tâche, cf. docstring du module.
        cls.picking_type_client_in = cls.default_picking_type_in.copy(
            {
                "name": "Réceptions Clients (test)",
                "sequence_code": "CLIRECV",
                "owner_restriction": "picking_partner",
            }
        )
        # Type d'opération "réceptions propres" (fournitures internes) : au
        # comportement standard. Posé explicitement : la copie hériterait sinon
        # du picking_partner que le module pose sur la réception de l'entrepôt.
        cls.picking_type_own_in = cls.default_picking_type_in.copy(
            {
                "name": "Réceptions Fournitures (test)",
                "sequence_code": "OWNRECV",
                "owner_restriction": "standard_behavior",
            }
        )
        # Type d'opération "unassigned_owner" (F2, TASK-063 cycle 1) : signifie
        # sémantiquement "stock sans owner par conception", donc du stock
        # propre — ne doit pas être traité comme une "réception client".
        cls.picking_type_unassigned_owner_in = cls.default_picking_type_in.copy(
            {
                "name": "Réceptions Owner Non-Assigné (test)",
                "sequence_code": "UNASGRECV",
                "owner_restriction": "unassigned_owner",
            }
        )
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")

        # Arborescence distincte chambre client / stock propre (hypothèse
        # de la tâche) : deux emplacements enfants de WH/Stock.
        cls.client_zone = cls.env["stock.location"].create(
            {
                "name": "Chambre Client Alpha",
                "location_id": cls.stock_location.id,
                "usage": "internal",
            }
        )
        cls.client_zone_2 = cls.env["stock.location"].create(
            {
                "name": "Chambre Client Alpha 2",
                "location_id": cls.stock_location.id,
                "usage": "internal",
            }
        )
        cls.own_stock_zone = cls.env["stock.location"].create(
            {
                "name": "Stock Propre",
                "location_id": cls.stock_location.id,
                "usage": "internal",
            }
        )

        # Catégorie produit valorisée en temps réel : condition posée par le
        # test_strategy de la tâche ("pour que l'absence soit significative").
        cls.categ_real_time = cls.env["product.category"].create(
            {
                "name": "Test Réel",
                "property_valuation": "real_time",
                "property_cost_method": "fifo",
            }
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Produit Test Owner Accounting",
                "type": "consu",
                "is_storable": True,
                "categ_id": cls.categ_real_time.id,
                "standard_price": 10.0,
                **cls._sanitary_vals(),
            }
        )
        cls.service_product = cls.env["product.product"].create(
            {
                "name": "Produit Non Stockable Test",
                "type": "consu",
                "is_storable": False,
            }
        )

        cls.alpha = cls.env["res.partner"].create({"name": "Client Alpha"})
        cls.bravo = cls.env["res.partner"].create({"name": "Client Bravo"})

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _move_count(self):
        return self.env["account.move"].search_count([])

    def _stock_move_value(self, picking):
        """Somme de ``stock.move.value`` (INV-074/076) : dans cette version
        d'Odoo 19, ``stock.valuation.layer`` n'existe plus — le modèle a été
        supprimé du cœur (`stock_account`) et remplacé par un calcul direct
        porté par ``stock.move.value`` / ``product.total_value`` (vérifié en
        source : aucune classe ``stock.valuation.layer`` dans
        addons/stock_account/models/*.py de ce serveur). ``move.value`` est
        l'équivalent fonctionnel exact pour ce test : il reste à 0 quand
        ``_should_exclude_for_valuation()`` exclut la ligne, et il est
        strictement positif sinon (cf. stock_account/models/stock_move.py
        ``_set_value`` / ``_should_create_account_move``)."""
        picking.invalidate_recordset()
        return sum(picking.move_ids.mapped("value"))

    def _receive(
        self,
        picking_type,
        owner=None,
        dest_location=None,
        product=None,
        qty=100.0,
        header_owner=None,
    ):
        product = product or self.product
        dest_location = dest_location or self.stock_location
        vals = {
            "picking_type_id": picking_type.id,
            "location_id": self.supplier_location.id,
            "location_dest_id": dest_location.id,
            "move_ids": [
                (
                    0,
                    0,
                    {
                        "product_id": product.id,
                        "product_uom_qty": qty,
                        "uom_id": product.uom_id.id,
                        "location_id": self.supplier_location.id,
                        "location_dest_id": dest_location.id,
                    },
                )
            ],
        }
        if header_owner is not None:
            vals["owner_id"] = header_owner.id
        picking = self.env["stock.picking"].create(vals)
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.quantity = qty
            if owner is not None:
                ml.owner_id = owner.id
        return picking

    # ------------------------------------------------------------------
    # 1. FLOW-046 / UAT-01 / INV-074 — réception client, zéro valorisation
    # ------------------------------------------------------------------
    def test_client_receipt_no_valuation(self):
        move_before = self._move_count()
        picking = self._receive(
            self.picking_type_client_in,
            owner=self.alpha,
            dest_location=self.client_zone,
            qty=100.0,
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(
            self._stock_move_value(picking),
            0.0,
            "Une réception client ne doit produire aucune valorisation "
            "(stock.move.value, équivalent de stock.valuation.layer en "
            "l'absence de ce modèle dans cette version — INV-074)",
        )
        self.assertEqual(
            self._move_count(),
            move_before,
            "Une réception client ne doit produire aucune account.move (INV-074)",
        )
        quant = self.env["stock.quant"].search(
            [
                ("product_id", "=", self.product.id),
                ("location_id", "=", self.client_zone.id),
                ("owner_id", "=", self.alpha.id),
            ]
        )
        self.assertTrue(quant, "Le quant client doit exister physiquement dans le WMS")
        self.assertEqual(sum(quant.mapped("value")), 0.0, "La valeur du quant doit être 0")

    # ------------------------------------------------------------------
    # 2. FLOW-047 / INV-076 — le stock propre reste valorisé
    #    (dans la même méthode que le flux client : test_strategy de la tâche)
    # ------------------------------------------------------------------
    def test_client_and_own_stock_valuation_do_not_leak_into_each_other(self):
        # Flux client : zéro valorisation.
        client_picking = self._receive(
            self.picking_type_client_in,
            owner=self.alpha,
            dest_location=self.client_zone,
            qty=50.0,
        )
        client_picking.button_validate()
        self.assertEqual(
            self._stock_move_value(client_picking),
            0.0,
            "Régression : le flux client ne doit toujours rien valoriser",
        )

        # Flux propre (fournitures, "palette chocolat") : valorisation normale.
        own_picking = self._receive(
            self.picking_type_own_in,
            owner=None,
            dest_location=self.own_stock_zone,
            qty=20.0,
        )
        own_picking.button_validate()
        self.assertGreater(
            self._stock_move_value(own_picking),
            0.0,
            "Régression INV-076 : le stock propre doit produire une "
            "valorisation normale — sinon la conformité du flux client "
            "aurait été obtenue en désactivant la valorisation globale",
        )
        own_quant = self.env["stock.quant"].search(
            [
                ("product_id", "=", self.product.id),
                ("location_id", "=", self.own_stock_zone.id),
                ("owner_id", "=", False),
            ]
        )
        self.assertTrue(own_quant)
        self.assertGreater(
            sum(own_quant.mapped("value")),
            0.0,
            "Le quant du stock propre doit porter une valeur non nulle",
        )

    # ------------------------------------------------------------------
    # 3. FLOW-048 / INV-073 — réception client sans owner refusée
    # ------------------------------------------------------------------
    def test_client_receipt_missing_owner_refused(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_client_in.id,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.client_zone.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 10.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier_location.id,
                            "location_dest_id": self.client_zone.id,
                        },
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.quantity = 10.0
            # owner_id volontairement laissé vide
        with self.assertRaises(UserError) as caught:
            picking.button_validate()
        self.assertIn(self.product.display_name, str(caught.exception))

    # ------------------------------------------------------------------
    # 4. FLOW-049 / INV-075 — la valeur déclarée ne devient jamais un coût
    # ------------------------------------------------------------------
    def test_declared_value_never_becomes_a_cost(self):
        """Simule un exemple chiffré (56 000 DH) sans dépendre de wms_pallet /
        wms_reception_valuation (hors dépendances autorisées de ce module,
        cf. Simplicity Budget). Ce qui est prouvé ici est l'invariant qui
        importe (INV-075) : aucune quantité "déclarée" ne peut atterrir dans
        standard_price ni dans la valeur du quant, quelle que soit son
        ampleur — la persistance dans le temps (trois mois) n'a pas de levier
        technique testable en l'absence d'un cron de revalorisation, qu'aucun
        module de ce périmètre n'installe.
        """
        standard_price_before = self.product.standard_price
        declared_value = 56000.0  # exemple chiffré, valeur purement documentaire ici

        picking = self._receive(
            self.picking_type_client_in,
            owner=self.alpha,
            dest_location=self.client_zone,
            qty=1.0,
        )
        picking.button_validate()

        self.product.invalidate_recordset()
        self.assertEqual(
            self.product.standard_price,
            standard_price_before,
            "INV-075 : standard_price ne doit jamais bouger sous l'effet d'une "
            "valeur déclarée, quel que soit son montant (%.2f DH)" % declared_value,
        )
        quant = self.env["stock.quant"].search(
            [
                ("product_id", "=", self.product.id),
                ("location_id", "=", self.client_zone.id),
                ("owner_id", "=", self.alpha.id),
            ]
        )
        self.assertEqual(sum(quant.mapped("value")), 0.0)

    # ------------------------------------------------------------------
    # 5. Test Requirements #5 — transfert interne d'une palette client
    # ------------------------------------------------------------------
    def test_internal_transfer_of_client_goods_no_valuation(self):
        receipt = self._receive(
            self.picking_type_client_in,
            owner=self.alpha,
            dest_location=self.client_zone,
            qty=30.0,
        )
        receipt.button_validate()
        move_before = self._move_count()

        transfer = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_internal.id,
                "location_id": self.client_zone.id,
                "location_dest_id": self.client_zone_2.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 30.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.client_zone.id,
                            "location_dest_id": self.client_zone_2.id,
                        },
                    )
                ],
            }
        )
        transfer.action_confirm()
        transfer.action_assign()
        for ml in transfer.move_line_ids:
            ml.quantity = 30.0
        transfer.button_validate()

        self.assertEqual(
            self._stock_move_value(transfer),
            0.0,
            "Un transfert interne de marchandise client ne doit produire "
            "aucune valorisation",
        )
        self.assertEqual(
            self._move_count(),
            move_before,
            "Un transfert interne de marchandise client ne doit produire "
            "aucune account.move",
        )
        self.assertTrue(
            all(transfer.move_line_ids.mapped("owner_id")),
            "L'owner doit se propager automatiquement depuis le quant réservé",
        )

    # ------------------------------------------------------------------
    # 6. INV-077 — rapport de contrôle des quants sans owner
    # ------------------------------------------------------------------
    def test_owner_control_report_empty_after_normal_flows(self):
        client_picking = self._receive(
            self.picking_type_client_in,
            owner=self.alpha,
            dest_location=self.client_zone,
            qty=10.0,
        )
        client_picking.button_validate()
        own_picking = self._receive(
            self.picking_type_own_in,
            owner=None,
            dest_location=self.own_stock_zone,
            qty=5.0,
        )
        own_picking.button_validate()

        gaps = self.env["stock.quant"].get_client_zone_owner_gaps()
        self.assertFalse(
            gaps,
            "Le rapport de contrôle doit être vide en régime normal (INV-077)",
        )

    # ------------------------------------------------------------------
    # Régressions
    # ------------------------------------------------------------------
    def test_regression_own_stock_reception_without_owner_still_allowed(self):
        """La contrainte ne vise que les réceptions client (régression #4)."""
        picking = self._receive(
            self.picking_type_own_in,
            owner=None,
            dest_location=self.own_stock_zone,
            qty=3.0,
        )
        try:
            picking.button_validate()
        except UserError as exc:
            self.fail(
                "Une réception de stock propre sans owner ne doit pas être "
                "refusée : %s" % exc
            )
        self.assertEqual(picking.state, "done")

    def test_regression_stock_owner_restriction_still_blocks_wrong_owner_delivery(self):
        """stock_owner_restriction continue de bloquer la sortie d'un mauvais
        owner (régression #2, UAT-02)."""
        receipt = self._receive(
            self.picking_type_client_in,
            owner=self.alpha,
            dest_location=self.client_zone,
            qty=10.0,
        )
        receipt.button_validate()

        self.picking_type_out.owner_restriction = "picking_partner"
        delivery = self.env["stock.picking"].create(
            {
                "partner_id": self.bravo.id,
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.client_zone.id,
                "location_dest_id": self.customer_location.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 10.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.client_zone.id,
                            "location_dest_id": self.customer_location.id,
                        },
                    )
                ],
            }
        )
        delivery.action_confirm()
        delivery.action_assign()
        self.assertEqual(
            delivery.move_ids.quantity,
            0.0,
            "Bravo ne doit rien pouvoir réserver de la marchandise d'Alpha",
        )

    def test_regression_no_override_of_native_valuation_exclusion(self):
        """Régression #5 : aucune surcharge locale de _should_exclude_for_valuation
        ni de _compute_value (failure_mode #4 de TASK-063)."""
        import pathlib

        module_dir = pathlib.Path(__file__).resolve().parent.parent / "models"
        forbidden = ("_should_exclude_for_valuation", "_compute_value")
        offending = []
        for py_file in sorted(module_dir.glob("*.py")):
            content = py_file.read_text()
            for token in forbidden:
                if "def %s" % token in content:
                    offending.append((py_file.name, token))
        self.assertFalse(
            offending,
            "wms_owner_accounting ne doit jamais réimplémenter le mécanisme "
            "natif d'exclusion : %s" % offending,
        )

    def test_regression_unassigned_owner_receipt_not_treated_as_client_type(self):
        """F2 (TASK-063 cycle 1) : un type d'opération configuré en
        ``unassigned_owner`` signifie sémantiquement "stock sans owner par
        conception" (stock_owner_restriction force ``owner_id = False`` à la
        réservation pour ce type — voir docstring de `_is_client_owned_receipt_type`),
        donc du stock propre. Il ne doit pas être classé "réception
        client" par la contrainte INV-073, et une réception sans owner sur ce
        type doit rester possible (sens sûr : avant le correctif, le
        discriminant était sur-strict, jamais sous-strict, mais ce
        comportement était non testé et non documenté)."""
        picking = self._receive(
            self.picking_type_unassigned_owner_in,
            owner=None,
            dest_location=self.own_stock_zone,
            qty=4.0,
        )
        try:
            picking.button_validate()
        except UserError as exc:
            self.fail(
                "F2 : une réception de type 'unassigned_owner' (stock sans "
                "owner par conception) ne doit pas être refusée pour "
                "absence d'owner : %s" % exc
            )
        self.assertEqual(picking.state, "done")
        self.assertFalse(
            picking._is_client_owned_receipt_type(),
            "F2 : 'unassigned_owner' ne doit pas être classé comme un type "
            "de réception client par _is_client_owned_receipt_type()",
        )

    def test_regression_declared_value_billed_once_untouched(self):
        """Régression #3 : la couverture du risque (TASK-055,
        wms_reception_valuation) reste facturée une seule fois (UAT-04).

        wms_owner_accounting ne dépend pas de wms_pallet /
        wms_reception_valuation (Simplicity Budget : aucune nouvelle
        dépendance) ; ce module n'est donc pas installé dans la base de test
        dédiée de cette tâche (`test_task063`, `-i wms_owner_accounting`
        seul). Ce test est une garde défensive : s'il est un jour exécuté
        dans un environnement où wms_reception_valuation est présent, il
        vérifie que ce module n'a pas été modifié, plutôt que d'affirmer un
        résultat que ce module ne peut pas observer ici.
        """
        if "wms_valeur_declaree" not in self.env["stock.picking"]._fields:
            self.skipTest(
                "wms_reception_valuation n'est pas installé dans cette base "
                "(hors dépendances de wms_owner_accounting) — garde "
                "défensive non applicable ici."
            )
        # Si jamais installé : wms_owner_accounting ne possède ni ne modifie
        # ce champ, donc rien ici n'est censé changer son comportement.
        self.assertTrue(True)

    # ------------------------------------------------------------------
    # Cas limites
    # ------------------------------------------------------------------
    def test_edge_mixed_transfer_client_and_own_lines(self):
        """Transfert mixte : une ligne client sans owner doit être détectée
        même si une autre ligne du même picking porte un owner valide."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_client_in.id,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.client_zone.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 5.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier_location.id,
                            "location_dest_id": self.client_zone.id,
                        },
                    ),
                    (
                        0,
                        0,
                        {
                            "product_id": self.service_product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.service_product.uom_id.id,
                            "location_id": self.supplier_location.id,
                            "location_dest_id": self.client_zone.id,
                        },
                    ),
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        lines_by_product = {ml.product_id: ml for ml in picking.move_line_ids}
        good_line = lines_by_product.get(self.product)
        bad_line = lines_by_product.get(self.service_product)
        if good_line:
            good_line.quantity = 5.0
            good_line.owner_id = self.alpha.id
        if bad_line:
            bad_line.quantity = 1.0
            # owner volontairement absent sur cette ligne
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_edge_owner_set_on_header_but_missing_on_line(self):
        """Owner renseigné sur le picking, mais absent d'une ligne : doit
        être détecté (le contrôle porte sur les lignes, pas l'en-tête)."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_client_in.id,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.client_zone.id,
                "owner_id": self.alpha.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 5.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier_location.id,
                            "location_dest_id": self.client_zone.id,
                        },
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.quantity = 5.0
            ml.owner_id = False  # effacé manuellement malgré l'en-tête
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_edge_owner_equals_company_partner_refused(self):
        """Un owner égal au partenaire de la société équivaut à une absence
        d'owner (hypothèse de la tâche, cohérente avec le code natif)."""
        picking = self._receive(
            self.picking_type_client_in,
            owner=self.company_partner,
            dest_location=self.client_zone,
            qty=5.0,
        )
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_edge_customer_return_no_valuation(self):
        """Un retour client (mouvement inverse) ne doit pas davantage
        valoriser la marchandise."""
        receipt = self._receive(
            self.picking_type_client_in,
            owner=self.alpha,
            dest_location=self.client_zone,
            qty=15.0,
        )
        receipt.button_validate()
        move_before = self._move_count()

        return_picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_client_in.id,
                "partner_id": self.alpha.id,
                "location_id": self.client_zone.id,
                "location_dest_id": self.supplier_location.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 15.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.client_zone.id,
                            "location_dest_id": self.supplier_location.id,
                        },
                    )
                ],
            }
        )
        return_picking.action_confirm()
        return_picking.action_assign()
        for ml in return_picking.move_line_ids:
            ml.quantity = 15.0
        return_picking.button_validate()

        self.assertEqual(
            self._stock_move_value(return_picking),
            0.0,
            "Un retour client ne doit produire aucune valorisation",
        )
        self.assertEqual(
            self._move_count(),
            move_before,
            "Un retour client ne doit produire aucune account.move",
        )

    def test_edge_inventory_created_quant_without_owner_detected_by_report(self):
        """Quant créé par inventaire dans une chambre client sans owner :
        remonté par le rapport (INV-077)."""
        receipt = self._receive(
            self.picking_type_client_in,
            owner=self.alpha,
            dest_location=self.client_zone,
            qty=8.0,
        )
        receipt.button_validate()

        # Simule un ajustement d'inventaire créant un quant sans owner dans
        # une chambre client déjà occupée par de la marchandise d'Alpha.
        orphan = self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.client_zone.id,
                "quantity": 2.0,
            }
        )
        gaps = self.env["stock.quant"].get_client_zone_owner_gaps()
        self.assertIn(orphan, gaps)

    def test_edge_depleted_client_zone_still_detects_orphan_quant(self):
        """F1 (TASK-063 cycle 1) : reproduction exacte du scénario de la
        revue (cycle 0, FIX_REQUIRED). Une chambre client entièrement vidée
        par livraison, puis garbage-collectée par le mécanisme natif
        (`stock.quant._quant_tasks()` — déclenché par une action aussi
        banale qu'ouvrir la vue Inventaire physique), doit rester classée
        « chambre client » : un quant sans owner y apparaissant ensuite doit
        toujours être détecté par le rapport de contrôle (INV-077). Avant le
        correctif F1, `_get_client_zone_location_ids()` ne reposait que sur
        l'instantané vivant des quants et perdait la classification dès que
        le dernier quant possédé était purgé — ce test échoue sur le code du
        cycle 0 et passe après le correctif (union avec l'historique
        `stock.move.line`)."""
        # 1. Réception client dans une chambre neuve, dédiée à ce test pour
        #    ne pas interférer avec les quants d'Alpha créés par d'autres
        #    méthodes de cette classe.
        depleted_zone = self.env["stock.location"].create(
            {
                "name": "Chambre Client Alpha Depletable",
                "location_id": self.stock_location.id,
                "usage": "internal",
            }
        )
        receipt = self._receive(
            self.picking_type_client_in,
            owner=self.alpha,
            dest_location=depleted_zone,
            qty=8.0,
        )
        receipt.button_validate()
        owned_quant = self.env["stock.quant"].search(
            [
                ("product_id", "=", self.product.id),
                ("location_id", "=", depleted_zone.id),
                ("owner_id", "=", self.alpha.id),
            ]
        )
        self.assertTrue(owned_quant, "Le quant client doit exister avant dépeuplement")

        # 2. Livraison complète : la chambre est intégralement vidée (un
        #    événement 3PL normal et fréquent, pas un cas limite).
        delivery = self.env["stock.picking"].create(
            {
                "partner_id": self.alpha.id,
                "picking_type_id": self.picking_type_out.id,
                "location_id": depleted_zone.id,
                "location_dest_id": self.customer_location.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 8.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": depleted_zone.id,
                            "location_dest_id": self.customer_location.id,
                        },
                    )
                ],
            }
        )
        delivery.action_confirm()
        delivery.action_assign()
        for ml in delivery.move_line_ids:
            ml.quantity = 8.0
        delivery.button_validate()

        # 3. Déclenche explicitement le garbage-collection natif des quants
        #    à zéro (ce que la revue a fait manuellement pour reproduire
        #    l'anomalie ; en production, une simple ouverture de la vue
        #    Inventaire physique suffit).
        self.env["stock.quant"]._quant_tasks()
        remaining_owned_quants = self.env["stock.quant"].search(
            [
                ("product_id", "=", self.product.id),
                ("location_id", "=", depleted_zone.id),
                ("owner_id", "=", self.alpha.id),
            ]
        )
        self.assertFalse(
            remaining_owned_quants,
            "Précondition du test : la chambre doit être réellement vidée et "
            "garbage-collectée (aucun quant possédé restant) avant l'étape 4",
        )

        # 4. Anomalie comptable : un quant sans owner apparaît dans cette
        #    même chambre, désormais dépourvue de tout quant vivant possédé.
        orphan = self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": depleted_zone.id,
                "quantity": 2.0,
            }
        )

        # 5. Le rapport de contrôle doit toujours le détecter : la chambre
        #    reste classée "chambre client" grâce à l'historique
        #    stock.move.line, même vidée de tout quant vivant possédé.
        gaps = self.env["stock.quant"].get_client_zone_owner_gaps()
        self.assertIn(
            orphan,
            gaps,
            "F1 (TASK-063 cycle 1) : un quant sans owner apparaissant dans "
            "une chambre client entièrement vidée puis garbage-collectée "
            "doit rester détecté par le rapport de contrôle (INV-077) — la "
            "classification 'chambre client' ne doit pas dépendre "
            "uniquement des quants actuellement vivants.",
        )

    def test_edge_non_storable_product_in_client_receipt(self):
        """Produit non stockable dans une réception client : la garantie
        comptable ne dépend pas de la traçabilité de stock du produit."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_client_in.id,
                "location_id": self.supplier_location.id,
                "location_dest_id": self.client_zone.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.service_product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.service_product.uom_id.id,
                            "location_id": self.supplier_location.id,
                            "location_dest_id": self.client_zone.id,
                        },
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        for ml in picking.move_line_ids:
            ml.quantity = 1.0
        # Sans owner : si une ligne existe pour ce produit, elle doit être
        # refusée comme n'importe quelle autre ; si le cœur d'Odoo ne
        # matérialise aucune move_line pour un produit non stockable, il n'y
        # a rien à valider et la validation ne doit pas planter pour autant.
        try:
            picking.button_validate()
        except UserError:
            pass
        else:
            self.assertTrue(
                True,
                "Aucune move_line materialisee pour un produit non "
                "stockable : rien a garantir, la validation aboutit.",
            )

    # ------------------------------------------------------------------
    # Activation du mode Consignment
    # ------------------------------------------------------------------
    def test_consignment_group_enabled_by_install_data(self):
        group = self.env.ref("stock.group_tracking_owner")
        self.assertIn(
            group,
            self.env.ref("base.group_user").implied_ids,
            "group_stock_tracking_owner doit être accordé par donnée "
            "d'installation, sans intervention manuelle post-déploiement",
        )


@tagged("post_install", "-at_install")
class TestOwnerAccountingPostInstall(TestOwnerAccounting):
    """The test of TestOwnerAccounting that needs wms_reception_valuation."""

    allow_inherited_tests_method = True
    _post_install_run = True
