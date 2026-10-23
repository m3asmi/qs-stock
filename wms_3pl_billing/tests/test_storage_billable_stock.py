# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""
Verrouillage du « Stock facturable » (modèle non forfaitaire).

Périmètre verrouillé ici : la chaîne complète
``wms.billing.stock.basis._wms_measure_period`` → ``ContractLine._qty_storage``,
c'est-à-dire **la mesure elle-même**, et plus seulement la façon dont une somme
consomme des lignes déjà déposées.

Ce que TASK-078 avait dû supposer, ce fichier le prouve
=======================================================

La première version de ce fichier (TASK-078) fabriquait des lignes
``wms.stock.snapshot`` à la main et notait, en toutes lettres, que chaque
fixture représentait « le nombre de palettes qu'un ``wms.stock.snapshot``
correctement peuplé DEVRAIT porter selon la règle ». Cette supposition était
fausse en production : l'unique peupleur du relevé
(``_compute_qty_at_date``) calcule un stock physique **net** en unité produit,
ce qui facturait 470 au lieu de 650 sur l'exemple de référence et faisait
disparaître toute palette entrée puis sortie dans le même mois.

L'assiette vient désormais de ``wms.billing.stock.basis``, alimentée par les
**palettes réelles** (``wms.pallet``) : les fixtures ci-dessous créent donc des
palettes, pas des lignes de relevé, et il n'y a plus de supposition entre le
test et la facture. ``wms.stock.snapshot`` garde son sens de relevé
d'inventaire physique et n'est plus lu par l'entreposage — voir
``docs/analysis/2026-09-07_base_stock_facturable_ecart_S5.md`` (option D).

Table des évènements du Stock facturable, une ligne = un test :

    Réception client                -> test_table_reception_client_augmente_assiette
    Livraison client                -> test_table_livraison_client_ne_diminue_pas_assiette
    Transfert C1 -> C2               -> test_table_transfert_c1_c2_sans_effet
    Déplacement R2 -> R8             -> test_table_deplacement_rayon_sans_effet
    Passage zone tampon -> chambre   -> test_table_zone_tampon_vers_chambre_sans_effet
    Inventaire sans correction      -> test_table_inventaire_sans_correction_sans_effet
    Ajustement validé               -> test_table_ajustement_positif_entre_comme_une_entree
                                        test_table_ajustement_negatif_ne_sort_pas_de_lassiette
