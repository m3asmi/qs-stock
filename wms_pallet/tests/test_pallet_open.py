# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Palette entamée — TASK-052."""

from datetime import date

from lxml import etree

from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import mute_logger
from odoo.tools.safe_eval import safe_eval


# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
@tagged("at_install", "-post_install")
class TestPalletOpen(TransactionCase):
    @classmethod
    def _wms_disable_tier_validation(cls):
        """Neutraliser les paliers d'approbation posés sur les transferts.

        `wms_picking_workflow` pose des `tier.definition` visant les réceptions
        et les livraisons. Ces tests-ci ne mesurent pas l'approbation :
        ils valident un transfert pour observer l'entame de la palette. On s'en
        affranchit explicitement, comme le fait déjà `wms_3pl_billing`, plutôt
        que de choisir les flux d'après ce qui se trouve installé — c'est
        exactement ce biais qui avait cantonné la suite aux transferts internes
        et laissé les livraisons sortantes hors couverture.

        Ce module ne dépend pas de `wms_picking_workflow` : en installation
        isolée le modèle n'existe pas, d'où la garde.
        """
        if "tier.definition" not in cls.env:
            return
        cls.env["tier.definition"].search(
            [("model_id.model", "=", "stock.picking")]
        ).unlink()

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_disable_tier_validation()
        # Sans le multi-emplacement, `location_id` reste invisible sur le
        # formulaire de transfert et le helper ci-dessous ne peut pas l'écrire.
        cls.env.user.group_ids |= cls.env.ref("stock.group_stock_multi_locations")
        cls.owner = cls.env["res.partner"].create({"name": "Client Gamma"})
        category_vals = {"name": "PEC surgelés ouverture"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_OPEN"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.other_loc = cls.env["stock.location"].create(
            {"name": "Chambre Entame", "usage": "internal", "location_id": cls.stock.id}
        )
        cls.internal_picking_type = cls.env.ref("stock.picking_type_internal")

    def _product(self, name, tracking=False):
        vals = {"name": name, "is_storable": True, "tracking": tracking}
        if "wms_zone_category_id" in self.env["product.product"]._fields:
            vals["wms_zone_category_id"] = self.category.id
        return self.env["product.product"].create(vals)

    def _package_with_quant(self, product, quantity, lot=None, name=None):
        package = self.env["stock.package"].create({"name": name or f"PACK-{product.id}"})
        quant_vals = {
            "product_id": product.id,
            "location_id": self.stock.id,
            "quantity": quantity,
            "package_id": package.id,
        }
        if lot:
            quant_vals["lot_id"] = lot.id
        self.env["stock.quant"].create(quant_vals)
        return package

    def _pallet(self, product, package, carton_qty, lot_line_ids=None, owner=None):
        vals = {
            "owner_id": (owner or self.owner).id,
            "product_id": product.id,
            "sanitary_category_id": self.category.id,
            "carton_qty": carton_qty,
            "dimension_id": self.dimension.id,
            "package_id": package.id,
        }
        if lot_line_ids is not None:
            vals["lot_line_ids"] = lot_line_ids
        pallet = self.env["wms.pallet"].create(vals)
        pallet.state = "stored"
        return pallet

    def _validate_outflow(self, product, quantity, dest_loc=None, lot=None):
        """Validate an internal transfer that removes ``quantity`` from stock.

        ``result_package_id`` is forced to False: the cartons leave the
        pallet's package, which is the physical signal an outflow is
        recognised by (wms_pallet/models/stock_move.py).
        """
        dest_loc = dest_loc or self.other_loc
        picking_form = Form(
            self.env["stock.picking"].with_context(
                default_picking_type_id=self.internal_picking_type.id
            )
        )
        picking_form.location_id = self.stock
        picking_form.location_dest_id = dest_loc
        with picking_form.move_ids.new() as move_form:
            move_form.product_id = product
            move_form.product_uom_qty = quantity
        picking = picking_form.save()
        picking.action_confirm()
        picking.action_assign()
        move_lines = picking.move_ids.move_line_ids
        move_lines.write({"result_package_id": False})
        if lot:
            move_lines.write({"lot_id": lot.id})
        picking.with_context(skip_backorder=True).button_validate()
        return picking

    # ------------------------------------------------------------------
    # FLOW-004 / UAT-11 — sortie partielle marque la palette entamée
    # ------------------------------------------------------------------
    def test_partial_outflow_opens_pallet(self):
        product = self._product("Article Entame 1")
        package = self._package_with_quant(product, 72)
        pallet = self._pallet(product, package, 72)

        self._validate_outflow(product, 20)
        pallet.invalidate_recordset()

        self.assertTrue(pallet.is_open)
        self.assertEqual(pallet.residual_carton_qty, 52)
        self.assertTrue(pallet.open_since)
        self.assertEqual(pallet.opened_by_id, self.env.user)
        self.assertIn(pallet, self.env["wms.pallet"].search([("is_open", "=", True)]))

    def test_full_outflow_depletes_pallet(self):
        product = self._product("Article Entame 2")
        package = self._package_with_quant(product, 72)
        pallet = self._pallet(product, package, 72)

        self._validate_outflow(product, 72)
        pallet.invalidate_recordset()

        self.assertEqual(pallet.state, "depleted")
        self.assertFalse(pallet.is_open, "INV-007 : une palette vidée n'est pas entamée")
        self.assertEqual(pallet.residual_carton_qty, 0)

    # ------------------------------------------------------------------
    # INV-008 — open_since / opened_by_id ne sont jamais réécrits
    # ------------------------------------------------------------------
    def test_open_since_not_rewritten_by_second_outflow(self):
        """Couvre aussi le cas limite « deux sorties successives »."""
        product = self._product("Article Entame 3")
        package = self._package_with_quant(product, 72)
        pallet = self._pallet(product, package, 72)

        self._validate_outflow(product, 20)
        pallet.invalidate_recordset()
        first_open_since = pallet.open_since
        first_opener = pallet.opened_by_id
        self.assertTrue(first_open_since)

        self._validate_outflow(product, 10)
        pallet.invalidate_recordset()

        self.assertEqual(pallet.open_since, first_open_since, "INV-008")
        self.assertEqual(pallet.opened_by_id, first_opener, "INV-008")
        self.assertEqual(pallet.residual_carton_qty, 42, "72 - 20 - 10")
        self.assertTrue(pallet.is_open)

    # ------------------------------------------------------------------
    # Idempotence — un mouvement rejoué ne décrémente pas deux fois
    # ------------------------------------------------------------------
    def test_replayed_registration_does_not_double_decrement(self):
        product = self._product("Article Entame 4")
        package = self._package_with_quant(product, 72)
        pallet = self._pallet(product, package, 72)

        self._validate_outflow(product, 20)
        pallet.invalidate_recordset()
        self.assertEqual(pallet.residual_carton_qty, 52)

        done_lines = self.env["stock.move.line"].search(
            [("package_id", "=", package.id), ("state", "=", "done")]
        )
        self.assertTrue(done_lines, "La sortie doit avoir laissé des lignes done")
        self.assertTrue(all(done_lines.mapped("wms_pallet_processed")))

        # Défensif : rejouer le hook sur les mêmes lignes déjà marquées ne
        # doit rien changer (le marqueur wms_pallet_processed les exclut).
        done_lines._wms_pallet_register_move()
        pallet.invalidate_recordset()
        self.assertEqual(pallet.residual_carton_qty, 52, "Pas de double décrément")

    # ------------------------------------------------------------------
    # FLOW-044 — entame à deux lots sans lot précisé (INV-066, INV-067)
    # ------------------------------------------------------------------
    def _two_lot_pallet(self, product_name="Article Entame FEFO"):
        product = self._product(product_name)
        package = self._package_with_quant(product, 72)
        pallet = self._pallet(
            product,
            package,
            72,
            lot_line_ids=[
                (0, 0, {"expiry_date": date(2026, 11, 30), "carton_qty": 40}),
                (0, 0, {"expiry_date": date(2026, 10, 15), "carton_qty": 32}),
            ],
        )
        return product, pallet

    def test_fefo_imputation_without_lot_hits_nearest_expiry_line(self):
        product, pallet = self._two_lot_pallet()
        near_line = pallet.lot_line_ids.filtered(lambda lot: lot.expiry_date == date(2026, 10, 15))
        far_line = pallet.lot_line_ids.filtered(lambda lot: lot.expiry_date == date(2026, 11, 30))

        self._validate_outflow(product, 20)
        pallet.invalidate_recordset()
        near_line.invalidate_recordset()
        far_line.invalidate_recordset()

        self.assertEqual(near_line.residual_carton_qty, 12, "32 - 20")
        self.assertEqual(far_line.residual_carton_qty, 40, "ligne intacte")
        self.assertTrue(pallet.is_open)
        self.assertEqual(pallet.residual_carton_qty, 52)
        self.assertEqual(
            pallet.expiry_date, date(2026, 10, 15), "la DLC reste la plus proche non épuisée"
        )

    def test_fefo_imputation_spills_to_next_line_without_going_negative(self):
        product, pallet = self._two_lot_pallet("Article Entame FEFO Spill")
        near_line = pallet.lot_line_ids.filtered(lambda lot: lot.expiry_date == date(2026, 10, 15))
        far_line = pallet.lot_line_ids.filtered(lambda lot: lot.expiry_date == date(2026, 11, 30))

        self._validate_outflow(product, 40)
        pallet.invalidate_recordset()
        near_line.invalidate_recordset()
        far_line.invalidate_recordset()

        self.assertEqual(near_line.residual_carton_qty, 0, "épuisée, jamais négative")
        self.assertEqual(far_line.residual_carton_qty, 32, "40 - 8 de débordement")
        self.assertEqual(pallet.residual_carton_qty, 32)
        self.assertEqual(
            pallet.expiry_date,
            date(2026, 11, 30),
            "la ligne épuisée ne pilote plus la DLC affichée",
        )

    # ------------------------------------------------------------------
    # Lot identifié à la sortie — décrémente sa propre ligne
    # ------------------------------------------------------------------
    def test_fefo_imputation_with_identified_lot(self):
        product = self._product("Article Entame Lot", tracking="lot")
        lot = self.env["stock.lot"].create({"name": "LOT-OPEN-1", "product_id": product.id})
        package = self._package_with_quant(product, 30, lot=lot)
        pallet = self._pallet(
            product,
            package,
            30,
            lot_line_ids=[(0, 0, {"lot_id": lot.id, "carton_qty": 30})],
        )
        line = pallet.lot_line_ids

        self._validate_outflow(product, 12, lot=lot)
        pallet.invalidate_recordset()
        line.invalidate_recordset()

        self.assertEqual(line.residual_carton_qty, 18)
        self.assertEqual(pallet.residual_carton_qty, 18)
        self.assertTrue(pallet.is_open)

    # ------------------------------------------------------------------
    # FLOW-005 / UAT-12 — filtre « Palettes entamées »
    # ------------------------------------------------------------------
    def test_open_filter_excludes_full_and_depleted_pallets(self):
        full_product = self._product("Article Filtre Plein")
        full_package = self._package_with_quant(full_product, 72)
        full_pallet = self._pallet(full_product, full_package, 72)

        open_product = self._product("Article Filtre Entame")
        open_package = self._package_with_quant(open_product, 72)
        open_pallet = self._pallet(open_product, open_package, 72)
        self._validate_outflow(open_product, 20)

        depleted_product = self._product("Article Filtre Vide")
        depleted_package = self._package_with_quant(depleted_product, 72)
        depleted_pallet = self._pallet(depleted_product, depleted_package, 72)
        self._validate_outflow(depleted_product, 72)

        open_pallets = self.env["wms.pallet"].search([("is_open", "=", True)])
        self.assertIn(open_pallet, open_pallets)
        self.assertNotIn(full_pallet, open_pallets, "une palette pleine n'est jamais entamée")
        self.assertNotIn(
            depleted_pallet, open_pallets, "INV-007 : une palette vidée n'est pas entamée"
        )

    # ------------------------------------------------------------------
    # FLOW-006 — lecture double palette/carton
    # ------------------------------------------------------------------
    def test_dual_reading_aggregate_nine_full_one_open(self):
        product = self._product("Article Lecture Double")
        pallets = self.env["wms.pallet"]
        for i in range(10):
            package = self._package_with_quant(product, 72, name=f"PACK-DUAL-{i}")
            pallets |= self._pallet(product, package, 72)

        self._validate_outflow(product, 20)
        pallets.invalidate_recordset()

        self.assertEqual(sum(pallets.mapped("full_pallet_equivalent")), 9)
        self.assertEqual(sum(pallets.mapped("total_carton_qty")), 700)
        self.assertEqual(sum(pallets.mapped("residual_carton_qty")), 700)
        self.assertEqual(len(pallets.filtered("is_open")), 1)

    # ------------------------------------------------------------------
    # Régression — un mouvement sans palette continue de fonctionner
    # ------------------------------------------------------------------
    def test_move_without_pallet_package_still_validates(self):
        # Passer par le helper : en installation combinée, wms_onssa_ma rend la
        # catégorie obligatoire et une création nue échoue avant même d'avoir
        # testé quoi que ce soit.
        loose_product = self._product("Article Sans Palette")
        self.env["stock.quant"].create(
            {
                "product_id": loose_product.id,
                "location_id": self.stock.id,
                "quantity": 10.0,
            }
        )
        picking = self._validate_outflow(loose_product, 4)
        self.assertEqual(picking.state, "done")

    # ------------------------------------------------------------------
    # Cas limite — retour de cartons hors mouvement, recalcul manuel
    # ------------------------------------------------------------------
    def test_recompute_action_restores_consistency_after_manual_return(self):
        product = self._product("Article Retour")
        package = self._package_with_quant(product, 72)
        pallet = self._pallet(product, package, 72)

        self._validate_outflow(product, 20)
        pallet.invalidate_recordset()
        self.assertEqual(pallet.residual_carton_qty, 52)

        # Retour hors mouvement : ajustement direct du quant, comme un
        # inventaire physique qui retrouve les cartons.
        quant = self.env["stock.quant"].search(
            [("package_id", "=", package.id), ("location_id", "=", self.stock.id)]
        )
        quant.quantity = 72

        pallet._recompute_open_state()
        pallet.invalidate_recordset()

        self.assertEqual(pallet.residual_carton_qty, 72, "le recalcul rétablit l'état cohérent")
        self.assertFalse(pallet.is_open)
        self.assertEqual(pallet.state, "stored")

    def test_recompute_action_reflects_inventory_adjustment_without_move(self):
        """Ajustement d'inventaire hors mouvement (filet de sécurité)."""
        product = self._product("Article Ajustement")
        package = self._package_with_quant(product, 72)
        pallet = self._pallet(product, package, 72)
        self.assertFalse(pallet.is_open)

        quant = self.env["stock.quant"].search(
            [("package_id", "=", package.id), ("location_id", "=", self.stock.id)]
        )
        quant.quantity = 30  # aucun mouvement, donc aucun hook déclenché

        self.assertEqual(pallet.residual_carton_qty, 72, "pas encore recalculée")
        action = self.env.ref("wms_pallet.action_recompute_open_pallets")
        action.with_context(active_ids=pallet.ids, active_model="wms.pallet").run()
        pallet.invalidate_recordset()

        self.assertEqual(pallet.residual_carton_qty, 30)
        self.assertTrue(pallet.is_open)

    # ------------------------------------------------------------------
    # INV-006 — bornes de residual_carton_qty
    # ------------------------------------------------------------------
    def test_residual_over_carton_qty_is_refused(self):
        product = self._product("Article Borne 1")
        package = self._package_with_quant(product, 20)
        pallet = self._pallet(product, package, 20)
        with self.assertRaises(ValidationError):
            pallet.write({"residual_carton_qty": 21})

    @mute_logger("odoo.sql_db")
    def test_negative_residual_is_refused_at_db_level(self):
        product = self._product("Article Borne 2")
        package = self._package_with_quant(product, 20)
        pallet = self._pallet(product, package, 20)
        with self.assertRaises(Exception):
            with self.env.cr.savepoint():
                pallet.env.cr.execute(
                    "UPDATE wms_pallet SET residual_carton_qty = -1 WHERE id = %s",
                    (pallet.id,),
                )

    def test_lot_line_residual_sum_must_match_pallet(self):
        product, pallet = self._two_lot_pallet("Article Borne Somme")
        near_line = pallet.lot_line_ids.filtered(lambda lot: lot.expiry_date == date(2026, 10, 15))
        with self.assertRaises(ValidationError):
            near_line.write({"residual_carton_qty": 0})

    # ==================================================================
    # Cycle correctif 1 — TASK-052-fix-request.md
    # ==================================================================

    def _validate_move(
        self,
        product,
        quantity,
        dest_loc=None,
        lot=None,
        picking_type=None,
        force_quantity=None,
    ):
        """Valider un transfert réel **sans jamais toucher aux lignes**.

        Contrairement à `_validate_outflow`, ce helper n'écrit pas
        `result_package_id` : il observe le signal qu'Odoo produit de lui-même,
        au lieu de le fabriquer. C'est la condition pour que les tests éprouvent
        un flux applicatif et non un montage de test (revue B-1).
        """
        internal = picking_type is None or picking_type == self.internal_picking_type
        picking_type = picking_type or self.internal_picking_type
        picking_form = Form(
            self.env["stock.picking"].with_context(
                default_picking_type_id=picking_type.id
            )
        )
        if internal:
            # Sur les autres types d'opération, les emplacements sont portés par
            # le type et le formulaire les rend invisibles : les écrire ferait
            # échouer `Form`, et les forcer reviendrait à fabriquer le flux
            # plutôt qu'à l'observer.
            picking_form.location_id = self.stock
            picking_form.location_dest_id = dest_loc or self.other_loc
        with picking_form.move_ids.new() as move_form:
            move_form.product_id = product
            move_form.product_uom_qty = quantity
        picking = picking_form.save()
        picking.action_confirm()
        picking.action_assign()
        move_lines = picking.move_ids.move_line_ids
        if lot:
            move_lines.write({"lot_id": lot.id})
        if force_quantity is not None:
            move_lines.write({"quantity": force_quantity})
        picking.with_context(skip_backorder=True).button_validate()
        return picking

    def _package_type(self, name, package_use):
        return self.env["stock.package.type"].create(
            {"name": name, "package_use": package_use}
        )

    # ------------------------------------------------------------------
    # B-1 — colis réutilisable : Odoo dissout le colis, la palette suivrait
    # ------------------------------------------------------------------
    def test_whole_reusable_package_move_does_not_deplete_pallet(self):
        """Une palette ne peut pas reposer sur un colis réutilisable.

        Le cœur d'Odoo ne « repackage » pas un colis `reusable` déplacé en bloc
        (`stock/models/stock_picking.py::_check_entire_pack`) : la marchandise
        arrive à destination sans colis et les quants de la palette tombent à
        zéro. Aucune lecture des quants ne peut rattraper cela — la seule
        correction possible est de refuser la configuration, explicitement.
        """
        product = self._product("Article Colis Reutilisable")
        package = self._package_with_quant(product, 72, name="PACK-REUSABLE")
        package.package_type_id = self._package_type("Bac reutilisable", "reusable")

        with self.assertRaises(ValidationError):
            self._pallet(product, package, 72)

    def test_pallet_package_cannot_become_reusable_afterwards(self):
        """La garde doit tenir aussi quand le typage arrive après la palette."""
        product = self._product("Article Colis Retype")
        package = self._package_with_quant(product, 72, name="PACK-RETYPE")
        self._pallet(product, package, 72)
        reusable = self._package_type("Bac retype", "reusable")

        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            package.package_type_id = reusable
        self.env.invalidate_all()

        disposable = self._package_type("Carton retype", "disposable")
        package.package_type_id = disposable
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            disposable.package_use = "reusable"
        self.env.invalidate_all()

    def test_whole_disposable_package_move_leaves_pallet_intact(self):
        """Témoin : un colis jetable est repackagé par le cœur, rien ne bouge."""
        product = self._product("Article Colis Jetable")
        package = self._package_with_quant(product, 72, name="PACK-DISPOSABLE")
        package.package_type_id = self._package_type("Carton perdu", "disposable")
        pallet = self._pallet(product, package, 72)

        self._validate_move(product, 72)
        pallet.invalidate_recordset()

        self.assertEqual(pallet.residual_carton_qty, 72)
        self.assertEqual(pallet.state, "stored")
        self.assertFalse(pallet.is_open)

    def test_real_outbound_delivery_opens_pallet(self):
        """Livraison sortante réelle, sans aucune écriture manuelle sur les lignes."""
        product = self._product("Article Livraison Reelle")
        package = self._package_with_quant(product, 72, name="PACK-OUT")
        pallet = self._pallet(product, package, 72)
        picking_type_out = self.env.ref("stock.picking_type_out")

        self._validate_move(product, 20, picking_type=picking_type_out)
        pallet.invalidate_recordset()

        self.assertTrue(pallet.is_open)
        self.assertEqual(pallet.residual_carton_qty, 52)

    # ------------------------------------------------------------------
    # B-2 — une sortie supérieure au résiduel est refusée (INV-006)
    # ------------------------------------------------------------------
    def test_outflow_beyond_residual_is_refused(self):
        """FLOW-004, chemin d'erreur : 50 puis 40 cartons sur une palette de 72.

        Le flux est une **livraison sortante**, pas un transfert interne, et ce
        n'est pas un détail : lorsqu'un transfert interne emporte le reliquat
        entier d'un colis, Odoo repackage la marchandise à destination et les
        cartons ne quittent jamais la palette. C'est un déménagement, pas une
        sortie — et le module doit précisément ne rien décompter dans ce cas.
        """
        product = self._product("Article Depassement")
        package = self._package_with_quant(product, 72, name="PACK-OVER")
        pallet = self._pallet(product, package, 72)
        picking_type_out = self.env.ref("stock.picking_type_out")

        self._validate_move(
            product, 50, force_quantity=50, picking_type=picking_type_out
        )
        pallet.invalidate_recordset()
        self.assertEqual(pallet.residual_carton_qty, 22)

        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._validate_move(
                product, 40, force_quantity=40, picking_type=picking_type_out
            )
        self.env.invalidate_all()

        self.assertEqual(
            pallet.residual_carton_qty, 22, "la transaction fautive est annulée"
        )
        self.assertNotEqual(pallet.state, "depleted")
        self.assertTrue(pallet.is_open)

    def test_recompute_still_clamps_physical_overflow(self):
        """Le filet de sécurité borne, il ne lève jamais (régime non strict)."""
        product = self._product("Article Debordement Physique")
        package = self._package_with_quant(product, 72, name="PACK-CLAMP")
        pallet = self._pallet(product, package, 72)

        quant = self.env["stock.quant"].search(
            [("package_id", "=", package.id), ("location_id", "=", self.stock.id)]
        )
        quant.quantity = 80

        pallet._recompute_open_state()
        pallet.invalidate_recordset()

        self.assertEqual(pallet.residual_carton_qty, 72)
        self.assertFalse(pallet.is_open)

    # ------------------------------------------------------------------
    # B-3 — le recalcul converge dans les deux sens
    # ------------------------------------------------------------------
    def test_recompute_restores_lot_lines_after_return_on_multi_lot_pallet(self):
        product, pallet = self._two_lot_pallet("Article Retour Multi-Lots")

        self._validate_outflow(product, 20)
        pallet.invalidate_recordset()
        self.assertEqual(pallet.residual_carton_qty, 52)

        quant = self.env["stock.quant"].search(
            [
                ("package_id", "=", pallet.package_id.id),
                ("location_id", "=", self.stock.id),
            ]
        )
        quant.quantity = 72

        pallet._recompute_open_state()
        pallet.invalidate_recordset()

        self.assertEqual(pallet.residual_carton_qty, 72)
        self.assertEqual(sum(pallet.lot_line_ids.mapped("residual_carton_qty")), 72)
        for line in pallet.lot_line_ids:
            self.assertLessEqual(line.residual_carton_qty, line.carton_qty)
        self.assertFalse(pallet.is_open)
        self.assertEqual(pallet.state, "stored")

    def test_recompute_repairs_pallet_wrongly_depleted(self):
        """Chemin de remédiation des palettes déjà corrompues en base."""
        product, pallet = self._two_lot_pallet("Article Reparation")
        # État corrompu : résiduel à zéro alors que les quants sont intacts.
        pallet._apply_open_state(0, lot_commands=pallet._impute_lot_lines(72))
        pallet.invalidate_recordset()
        self.assertEqual(pallet.state, "depleted")

        pallet._recompute_open_state()
        pallet.invalidate_recordset()

        self.assertEqual(pallet.residual_carton_qty, 72)
        self.assertEqual(sum(pallet.lot_line_ids.mapped("residual_carton_qty")), 72)
        self.assertEqual(pallet.state, "stored")
        self.assertFalse(pallet.is_open)

    def test_recompute_leaves_cancelled_pallet_and_still_aligns_the_others(self):
        """Une palette annoncée puis annulée garde son colis, sans stock : le
        recalcul en masse la laisse annulée au lieu d'échouer sur toute la
        sélection."""
        product = self._product("Article Annulee Recalcul")
        empty_package = self.env["stock.package"].create({"name": "PACK-ANNULEE"})
        cancelled = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": product.id,
                "sanitary_category_id": self.category.id,
                "carton_qty": 72,
                "dimension_id": self.dimension.id,
                "package_id": empty_package.id,
            }
        )
        cancelled._wms_cancel_announced()
        package = self._package_with_quant(product, 72, name="PACK-RECALCUL")
        stored = self._pallet(product, package, 72)
        self.env["stock.quant"].search([("package_id", "=", package.id)]).quantity = 50

        (cancelled | stored)._recompute_open_state()
        (cancelled | stored).invalidate_recordset()

        self.assertEqual(cancelled.state, "cancelled")
        self.assertEqual(stored.residual_carton_qty, 50)
        self.assertTrue(stored.is_open)

    def test_recompute_leaves_draft_pallet_not_yet_received(self):
        """Une palette annoncée, pas encore reçue, a un colis sans stock : le
        recalcul la laisse en brouillon avec ses cartons annoncés, au lieu de
        l'écrire « épuisée » (recette 20.0 du client)."""
        product = self._product("Article Brouillon Recalcul")
        empty_package = self.env["stock.package"].create({"name": "PACK-BROUILLON"})
        draft = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": product.id,
                "sanitary_category_id": self.category.id,
                "carton_qty": 72,
                "dimension_id": self.dimension.id,
                "package_id": empty_package.id,
            }
        )
        self.assertEqual(draft.state, "draft")

        draft._recompute_open_state()
        draft.invalidate_recordset()

        self.assertEqual(draft.state, "draft")
        self.assertEqual(draft.residual_carton_qty, 72)
        self.assertFalse(draft.is_open)

    # ------------------------------------------------------------------
    # B-4 — le volet interface : filtre et tri de FLOW-005
    # ------------------------------------------------------------------
    def _search_view_filter(self, name):
        view = self.env.ref("wms_pallet.wms_pallet_view_search")
        nodes = etree.fromstring(view.arch).xpath("//filter[@name='%s']" % name)
        self.assertTrue(nodes, "Le filtre %s doit exister dans la vue de recherche" % name)
        return nodes[0]

    def test_open_pallet_search_filter_exists_and_matches(self):
        full_product = self._product("Article Vue Plein")
        full_pallet = self._pallet(
            full_product, self._package_with_quant(full_product, 72, name="PK-V1"), 72
        )
        open_product = self._product("Article Vue Entame")
        open_pallet = self._pallet(
            open_product, self._package_with_quant(open_product, 72, name="PK-V2"), 72
        )
        self._validate_outflow(open_product, 20)
        empty_product = self._product("Article Vue Vide")
        empty_pallet = self._pallet(
            empty_product, self._package_with_quant(empty_product, 72, name="PK-V3"), 72
        )
        self._validate_outflow(empty_product, 72)

        node = self._search_view_filter("filter_open")
        self.assertEqual(node.get("string"), "Palettes entamées")
        matched = self.env["wms.pallet"].search(safe_eval(node.get("domain")))

        self.assertIn(open_pallet, matched)
        self.assertNotIn(full_pallet, matched)
        self.assertNotIn(empty_pallet, matched)

    def test_open_pallets_sorted_by_residual_then_expiry(self):
        owner = self.env["res.partner"].create({"name": "Client Tri"})
        specs = [
            ("Tri A", 10, date(2026, 12, 31)),
            ("Tri B", 20, date(2026, 10, 15)),
            ("Tri C", 30, date(2026, 11, 30)),
        ]
        pallets = {}
        for index, (label, residual, expiry) in enumerate(specs):
            product = self._product(label)
            package = self._package_with_quant(product, 72, name="PK-TRI-%s" % index)
            pallet = self._pallet(
                product,
                package,
                72,
                lot_line_ids=[(0, 0, {"expiry_date": expiry, "carton_qty": 72})],
                owner=owner,
            )
            self._validate_outflow(product, 72 - residual)
            pallet.invalidate_recordset()
            self.assertEqual(pallet.residual_carton_qty, residual)
            pallets[label] = pallet

        view = self.env.ref("wms_pallet.wms_pallet_view_list_open")
        order = etree.fromstring(view.arch).get("default_order")
        self.assertEqual(order, "residual_carton_qty asc, expiry_date asc")

        action = self.env.ref("wms_pallet.wms_pallet_action_open")
        domain = safe_eval(action.domain) + [("owner_id", "=", owner.id)]
        found = self.env["wms.pallet"].search(domain, order=order)

        self.assertEqual(
            found.ids,
            [pallets["Tri A"].id, pallets["Tri B"].id, pallets["Tri C"].id],
            "résiduel croissant d'abord — l'ordre par DLC seule serait B, C, A",
        )

    # ------------------------------------------------------------------
    # M-5 — la somme des lignes ne se contourne par aucune clé de contexte
    # ------------------------------------------------------------------
    def test_lot_line_sum_cannot_be_bypassed_by_context(self):
        _product, pallet = self._two_lot_pallet("Article Contournement")
        line = pallet.lot_line_ids.filtered(
            lambda lot: lot.expiry_date == date(2026, 10, 15)
        )

        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.with_context(wms_imputation=True).write({"residual_carton_qty": 1})
            self.env.cr.flush()
        self.env.invalidate_all()

        self.assertEqual(pallet.residual_carton_qty, 72)
        self.assertEqual(sum(pallet.lot_line_ids.mapped("residual_carton_qty")), 72)

    def test_lot_line_create_breaking_sum_is_refused(self):
        _product, pallet = self._two_lot_pallet("Article Creation Somme")

        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.env["wms.pallet.lot"].create(
                {
                    "pallet_id": pallet.id,
                    "expiry_date": date(2027, 1, 15),
                    "carton_qty": 5,
                }
            )
            self.env.cr.flush()
        self.env.invalidate_all()

        self.assertEqual(len(pallet.lot_line_ids), 2)

    def test_lot_line_unlink_breaking_sum_is_refused(self):
        _product, pallet = self._two_lot_pallet("Article Suppression Somme")
        line = pallet.lot_line_ids.filtered(
            lambda lot: lot.expiry_date == date(2026, 10, 15)
        )

        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.unlink()
            self.env.cr.flush()
        self.env.invalidate_all()

        self.assertEqual(len(pallet.lot_line_ids), 2)
