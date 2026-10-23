# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Troisième niveau de validation conditionnel — TASK-095.

La règle métier ne rend N3 obligatoire que « si valeur déclarée > seuil
OU écart > 5 % ». Le seuil n'y est pas chiffré : il devient un réglage, livré
dans la position qui exige N3 partout, de sorte qu'une mise à jour ne rend
jamais le circuit plus permissif (INV-146).
"""
import math
from ast import literal_eval

from odoo.exceptions import UserError, ValidationError
from odoo.fields import Command
from odoo.tests.common import TransactionCase


def _wms_category_vals(env):
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref(
        "wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False
    )
    return {"wms_zone_category_id": category.id} if category else {}


class TestN3Conditionnel(TransactionCase):
    """INV-146, INV-147, INV-148 et la règle N3 conditionnelle."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.warehouse = cls.env.ref("stock.warehouse0")
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article N3 conditionnel",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )

    def tearDown(self):
        # Le mode est une donnée de société : le laisser basculé ferait passer
        # les tests suivants sous un autre régime que celui qu'ils croient.
        self.company.write({"wms_n3_mode": "toujours", "wms_seuil_n3": 0.0})
        super().tearDown()

    def _make_reception(self, declared_value=1000.0):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse.in_type_id.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 10.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier.id,
                            "location_dest_id": self.stock.id,
                        },
                    )
                ],
            }
        )
        if "wms_valeur_declaree" in picking._fields:
            picking.wms_valeur_declaree = declared_value
        return picking

    def _arm_conditional(self, seuil=5000.0, taux=5.0):
        self.company.write(
            {
                "wms_n3_mode": "conditionnel",
                "wms_seuil_n3": seuil,
                "wms_taux_ecart_n3": taux,
            }
        )

    # ------------------------------------------------------------------
    # INV-146 — le livré n'est jamais plus permissif qu'avant
    # ------------------------------------------------------------------

    def test_mode_always_requires_n3_on_every_reception(self):
        """Le mode « toujours » exige N3 sur toute réception.

        Une politique livrée peut être conditionnelle, mais « toujours »
        reste le choix d'une société qui veut tout faire relire.
        """
        self.company.write({"wms_n3_mode": "toujours", "wms_seuil_n3": 0.0})
        petite = self._make_reception(declared_value=1.0)
        grosse = self._make_reception(declared_value=9_999_999.0)
        self.assertTrue(petite.wms_n3_requis)
        self.assertTrue(grosse.wms_n3_requis)

    def test_outgoing_picking_never_carries_the_incoming_condition(self):
        """Les paliers de sortie ont leurs propres définitions."""
        sortie = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse.out_type_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.env.ref(
                    "stock.stock_location_customers"
                ).id,
            }
        )
        self.assertFalse(sortie.wms_n3_requis)

    # ------------------------------------------------------------------
    # La règle N3 elle-même
    # ------------------------------------------------------------------

    def test_declared_value_above_threshold_requires_n3(self):
        """« Obligatoire si valeur déclarée > seuil »."""
        self._arm_conditional(seuil=5000.0)
        self.assertTrue(self._make_reception(declared_value=5000.01).wms_n3_requis)

    def test_declared_value_below_threshold_does_not_require_n3(self):
        """En dessous du seuil et sans écart, le circuit s'allège."""
        self._arm_conditional(seuil=5000.0)
        self._patch_control(announced=100, received=100, gap=0)
        self.assertFalse(self._make_reception(declared_value=4999.99).wms_n3_requis)

    def test_threshold_is_strictly_greater_not_equal(self):
        """« > seuil » se lit strictement : la valeur égale ne déclenche pas."""
        self._arm_conditional(seuil=5000.0)
        self._patch_control(announced=100, received=100, gap=0)
        self.assertFalse(self._make_reception(declared_value=5000.0).wms_n3_requis)

    def test_gap_above_rate_requires_n3_even_below_threshold(self):
        """« OU écart > 5 % » — l'écart déclenche seul, sous le seuil.

        L'écart réel se calcule depuis la fiche de contrôle, dont les
        compteurs sont calculés et stockés : les fabriquer ici testerait la
        fiche, pas la règle. C'est donc le ratio qui est substitué, pour
        éprouver exactement ce que la règle demande — le « OU ».
        """
        self._arm_conditional(seuil=5000.0, taux=5.0)
        self._patch_control(announced=100, received=100, gap=0)
        self.patch(
            type(self.env["stock.picking"]),
            "_wms_n3_ecart_ratio",
            lambda picking: 6.0,
        )
        picking = self._make_reception(declared_value=100.0)
        self.assertTrue(
            picking.wms_n3_requis,
            "Un écart de 6 % dépasse le taux : N3 redevient obligatoire même "
            "sur une réception de faible valeur",
        )

    def test_gap_below_rate_leaves_the_circuit_light(self):
        """Sous le seuil et sous le taux, les deux branches du « OU » sont fausses."""
        self._arm_conditional(seuil=5000.0, taux=5.0)
        self._patch_control(announced=100, received=100, gap=0)
        self.patch(
            type(self.env["stock.picking"]),
            "_wms_n3_ecart_ratio",
            lambda picking: 4.0,
        )
        self.assertFalse(self._make_reception(declared_value=100.0).wms_n3_requis)

    def test_gap_rate_is_strictly_greater_not_equal(self):
        """« > 5 % » se lit strictement, comme le seuil de valeur."""
        self._arm_conditional(seuil=5000.0, taux=5.0)
        self._patch_control(announced=100, received=100, gap=0)
        self.patch(
            type(self.env["stock.picking"]),
            "_wms_n3_ecart_ratio",
            lambda picking: 5.0,
        )
        self.assertFalse(self._make_reception(declared_value=100.0).wms_n3_requis)

    def test_gap_ratio_is_zero_without_a_control_sheet(self):
        """Sans fiche de contrôle, le ratio vaut zéro et ne lève pas.

        La règle, elle, ne s'en contente pas : l'écart non mesurable exige N3
        (voir `test_unmeasurable_gap_requires_n3`). Ce test fige le seul
        contrat du calcul — il ne lève jamais.
        """
        picking = self._make_reception()
        self.assertEqual(picking._wms_n3_ecart_ratio(), 0.0)

    # ------------------------------------------------------------------
    # INV-147 — le mode ne s'arme jamais à vide
    # ------------------------------------------------------------------

    def test_conditional_mode_refuses_an_empty_threshold(self):
        """Armer le mode sans seuil rendrait N3 exigible au hasard."""
        with self.assertRaises(ValidationError):
            self.company.write(
                {"wms_n3_mode": "conditionnel", "wms_seuil_n3": 0.0}
            )

    def test_threshold_cannot_be_emptied_while_conditional(self):
        """Le garde-fou tient aussi à la seconde écriture, pas qu'à la première."""
        self._arm_conditional(seuil=5000.0)
        with self.assertRaises(ValidationError):
            self.company.wms_seuil_n3 = 0.0

    # ------------------------------------------------------------------
    # Le palier lui-même
    # ------------------------------------------------------------------

    def test_tier_definition_carries_the_condition(self):
        """Sans le domaine resserré, la règle ne serait jamais consultée."""
        tier = self.env.ref("wms_picking_workflow.tier_def_incoming_n3")
        domain = literal_eval(tier.definition_domain)
        self.assertIn(("wms_n3_requis", "=", True), domain)
        self.assertIn(("picking_type_code", "=", "incoming"), domain)

    def test_the_reception_validation_tier_is_untouched(self):
        """La validation de la réception reste obligatoire sur toute réception
        d'une société logistique 3PL, sans condition N3."""
        tier = self.env.ref("wms_picking_workflow.tier_def_incoming_n2")
        domain = literal_eval(tier.definition_domain)
        self.assertEqual(
            domain,
            [("picking_type_code", "=", "incoming"), ("company_id.wms_3pl", "=", True)],
        )

    # ------------------------------------------------------------------
    # Le pari central : le circuit compose réellement les paliers d'après
    # un champ calculé non stocké (D-095-2)
    # ------------------------------------------------------------------

    def _tier_definitions_of(self, picking):
        return picking.review_ids.definition_id

    def test_circuit_composes_the_final_validation_above_the_threshold(self):
        """Au-dessus du seuil, le circuit réel porte bien la validation finale.

        C'est la seule preuve que `filtered_domain` sait lire un champ calculé
        non stocké au moment où les paliers se composent. Sans ce test, la
        décision de conception D-095-2 ne serait protégée par rien.
        """
        self._arm_conditional(seuil=5000.0)
        picking = self._make_reception(declared_value=9000.0)
        picking.request_validation()
        group = self.env.ref("wms_picking_workflow.group_n3_resp_logistique")
        self.assertIn(
            group,
            self._tier_definitions_of(picking).reviewer_group_id,
            "Au-dessus du seuil, le responsable logistique doit figurer au circuit",
        )
        self.assertEqual(len(picking.review_ids), 2)

    def test_circuit_stops_at_the_reception_validation_below_the_threshold(self):
        """Sous le seuil et sans écart, le circuit n'a que la validation de la
        réception."""
        self._arm_conditional(seuil=5000.0)
        self._patch_control(announced=100, received=100, gap=0)
        picking = self._make_reception(declared_value=100.0)
        picking.request_validation()
        group = self.env.ref("wms_picking_workflow.group_n3_resp_logistique")
        self.assertNotIn(
            group, self._tier_definitions_of(picking).reviewer_group_id
        )
        self.assertEqual(len(picking.review_ids), 1)

    def test_mode_always_composes_the_final_validation(self):
        """Mode « toujours » : les deux paliers, quelle que soit la valeur."""
        self.company.write({"wms_n3_mode": "toujours", "wms_seuil_n3": 0.0})
        picking = self._make_reception(declared_value=1.0)
        picking.request_validation()
        self.assertEqual(len(picking.review_ids), 2)

    # ------------------------------------------------------------------
    # Une approbation, et la validation finale au-delà du seuil (2026-10-15)
    # ------------------------------------------------------------------

    def _approver(self, login, group):
        return self.env["res.users"].create(
            {
                "name": login,
                "login": "%s@n3.test" % login,
                "group_ids": [
                    Command.set(
                        [
                            self.env.ref("stock.group_stock_user").id,
                            self.env.ref("wms_picking_workflow.%s" % group).id,
                        ]
                    )
                ],
            }
        )

    def test_below_the_threshold_one_approval_validates_the_reception(self):
        self._arm_conditional(seuil=5000.0)
        self._patch_control(announced=100, received=100, gap=0)
        picking = self._make_reception(declared_value=100.0)
        picking.request_validation()
        approver = self._approver("reception_validation", "group_n2_chef_entrepot")
        picking.with_user(approver).validate_tier()
        picking.invalidate_recordset(["validation_status"])
        self.assertEqual(picking.validation_status, "validated")
        self.assertEqual(picking.review_ids.done_by, approver)

    def test_above_the_threshold_the_final_validation_follows_the_approval(self):
        self._arm_conditional(seuil=5000.0)
        self._patch_control(announced=100, received=100, gap=0)
        picking = self._make_reception(declared_value=9000.0)
        picking.request_validation()
        self.assertEqual(
            list(picking.review_ids.sorted("sequence").definition_id),
            [
                self.env.ref("wms_picking_workflow.tier_def_incoming_n2"),
                self.env.ref("wms_picking_workflow.tier_def_incoming_n3"),
            ],
            "la validation finale vient après l'approbation",
        )
        approver = self._approver("reception_validation", "group_n2_chef_entrepot")
        final = self._approver("final_validation", "group_n3_resp_logistique")
        picking.with_user(approver).validate_tier()
        picking.invalidate_recordset(["validation_status"])
        self.assertNotEqual(
            picking.validation_status, "validated", "la validation finale manque"
        )
        picking.with_user(final).validate_tier()
        picking.invalidate_recordset(["validation_status"])
        self.assertEqual(picking.validation_status, "validated")
        first, second = picking.review_ids.sorted("sequence")
        self.assertEqual(first.done_by, approver)
        self.assertEqual(second.done_by, final)

    # ------------------------------------------------------------------
    # Le circuit composé trop tôt ne doit pas laisser valider sans N3
    # ------------------------------------------------------------------

    def test_validation_refused_when_the_rule_changed_after_the_circuit(self):
        """Un circuit composé avant la règle ne doit pas faire échapper à N3.

        Les paliers ne se composent qu'une fois, à la demande de validation, et
        rien ne les recompose ensuite. Si la règle devient plus exigeante après
        coup — ici parce que le seuil est abaissé —, la réception garderait un
        circuit sans validation finale et se validerait sans le responsable
        logistique.

        L'autre chemin vers le même état est la valeur déclarée qui monte quand
        des palettes sont rattachées : elle est calculée et stockée, donc son
        recalcul ne passe pas par `write()` et ne bute pas sur le verrou
        d'OCA — verrou qui, lui, refuse bien une écriture directe pendant la
        validation.
        """
        self._arm_conditional(seuil=5000.0)
        self._patch_control(announced=100, received=100, gap=0)
        picking = self._make_reception(declared_value=100.0)
        picking.request_validation()
        self.assertEqual(len(picking.review_ids), 1)
        self.company.wms_seuil_n3 = 50.0
        picking.invalidate_recordset(["wms_n3_requis"])
        self.assertTrue(picking.wms_n3_requis)
        with self.assertRaises(UserError):
            picking._wms_check_n3_tier_present()

    def test_direct_write_of_the_declared_value_stays_locked(self):
        """OCA refuse déjà l'écriture directe d'un champ pendant la validation.

        Ce test fige cette garantie voisine : elle ferme le chemin le plus
        évident, et c'est pourquoi le contrôle de `button_validate` ne vise que
        le recalcul et le changement de règle.
        """
        self._arm_conditional(seuil=5000.0)
        self._patch_control(announced=100, received=100, gap=0)
        picking = self._make_reception(declared_value=100.0)
        picking.request_validation()
        with self.assertRaises(ValidationError):
            picking.wms_valeur_declaree = 2_000_000.0

    def test_validation_allowed_when_the_circuit_matches_the_rule(self):
        """Un circuit conforme à la règle ne déclenche aucun refus."""
        self._arm_conditional(seuil=5000.0)
        picking = self._make_reception(declared_value=9000.0)
        picking.request_validation()
        # Ne lève pas : le palier N3 est bien au circuit.
        picking._wms_check_n3_tier_present()

    # ------------------------------------------------------------------
    # Écart : rien d'annoncé mais des palettes reçues
    # ------------------------------------------------------------------

    def _patch_no_control(self):
        """Aucune fiche de contrôle : l'écart n'est pas mesurable."""
        self.patch(
            type(self.env["stock.picking"]),
            "_wms_n3_control_sheet",
            lambda picking: None,
        )

    def _patch_control(self, announced, received, gap):
        """Substituer la fiche trouvée, pas le calcul : c'est lui qu'on teste.

        La substitution porte sur la couture de ce module — la méthode qui va
        chercher la fiche — et non sur le modèle optionnel lui-même, qui
        n'existe pas quand `wms_picking_workflow` est installé seul.

        Les compteurs de `wms.reception.control` sont calculés et stockés ; les
        fabriquer exigerait un listing et des palettes, et testerait la fiche
        plutôt que la règle d'écart.
        """

        class _Control:
            announced_pallet_qty = announced
            received_pallet_qty = received
            gap_pallet_qty = gap

            def __bool__(self):
                return True

        sheet = _Control()
        self.patch(
            type(self.env["stock.picking"]),
            "_wms_n3_control_sheet",
            lambda picking: sheet,
        )

    def test_nothing_announced_but_pallets_received_is_the_maximum_gap(self):
        """Annoncé zéro, reçu quarante : écart maximal, pas absence d'écart.

        Le rapporter à zéro laisserait passer l'anomalie la plus grave — un
        camion entier arrivé sans annonce.

        L'assertion portait auparavant sur la valeur `100.0`. C'était le
        plafond lui-même qui faisait le défaut : le taux autorisé peut valoir
        100, et la comparaison étant stricte, `100.0 > 100.0` est faux — une
        société réglée à 100 perdait N3 sur ce cas précis. Sans référence
        annoncée, l'écart n'a pas de borne haute ; le test dit désormais cela,
        et se garde d'épingler un nombre qui redeviendrait une limite.
        """
        self._patch_control(announced=0, received=40, gap=-40)
        ratio = self._make_reception()._wms_n3_ecart_ratio()
        self.assertTrue(math.isinf(ratio))
        self.assertGreater(ratio, 100.0)

    def test_nothing_announced_and_nothing_received_has_no_gap(self):
        """Rien annoncé, rien reçu : il n'y a pas d'écart à mesurer."""
        self._patch_control(announced=0, received=0, gap=0)
        self.assertEqual(self._make_reception()._wms_n3_ecart_ratio(), 0.0)

    def test_gap_ratio_is_computed_from_the_announced_quantity(self):
        """Dix palettes manquantes sur cent annoncées font 10 %."""
        self._patch_control(announced=100, received=90, gap=-10)
        self.assertEqual(self._make_reception()._wms_n3_ecart_ratio(), 10.0)

    # ------------------------------------------------------------------
    # L'écran Réglages doit pouvoir armer le mode
    # ------------------------------------------------------------------

    def test_settings_screen_can_arm_the_conditional_mode(self):
        """Mode et seuil saisis ensemble doivent s'enregistrer ensemble.

        Des champs liés s'inverseraient un par un : le mode serait écrit avant
        le seuil, la contrainte lèverait, et personne ne pourrait jamais armer
        le mode conditionnel depuis l'écran — la fonction serait livrée
        inatteignable.
        """
        settings = self.env["res.config.settings"].create(
            {
                "wms_n3_mode": "conditionnel",
                "wms_seuil_n3": 7500.0,
                "wms_taux_ecart_n3": 5.0,
            }
        )
        settings.execute()
        self.assertEqual(self.company.wms_n3_mode, "conditionnel")
        self.assertEqual(self.company.wms_seuil_n3, 7500.0)

    def test_settings_screen_reads_back_the_current_values(self):
        """L'écran doit montrer ce que la société porte, pas un défaut."""
        self._arm_conditional(seuil=1234.0, taux=7.0)
        values = self.env["res.config.settings"].get_values()
        self.assertEqual(values["wms_n3_mode"], "conditionnel")
        self.assertEqual(values["wms_seuil_n3"], 1234.0)
        self.assertEqual(values["wms_taux_ecart_n3"], 7.0)

    # ------------------------------------------------------------------
    # Le contournement fermé par la revue de sécurité
    # ------------------------------------------------------------------

    def test_requirement_never_retreats_once_the_circuit_was_composed(self):
        """Une exigence née une fois ne se retire pas en baissant la valeur.

        `restart_validation()` d'OCA n'est protégé par aucun groupe, et le
        recalcul d'un champ stocké ne bute pas sur le verrou d'écriture sous
        validation. Sans verrou, quiconque peut écrire sur la réception
        ramènerait la valeur sous le seuil, relancerait la validation, et
        ferait entrer la marchandise d'un client avec une seule approbation.
        """
        self._arm_conditional(seuil=5000.0)
        self._patch_control(announced=100, received=100, gap=0)
        picking = self._make_reception(declared_value=9000.0)
        picking.request_validation()
        self.assertEqual(len(picking.review_ids), 2)
        self.assertTrue(picking.wms_n3_verrouille)

        # La valeur retombe sous le seuil, et le circuit est relancé.
        picking.restart_validation()
        picking.wms_valeur_declaree = 100.0
        picking.invalidate_recordset(["wms_n3_requis"])
        self.assertTrue(
            picking.wms_n3_requis,
            "Le verrou doit tenir : l'exigence ne retombe pas",
        )
        picking.request_validation()
        self.assertEqual(
            len(picking.review_ids),
            2,
            "Le circuit recomposé doit encore porter la validation finale",
        )

    def test_button_validate_refuses_a_stale_circuit(self):
        """Le garde-fou doit tenir depuis le bouton, pas seulement en méthode.

        Sans ce test, retirer l'appel de `button_validate` laisserait toute la
        suite au vert et rouvrirait le contournement de la règle N3.
        """
        self._arm_conditional(seuil=5000.0)
        self._patch_control(announced=100, received=100, gap=0)
        picking = self._make_reception(declared_value=100.0)
        picking.request_validation()
        self.assertEqual(len(picking.review_ids), 1)
        self.company.wms_seuil_n3 = 50.0
        picking.invalidate_recordset(["wms_n3_requis"])
        with self.assertRaises(UserError):
            picking.button_validate()

    # ------------------------------------------------------------------
    # L'écart non mesurable ferme la règle
    # ------------------------------------------------------------------

    def test_unmeasurable_gap_requires_n3(self):
        """Sans fiche de contrôle, la moitié de la règle est aveugle.

        Conclure « pas d'écart » à partir de rien affaiblirait un contrôle
        obligatoire — désinstaller le module de contrôle de réception
        suffirait, sans le moindre signal.
        """
        self._arm_conditional(seuil=5000.0)
        self._patch_no_control()
        self.assertTrue(self._make_reception(declared_value=100.0).wms_n3_requis)

    # ------------------------------------------------------------------
    # Le taux reste un pourcentage
    # ------------------------------------------------------------------

    def test_gap_rate_must_stay_a_percentage(self):
        """Un taux hors bornes neutraliserait la moitié de la règle en silence."""
        for invalide in (0.0, -1.0, 100.01):
            with self.assertRaises(ValidationError):
                self.company.wms_taux_ecart_n3 = invalide

    # ------------------------------------------------------------------
    # Traçabilité du seuil
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Constats de la revue indépendante du 2026-09-15
    # ------------------------------------------------------------------

    def test_control_sheet_lookup_survives_an_unsaved_record(self):
        """Le garde-fou des enregistrements non sauvés doit s'exécuter (D1).

        La ligne visée testait `models.NewId`, un nom qui n'existe plus dans
        `odoo.models` en 19.0 — il vit dans `odoo.orm.identifiers`. Elle levait
        donc `AttributeError` dès qu'elle était atteinte, c'est-à-dire en mode
        conditionnel sur une base où la fiche de contrôle est installée. Aucun
        test ne l'atteignait : tous sortaient plus tôt ou remplaçaient la
        méthode. Celui-ci l'atteint.
        """
        if "wms.reception.control" not in self.env:
            self.skipTest(
                "wms.reception.control n'est pas installé — la ligne gardée "
                "n'est pas atteignable dans cette exécution."
            )
        # Un saut silencieux ferait croire ce test vert alors qu'il n'a rien
        # exécuté : dire tout haut que le modèle est bien là.
        self.assertIn("wms.reception.control", self.env)
        self._arm_conditional()
        brouillon = self.env["stock.picking"].new(
            {"picking_type_id": self.warehouse.in_type_id.id}
        )
        self.assertIsNone(brouillon._wms_n3_control_sheet())
        enregistree = self._make_reception(declared_value=100.0)
        # Enregistrée sans fiche : la recherche ne rend rien (un jeu vide, pas
        # None : seul le garde des enregistrements non sauvés rend None).
        self.assertFalse(enregistree._wms_n3_control_sheet())

    def test_the_lock_cannot_be_written_back_to_false(self):
        """« Il ne retombe jamais » doit être appliqué, pas seulement écrit (H-2).

        `readonly=True` ne vit que dans la description envoyée au client ; le
        serveur ne le vérifie pas à l'écriture. Sans garde, tout profil pouvant
        écrire sur la réception remettait le verrou à faux, puis recomposait un
        circuit à deux niveaux — `restart_validation()` d'OCA n'étant protégé
        par aucun groupe.
        """
        self._arm_conditional(seuil=5000.0)
        picking = self._make_reception(declared_value=9000.0)
        picking.request_validation()
        self.assertTrue(picking.wms_n3_verrouille)
        # Emprunter le chemin réel : `restart_validation()` délie les revues,
        # si bien que la garde d'écriture d'OCA ne s'interpose plus. Sans cela
        # le test passerait sur l'exception d'OCA — `ValidationError` hérite de
        # `UserError` — sans jamais atteindre la garde qu'il prétend éprouver.
        picking.restart_validation()
        with self.assertRaises(UserError) as leve, self.cr.savepoint():
            picking.write({"wms_n3_verrouille": False})
        self.assertIn("ne se retire pas", str(leve.exception))
        self.assertTrue(picking.wms_n3_verrouille)

    def test_the_lock_resists_sudo_too(self):
        """L'invariant vaut aussi sous `sudo()` : ce n'est pas une habilitation."""
        self._arm_conditional(seuil=5000.0)
        picking = self._make_reception(declared_value=9000.0)
        picking.request_validation()
        picking.restart_validation()
        with self.assertRaises(UserError) as leve, self.cr.savepoint():
            picking.sudo().write({"wms_n3_verrouille": False})
        self.assertIn("ne se retire pas", str(leve.exception))
        self.assertTrue(picking.wms_n3_verrouille)

    def test_the_value_that_founded_the_requirement_is_recorded(self):
        """On doit pouvoir dire, après coup, sur quel montant l'exigence a été jugée."""
        self._arm_conditional(seuil=5000.0)
        picking = self._make_reception(declared_value=9000.0)
        picking.request_validation()
        self.assertAlmostEqual(picking.wms_n3_valeur_retenue, 9000.0, places=2)

    def test_nothing_announced_still_requires_n3_when_the_rate_is_one_hundred(self):
        """Un taux de 100 ne doit pas rendre muette l'anomalie la plus grave (D3).

        Le calcul plafonnait ce cas à 100,0 et la comparaison est stricte :
        `100.0 > 100.0` est faux. Une société réglée à 100 perdait donc N3 sur
        un camion entièrement non annoncé — le cas que ce branchement existe
        précisément pour attraper.
        """
        self._arm_conditional(seuil=999999.0, taux=100.0)
        self._patch_control(announced=0.0, received=5.0, gap=-5.0)
        picking = self._make_reception(declared_value=10.0)
        self.assertTrue(picking.wms_n3_requis)

    def test_a_foreign_tier_at_the_default_sequence_does_not_satisfy_the_guard(self):
        """La garde se juge sur le groupe, jamais sur un rang (M-1).

        `tier.definition` donne 30 par défaut à toute définition : le repli sur
        le rang acceptait donc n'importe quel palier ajouté, y compris un palier
        confié à un relecteur nommé, qui ne porte aucun groupe. Une garde
        toujours vraie ne garde rien.
        """
        n3 = self.env.ref("wms_picking_workflow.tier_def_incoming_n3")
        # N3 ne porte plus le rang par défaut (il est demandé en dernier) :
        # la copie reçoit donc explicitement celui d'une définition neuve.
        default_rank = self.env["tier.definition"].default_get(["sequence"])["sequence"]
        etranger = n3.copy(
            {
                "name": "Palier étranger au rang par défaut",
                "reviewer_group_id": self.env.ref("stock.group_stock_manager").id,
                "definition_domain": "[]",
                "sequence": default_rank,
            }
        )
        self.assertEqual(
            etranger.sequence,
            30,
            "le rang par défaut de tier.definition n'est plus 30 : ce test perd son objet",
        )
        n3.active = False
        self._arm_conditional(seuil=5000.0)
        picking = self._make_reception(declared_value=9000.0)
        picking.request_validation()
        self.assertTrue(picking.review_ids, "aucun circuit composé : le test perd son objet")
        self.assertIn(
            30,
            picking.review_ids.definition_id.mapped("sequence"),
            "aucun palier au rang 30 : le repli retiré n'est pas éprouvé",
        )
        # Appeler la garde elle-même : `button_validate()` lève aussi pour des
        # raisons étrangères — paliers en attente —, ce qui ferait passer ce
        # test sans qu'il ait rien éprouvé.
        with self.assertRaises(UserError) as leve, self.cr.savepoint():
            picking._wms_check_n3_tier_present()
        self.assertIn("responsable logistique", str(leve.exception))

    def test_threshold_changes_are_audited(self):
        """Abaisser le seuil, valider, le remonter ne doit pas être invisible."""
        rule = self.env.ref(
            "wms_picking_workflow.auditlog_rule_res_company_n3",
            raise_if_not_found=False,
        )
        self.assertTrue(rule, "La règle d'audit sur la société doit exister")
        self.assertEqual(rule.state, "confirmed", "Une règle en brouillon ne journalise rien")
        self.assertEqual(rule.log_type, "full", "Seul `full` conserve la valeur d'avant")