"""
import datetime

from freezegun import freeze_time
from psycopg2 import IntegrityError

from odoo.exceptions import UserError
from odoo.tests import common, tagged
from odoo.tools import mute_logger

from .common_received_pallets import create_received_pallets


def _wms_category_vals(env):
    """Catégorie ONSSA, uniquement là où le champ existe.

    Le champ vient de wms_zone_constraint et devient obligatoire avec
    wms_onssa_ma ; aucun des deux n'est une dépendance de ce module, d'où la
    double garde (même patron que test_wms_3pl_billing.py).
    """
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref("wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


@tagged("post_install", "-at_install")
class TestWmsStorageBillableStock(common.TransactionCase):
    """Stock facturable = Stock initial + Entrées, jamais - Sorties."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_resp_admin")
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_dg")
        cls.partner = cls.env["res.partner"].create(
            {"name": "Owner Client SF"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Storage Service SF",
                "type": "service",
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(cls.env),
            }
        )
        cls.stored_product = cls.env["product.product"].create(
            {
                "name": "Article entreposé SF",
                "type": "consu",
                "is_storable": True,
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(cls.env),
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.contract = cls.env["contract.contract"].create(
            {"name": "3PL Contract SF", "partner_id": cls.partner.id}
        )
        cls.contract.action_wms_validate()
        cls.tariff = cls.env["wms.tariff.config"].create(
            {
                "contract_id": cls.contract.id,
                "tariff_model": "storage",
                "rate_storage": 260.0,
                # late_rule="none" : la Règle fin de mois (TASK-058) module
                # le TARIF, pas l'assiette. La neutraliser isole la seule
                # question posée ici : combien de palettes entrent dans
                # l'assiette, pas à quel taux. La Règle fin de mois a son propre test en fin
                # de fichier, sur la MÊME assiette.
                "late_rule": "none",
            }
        )
        cls.tariff.action_validate()
        cls.line = cls.env["contract.line"].create(
            {
                "contract_id": cls.contract.id,
                "product_id": cls.product.id,
                "name": "Storage SF",
                "qty_type": "wms_storage",
                "quantity": 1.0,
                "price_unit": 260.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": datetime.date(2026, 5, 1),
            }
        )
        cls.period_start = datetime.date(2026, 5, 1)
        cls.period_end = datetime.date(2026, 5, 31)
        # Avant la période : sert de « stock initial ».
        cls.before_period = datetime.datetime(2026, 4, 15, 8, 0, 0)
        # Pendant la période : sert d'« entrée du mois ».
        cls.in_period = datetime.datetime(2026, 5, 10, 8, 0, 0)
        # Locations propres au test (jamais celles, en nombre incertain, de la
        # base de démonstration) : le test FLOW-081/déplacement a besoin d'au
        # moins 3 chambres internes distinctes pour prouver l'insensibilité de
        # l'assiette à la répartition entre emplacements (table, lignes 3/4/5).
        stock_loc = cls.env.ref("stock.stock_location_stock", raise_if_not_found=False) or (
            cls.env["stock.location"].search([("usage", "=", "internal")], limit=1)
        )
        cls.internal_locations = cls.env["stock.location"].create(
            [
                {"name": "Chambre SF %d" % i, "usage": "internal", "location_id": stock_loc.id}
                for i in range(3)
            ]
        )

    def _loc(self, index=0):
        return self.internal_locations[index]

    # ── Fabrique de preuves : des palettes réelles, plus des lignes de relevé ──

    def _pallet_vals(self, received_on=None, product=None, carton_qty=1, **overrides):
        vals = {
            "owner_id": self.partner.id,
            "product_id": (product or self.product).id,
            "carton_qty": carton_qty,
            "dimension_id": self.dimension.id,
            "reception_datetime": received_on or self.in_period,
            "company_id": self.env.company.id,
        }
        vals.update(overrides)
        return vals

    def _pallet(self, received_on=None, exit_on=None, **overrides):
        """Une palette du client, avec sa date d'entrée et, le cas échéant, de sortie.

        Reçue, donc rangée : une palette en brouillon ne se facture pas.
        ``wms_exit_datetime`` est posé explicitement plutôt que par la
        transition d'état : un test doit pouvoir situer une sortie en avril
        2026, ce qu'un horodatage automatique « maintenant » ne permet pas.
        Le fait que la transition d'état pose bien ce champ toute seule est
        vérifié à part (``test_exit_anchor_est_pose_par_la_transition_detat``).
        """
        pallet = self._pallets(1, received_on, **overrides)
        if exit_on:
            pallet.wms_exit_datetime = exit_on
        return pallet

    def _pallets(self, count, received_on=None, **overrides):
        return create_received_pallets(
            self.env["wms.pallet"],
            [self._pallet_vals(received_on, **overrides) for _ in range(count)],
        )

    def _qty(self):
        return self.line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )

    def _basis(self):
        return self.env["wms.billing.stock.basis"].search(
            [
                ("contract_id", "=", self.contract.id),
                ("period_start", "=", self.period_start),
                ("period_end", "=", self.period_end),
            ]
        )

    # ── FLOW-080 : l'exemple chiffré du Stock facturable ──────────────────

    def test_flow080_exemple_dossier_650_pas_470(self):
        """Exemple : « Stock au 1er du mois : 400 palettes. Entrées : 250 /
        Sorties clients : 180. SORTIES ne sont pas significatives et ne
        concernent pas la facturation. Stock facturable fin de période :
        400 + 250 = 650 palettes. »

        Les 180 sorties clients sont ici RÉELLEMENT représentées — 180
        palettes quittent le dépôt pendant le mois — et l'assiette vaut
        quand même 650. C'est la différence avec la version TASK-078 de ce
        test, qui ne pouvait que s'abstenir de les représenter : la mesure
        les voit maintenant, et ne les déduit pas. 470 est le résultat
        « intuitif » (400 + 250 - 180), et c'est exactement ce que la
        facturation produisait avant ce correctif.
        """
        # Stock initial : 400 palettes déjà en stock avant le 1er mai.
        initial = self._pallets(400, received_on=self.before_period)
        # Entrées du mois : 250 palettes reçues pendant la période.
        self._pallets(250, received_on=self.in_period)
        # Sorties clients : 180 palettes du stock initial repartent le 20 mai.
        initial[:180].write(
            {"wms_exit_datetime": datetime.datetime(2026, 5, 20, 16, 0, 0)}
        )

        qty = self._qty()

        self.assertEqual(
            qty, 650.0, "400 (stock initial) + 250 (entrées), sorties non déduites"
        )
        self.assertNotEqual(
            qty,
            470.0,
            "470 = 400 + 250 - 180 : le résultat 'intuitif' que la règle interdit "
            "explicitement, et que la facturation produisait avant ce correctif",
        )
        # L'assiette doit s'expliquer ligne à ligne devant le client.
        rows = self._basis()
        self.assertEqual(len(rows), 650)
        self.assertEqual(
            len(rows.filtered(lambda r: r.reason == "initial")),
            400,
            "400 palettes présentes à l'ouverture de la période",
        )
        self.assertEqual(
            len(rows.filtered(lambda r: r.reason == "receipt")),
            250,
            "250 palettes reçues pendant la période",
        )
        self.assertEqual(
            len(rows.filtered("exit_datetime")),
            180,
            "les 180 sorties sont tracées dans l'assiette, jamais retranchées",
        )

    # ── Table des évènements du Stock facturable, une ligne = un test ─────

    def test_table_reception_client_augmente_assiette(self):
        """Table, ligne 1 : Réception client -> influence stock physique '+',
        influence facturation entreposage 'Oui'."""
        self._pallets(4, received_on=self.before_period)
        before = self._qty()
        self.assertEqual(before, 4.0)

        # Réception client : +3 palettes.
        self._pallets(3, received_on=self.in_period)
        after = self._qty()

        self.assertEqual(after, before + 3.0)

    def test_table_livraison_client_ne_diminue_pas_assiette(self):
        """Table, ligne 2 : Livraison client -> influence stock physique '-',
        mais l'ASSIETTE d'entreposage n'en tient jamais compte — c'est
        exactement l'objet de la règle.
        """
        # Stock initial 10 palettes, aucune entrée ce mois. Une livraison
        # client de 4 palettes fait tomber le stock PHYSIQUE à 6 — mais
        # l'assiette facturable, elle, reste 10.
        pallets = self._pallets(10, received_on=self.before_period)
        before = self._qty()
        self.assertEqual(before, 10.0)

        pallets[:4].write(
            {"wms_exit_datetime": datetime.datetime(2026, 5, 18, 10, 0, 0)}
        )

        qty = self._qty()

        self.assertEqual(qty, 10.0)
        self.assertNotEqual(qty, 6.0, "6 = 10 - 4 sorties : interdit par la règle")

    def test_table_transfert_c1_c2_sans_effet(self):
        """Table, ligne 3 : Transfert C1 -> C2 -> Aucune influence stock
        physique total, 'Non' à la facturation. La mesure identifie une
        palette par sa référence, jamais par son emplacement : le contenu
        de la chambre de destination lui est structurellement invisible.
        """
        packages = self._packages_in(self._loc(0), 20)
        for package in packages:
            self._pallet(
                received_on=self.before_period,
                product=self.stored_product,
                package_id=package.id,
            )
        before = self._qty()
        self.assertEqual(before, 20.0)

        packages.write({"location_id": self._loc(1).id})  # transfert C1 -> C2

        after = self._qty()
        self.assertEqual(after, before)
        self.assertEqual(after, 20.0)

    def test_table_deplacement_rayon_sans_effet(self):
        """Table, ligne 4 : Déplacement R2 -> R8 -> Aucune influence, 'Non' à la
        facturation. Même mécanisme d'insensibilité à l'emplacement que la
        ligne 3 (transfert de chambre) ; verrouillé séparément car la
        table l'énumère comme un évènement distinct.

        Cas limite couvert au passage : une palette déplacée plusieurs fois
        dans le mois ne compte qu'une fois, quel que soit le nombre de
        sauts (INV-119).
        """
        packages = self._packages_in(self._loc(0), 7)
        for package in packages:
            self._pallet(
                received_on=self.before_period,
                product=self.stored_product,
                package_id=package.id,
            )
        ref = self._qty()
        self.assertEqual(ref, 7.0)

        for loc in (self._loc(1), self._loc(2), self._loc(0), self._loc(1)):
            packages.write({"location_id": loc.id})
            self.assertEqual(
                self._qty(),
                ref,
                "un saut de rayon supplémentaire ne doit jamais changer l'assiette",
            )

    def test_table_zone_tampon_vers_chambre_sans_effet(self):
        """Table, ligne 5 : Passage zone tampon -> chambre -> Aucune influence,
        'Non' à la facturation. Même mécanisme que les lignes 3 et 4 ;
        verrouillé séparément car la table l'énumère comme un évènement
        distinct.
        """
        packages = self._packages_in(self._loc(0), 15)
        for package in packages:
            self._pallet(
                received_on=self.before_period,
                product=self.stored_product,
                package_id=package.id,
            )
        before = self._qty()
        self.assertEqual(before, 15.0)

        packages.write({"location_id": self._loc(1).id})  # zone tampon -> chambre

        self.assertEqual(self._qty(), before)

    def test_table_inventaire_sans_correction_sans_effet(self):
        """Table, ligne 6 : Inventaire sans correction -> aucun évènement
        matériel, donc aucun changement. Vérifié explicitement pour qu'une
        future 'correction' de la mesure ne puisse pas introduire un effet
        de bord sur un simple recomptage sans écart — et, depuis que la
        mesure est PERSISTÉE, pour prouver au passage qu'un second appel ne
        duplique pas l'assiette (INV-119).
        """
        self._pallets(9, received_on=self.before_period)

        first = self._qty()
        second = self._qty()

        self.assertEqual(first, second)
        self.assertEqual(first, 9.0)
        self.assertEqual(
            len(self._basis()),
            9,
            "remesurer une période ne duplique jamais ses lignes d'assiette",
        )

    def test_table_ajustement_positif_entre_comme_une_entree(self):
        """Table, ligne 7 (cas positif) : un ajustement validé positif
        (palettes retrouvées) entre dans l'assiette comme une entrée —
        décision de TASK-078 (Open Questions), à confirmer en recette
        comptable.
        """
        self._pallets(12, received_on=self.before_period)
        before = self._qty()
        self.assertEqual(before, 12.0)

        # Ajustement positif retenu : +3 palettes retrouvées, enregistrées
        # comme des palettes du mois — donc traitées comme une entrée.
        self._pallets(3, received_on=self.in_period)

        self.assertEqual(self._qty(), before + 3.0)

    def test_table_ajustement_negatif_ne_sort_pas_de_lassiette(self):
        """Table, ligne 7 (cas négatif) : un ajustement validé négatif (manquant
        constaté) ne sort JAMAIS de l'assiette, par symétrie avec une sortie
        client — même décision, même recette comptable que le cas
        positif ci-dessus.
        """
        pallets = self._pallets(12, received_on=self.before_period)
        before = self._qty()
        self.assertEqual(before, 12.0)

        # Un manquant constaté sur 2 palettes : elles sont sorties du stock
        # physique pendant la période, exactement comme une livraison client.
        pallets[:2].write(
            {"wms_exit_datetime": datetime.datetime(2026, 5, 22, 9, 0, 0)}
        )

        self.assertEqual(self._qty(), before, "un manquant ne doit jamais réduire l'assiette")
        self.assertNotEqual(self._qty(), 10.0, "12 - 2 manquants : interdit par la règle")

    # ── FLOW-081 : transferts en masse, y compris de réorganisation ────────

    def _packages_in(self, location, count):
        """``count`` colis réels posés sur un emplacement.

        Odoo 19 refuse de déplacer un colis vide ; un colis n'a donc
        d'emplacement que s'il porte du stock.
        """
        packages = self.env["stock.package"].create(
            [{"name": "PKG-SF-%s-%d" % (location.id, i)} for i in range(count)]
        )
        self.env["stock.quant"].create(
            [
                {
                    "product_id": self.stored_product.id,
                    "location_id": location.id,
                    "quantity": 1.0,
                    "package_id": package.id,
                }
                for package in packages
            ]
        )
        return packages

    def test_flow081_transferts_masse_et_reorganisation_sans_effet(self):
        """FLOW-081 (INV-118, UAT-05, UAT-18) : 100 sauts d'emplacement sur 50
        palettes, y compris ceux qu'un plan de réorganisation TASK-080
        (``wms_optimizer`` — hors périmètre, lecture seule pour cette
        tâche) produirait en masse, ne changent jamais l'assiette. Preuve
        avant/après sur le même jeu de données, comme l'exige la règle :
        qu'ils viennent d'un lot de transferts manuels ou d'un plan de
        réorganisation automatique, ce sont dans les deux cas des
        déplacements internes — et l'assiette du Stock facturable identifie une palette
        par sa référence, jamais par sa position.
        """
        packages = self._packages_in(self._loc(0), 50)
        for package in packages:
            self._pallet(
                received_on=self.before_period,
                product=self.stored_product,
                package_id=package.id,
            )

        before = self._qty()
        self.assertEqual(before, 50.0)
        before_rows = set(self._basis().mapped("pallet_id").ids)
        self.assertEqual(len(before_rows), 50)

        for hop in range(100):
            package = packages[hop % len(packages)]
            package.location_id = self.internal_locations[
                hop % len(self.internal_locations)
            ].id

        after = self._qty()
        self.assertEqual(after, before)
        self.assertEqual(
            set(self._basis().mapped("pallet_id").ids),
            before_rows,
            "ce sont les MÊMES palettes avant et après : un transfert interne "
            "ne fait ni entrer ni sortir personne de l'assiette",
        )

    def test_inv118_inv119_palette_deplacee_trois_fois_compte_une_seule_fois(self):
        """INV-118 / INV-119 (Test Requirements TASK-078) — une palette
        déplacée TROIS fois entre emplacements internes dans le mois ne
        compte qu'UNE fois dans ``wms.billing.stock.basis`` / ``_qty_storage``.

        Verrouille explicitement le cas cité par les Test Requirements,
        au-delà de la preuve en masse (50 palettes, 100 sauts) que porte déjà
        ``test_flow081_transferts_masse_et_reorganisation_sans_effet`` :
        même mécanisme, une seule palette, exactement trois transferts.
        """
        packages = self._packages_in(self._loc(0), 1)
        pallet = self._pallet(
            received_on=self.before_period,
            product=self.stored_product,
            package_id=packages.id,
        )

        before = self._qty()
        self.assertEqual(before, 1.0)

        for loc in (self._loc(1), self._loc(2), self._loc(0)):
            packages.write({"location_id": loc.id})
            self.assertEqual(
                self._qty(),
                before,
                "chaque transfert supplémentaire laisse l'assiette inchangée",
            )

        after = self._qty()
        self.assertEqual(after, 1.0)
        basis = self._basis()
        self.assertEqual(
            len(basis), 1, "trois transferts internes, une seule ligne d'assiette"
        )
        self.assertEqual(basis.pallet_id, pallet)

    # ── INV-119 : compte par référence de palette, jamais par quantité ─────

    def test_inv119_deux_palettes_meme_article_comptent_pour_deux(self):
        """INV-119 : « Le Stock facturable se compte par référence unique de
        chaque palette » — deux palettes du MÊME article comptent pour deux,
        jamais pour une quantité de produit agrégée.
        """
        first = self._pallet(received_on=self.before_period, carton_qty=40)
        second = self._pallet(received_on=self.in_period, carton_qty=40)

        self.assertEqual(first.product_id, second.product_id)
        self.assertNotEqual(first.name, second.name, "deux références distinctes")
        self.assertEqual(self._qty(), 2.0)
        self.assertEqual(
            len(self._basis()),
            2,
            "80 cartons du même article, mais DEUX palettes : deux unités "
            "facturables, jamais 80",
        )

    def test_inv119_une_palette_n_est_jamais_comptee_deux_fois(self):
        """INV-119, revers de la médaille : la même palette ne peut pas
        produire deux lignes d'assiette pour la même période, même si la
        mesure est rejouée — la clé unique le porte jusqu'en base.
        """
        pallet = self._pallet(received_on=self.before_period)
        self.assertEqual(self._qty(), 1.0)
        row = self._basis()
        self.assertEqual(len(row), 1)

        with mute_logger("odoo.sql_db"), self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self.env["wms.billing.stock.basis"].create(
                    {
                        "company_id": self.env.company.id,
                        "owner_id": self.partner.id,
                        "contract_id": self.contract.id,
                        "period_start": self.period_start,
                        "period_end": self.period_end,
                        "pallet_id": pallet.id,
                        "pallet_name": pallet.name,
                        "reason": "receipt",
                        "reception_datetime": pallet.reception_datetime,
                    }
                )

    def test_basis_refuses_a_pallet_of_another_company(self):
        """Une ligne d'assiette de A ne cite jamais une palette de B, même
        écrite par le serveur en sudo (audit multisociété, point 24)."""
        other_company = self.env["res.company"].create({"name": "Basis Other Company"})
        own, foreign = self._pallets(2, received_on=self.in_period)
        foreign.sudo().company_id = other_company
        Basis = self.env["wms.billing.stock.basis"].sudo()

        def vals(pallet):
            return {
                "company_id": self.env.company.id,
                "owner_id": self.partner.id,
                "contract_id": self.contract.id,
                "period_start": self.period_start,
                "period_end": self.period_end,
                "pallet_id": pallet.id,
                "pallet_name": pallet.name,
                "reason": "receipt",
                "reception_datetime": pallet.reception_datetime,
            }

        with self.assertRaises(UserError):
            Basis.create(vals(foreign))
        self.assertEqual(Basis.create(vals(own)).pallet_id, own)

    # ── Le piège de conception du Stock facturable ────────────────────────

    def test_palette_partie_avant_le_debut_de_periode_nest_pas_facturee(self):
        """Le piège : l'ensemble correct est « présente à l'ouverture » ∪
        « reçue pendant la période », PAS « toutes les réceptions ≤ fin de
        période ».

        Une palette reçue en février et repartie le 20 avril n'occupait plus
        rien au 1er mai : la facturer en mai serait facturer du vide. C'est
        l'erreur exacte qu'une lecture rapide de « Stock initial + Entrées »
        produirait.
        """
        self._pallet(
            received_on=datetime.datetime(2026, 2, 3, 8, 0, 0),
            exit_on=datetime.datetime(2026, 4, 20, 17, 0, 0),
        )
        present = self._pallet(received_on=self.before_period)

        self.assertEqual(self._qty(), 1.0, "seule la palette encore présente compte")
        self.assertEqual(self._basis().pallet_id, present)

    def test_palette_partie_le_jour_meme_de_louverture_reste_dans_lassiette(self):
        """Borne exacte du piège : une palette qui part le 1er mai a bien été
        présente à l'ouverture de la période. Elle compte — la règle ne déduit
        pas les sorties, et un test qui ne fixerait pas cette borne
        laisserait passer un décalage d'un jour sur tous les contrats.
        """
        self._pallet(
            received_on=self.before_period,
            exit_on=datetime.datetime(2026, 5, 1, 7, 0, 0),
        )

        self.assertEqual(self._qty(), 1.0)
        self.assertEqual(self._basis().reason, "initial")

    def test_edge_palette_entree_et_sortie_meme_mois_compte(self):
        """Cas limite, cœur de la règle : une palette reçue ET livrée dans le même
        mois compte quand même — elle a bien été prise en charge pendant le
        mois.

        C'est le cas que l'ancienne source de données faisait disparaître
        purement et simplement : son stock net valait zéro et la combinaison
        était écartée du relevé. Ici la palette existe, sa réception et sa
        sortie sont datées, et elle est facturée.
        """
        self._pallet(
            received_on=datetime.datetime(2026, 5, 6, 9, 0, 0),
            exit_on=datetime.datetime(2026, 5, 21, 15, 0, 0),
        )

        self.assertEqual(self._qty(), 1.0)
        row = self._basis()
        self.assertEqual(row.reason, "receipt")
        self.assertTrue(row.exit_datetime, "la sortie est tracée, pas déduite")

    # ── Cas limites (Test Requirements) ─────────────────────────────────────

    def test_edge_mois_sans_entree_assiette_egale_stock_initial(self):
        """Cas limite : mois sans entrée -> l'assiette vaut le stock
        initial, jamais zéro."""
        self._pallets(42, received_on=self.before_period)

        self.assertEqual(self._qty(), 42.0)
        self.assertEqual(
            set(self._basis().mapped("reason")),
            {"initial"},
            "aucune entrée du mois : que du stock initial",
        )

    def test_edge_client_sans_stock_initial_assiette_egale_entrees(self):
        """Cas limite : un client sans stock initial -> l'assiette vaut les
        seules entrées du mois."""
        self._pallets(8, received_on=self.in_period)

        self.assertEqual(self._qty(), 8.0)
        self.assertEqual(set(self._basis().mapped("reason")), {"receipt"})

    def test_edge_palette_entamee_compte_pour_une_malgre_quantite_residuelle(self):
        """Une palette entamée (résidu partiel après une sortie
        partielle) compte toujours pour UNE palette entière dans l'assiette,
        jamais au prorata de son contenu résiduel.

        TASK-078 devait le SUPPOSER (« la ligne de relevé doit porter qty=1 »)
        parce que l'assiette venait d'une quantité produit. Elle vient
        maintenant d'un compte de palettes : la propriété est structurelle et
        ce test la constate au lieu de la postuler.
        """
        pallet = self._pallet(received_on=self.in_period, carton_qty=40)
        pallet.write({"residual_carton_qty": 3, "is_open": True})

        self.assertEqual(pallet.carton_qty, 40)
        self.assertEqual(pallet.residual_carton_qty, 3)
        self.assertEqual(self._qty(), 1.0)

    def test_assiette_vide_ne_facture_rien_et_se_signale(self):
        """Un client sans aucune palette : l'assiette est vide, la quantité
        est nulle — et l'évènement est journalisé en WARNING, jamais en
        silence. Un zéro d'assiette est un mois non facturé : le cas
        légitime (client neuf) et le cas fautif (palettes non saisies) se
        ressemblent trait pour trait, et rien d'autre ne les signale.
        """
        with self.assertLogs(
            "odoo.addons.wms_3pl_billing.models.contract_line", level="WARNING"
        ) as captured:
            self.assertEqual(self._qty(), 0.0)
        self.assertTrue(
            any("assiette du Stock facturable VIDE" in message for message in captured.output),
            "un zéro d'assiette doit être bruyant : %s" % captured.output,
        )
        self.assertFalse(self._basis())

    # ── Ségrégation client ────────────────────────────────────────────

    def test_les_palettes_dun_autre_client_nentrent_jamais_dans_lassiette(self):
        """La ségrégation passe par ``wms.pallet.owner_id``, jamais par le
        propriétaire d'un quant ou d'une ligne de mouvement.
        """
        other = self.env["res.partner"].create(
            {"name": "Autre client SF"}
        )
        self._pallets(3, received_on=self.before_period)
        self._pallets(5, received_on=self.before_period, owner_id=other.id)

        self.assertEqual(self._qty(), 3.0)
        self.assertEqual(set(self._basis().mapped("owner_id")), {self.partner})

    # ── La Règle fin de mois module le tarif, jamais l'assiette ────────

    def _late_rule_tariff(self):
        """Le même tarif, avec la Règle fin de mois ``fixed_day_23``.

        Une version validée ne se modifie plus : une nouvelle version,
        validée en avril, vaut à partir de mai, juin compris.
        """
        action = self.tariff.action_new_version()
        self.tariff = self.tariff.browse(action["res_id"])
        self.tariff.write(
            {
                "rate_storage_late": 100.0,
                "late_rule": "fixed_day_23",
                "late_rule_fixed_day": 23,
            }
        )
        with freeze_time("2026-04-20 12:00:00"):
            self.tariff.action_validate()

    def test_regle_fin_de_mois_module_le_tarif_pas_lassiette(self):
        """Règle fin de mois sur la NOUVELLE assiette : deux palettes, l'une reçue le 10,
        l'autre le 25 (fenêtre de fin de mois de la règle ``fixed_day_23``).

        L'assiette reste 2 palettes — la règle n'en retire aucune — et la
        quantité équivalente vaut 1 + 1 × (100/260). C'est la régression
        n°3 des Test Requirements de TASK-078 : la Règle fin de mois
        continue de s'appliquer au tarif, pas à l'assiette.
        """
        self._late_rule_tariff()
        self._pallet(received_on=datetime.datetime(2026, 5, 10, 8, 0, 0))
        self._pallet(received_on=datetime.datetime(2026, 5, 25, 8, 0, 0))

        qty = self._qty()

        self.assertEqual(
            len(self._basis()), 2, "la Règle fin de mois ne retire aucune palette de l'assiette"
        )
        self.assertAlmostEqual(qty, 1.0 + (100.0 / 260.0), places=6)
        self.assertNotEqual(qty, 2.0, "la palette du 25 est au tarif réduit")

    def test_regle_fin_de_mois_ne_requalifie_pas_le_stock_initial(self):
        """Règle fin de mois, second mois : une palette reçue le 25 mai n'est PAS 'tardive'
        en juin — sa réception ne tombe pas dans la fenêtre de fin de mois de
        juin. Le tarif réduit vaut pour son mois d'entrée, pas pour la vie
        entière de la palette (INV-021, FLOW-014).
        """
        self._late_rule_tariff()
        self._pallet(received_on=datetime.datetime(2026, 5, 25, 8, 0, 0))

        june_qty = self.line._get_quantity_to_invoice(
            datetime.date(2026, 6, 1), datetime.date(2026, 6, 30), datetime.date(2026, 6, 30)
        )

        self.assertEqual(june_qty, 1.0, "juin est au tarif standard")

    # ── L'assiette est une preuve : figée, et immuable ─────────────────────

    def test_exit_anchor_est_pose_par_la_transition_detat(self):
        """L'horodatage de sortie n'est pas une saisie de test : il est posé
        automatiquement quand la palette passe à « Expédiée », et effacé si
        elle revient en stock.
        """
        package = self._packages_in(self._loc(0), 1)
        pallet = self._pallet(
            received_on=self.in_period,
            product=self.stored_product,
            package_id=package.id,
        )
        self.assertFalse(pallet.wms_exit_datetime)

        pallet.state = "shipped"
        self.assertTrue(
            pallet.wms_exit_datetime, "le passage en sortie horodate la palette"
        )

        pallet.state = "stored"
        self.assertFalse(
            pallet.wms_exit_datetime,
            "une palette réintégrée est de nouveau présente",
        )

    def test_une_ligne_dassiette_refuse_toute_ecriture_ordinaire(self):
        """L'assiette est la preuve de ce qui a été facturé : elle ne se
        corrige pas à la main, même en sudo.
        """
        self._pallet(received_on=self.before_period)
        self.assertEqual(self._qty(), 1.0)
        row = self._basis()

        with self.assertRaises(UserError):
            row.sudo().write({"reason": "receipt"})
        with self.assertRaises(UserError):
            row.sudo().write({"pallet_name": "PAL-FAUX"})
        with self.assertRaises(UserError):
            row.sudo().write({"exit_datetime": self.in_period})
        # Le rattachement à une facture n'est admis que par la capacité
        # interne de facturation : vérifié bout-en-bout, sur une facture
        # réelle, dans ``test_invoice_generation.py``
        # (``test_storage_basis_is_frozen_onto_its_invoice_line``).
