# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Tests pour wms.overrun.episode (TASK-057) — machine à états 24 h/48 h.

Organisation :

* ``TestClassifyState`` — bornes pures (23h59/24h00/47h59/48h00), sans DB.
* ``TestComputeEpisodeMetrics`` — la fonction pure de calcul des métriques
  d'un épisode, sur des relevés construits à la main : c'est ici que la
  formule exacte de ``surplus_avg_declared_value`` (moyenne des ratios par
  relevé, INV-071) et la protection contre ``overrun_count == 0`` sont
  vérifiées sans dépendre de la continuité de série ni de vraies palettes.
* ``TestSyncEpisodes`` — la segmentation bout en bout sur une série
  d'Occupation réelle (les scénarios chiffrés du dossier : FLOW-023 à
  FLOW-026), plus les cas limites (trou, à cheval sur deux mois, deux
  épisodes, contrat sans occupation).
* ``TestSurplusRotation`` — FLOW-045, avec de vraies palettes.
* ``TestEpisodeImmutability`` — INV-040/INV-072, le verrou d'écriture.
"""

from datetime import datetime, timedelta

from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, UserError
from odoo.tests.common import new_test_user

from odoo.addons.wms_forfait_overrun.models.wms_overrun_episode import (
    BILLABLE,
    TOLERATED,
)

from .test_overrun_episode import TestWmsOverrunEpisodeBase


def _wms_category_vals(env, xmlid="wms_onssa_ma.cat_alimentaire_ambiant"):
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref(xmlid, raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


class TestEpisodeImmutability(TestWmsOverrunEpisodeBase):
    """INV-040 / INV-072 : gelé dès la clôture, a fortiori une fois facturé."""

    def _billable_episode(self, owner_name="Client Immuable"):
        owner, contract, _t = self._make_owner_with_forfait(owner_name, 1000.0)
        start = datetime(2026, 5, 1, 0, 0, 0)
        counts = [200] * 60 + [0] * 5
        self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=len(counts) - 1)
        episodes = self.Episode._sync_episodes(owner.id, contract.id, start, end)
        return episodes.filtered(lambda e: e.state == BILLABLE)

    def test_write_is_refused_once_closed(self):
        ep = self._billable_episode()
        self.assertTrue(ep.end_datetime, "Naturellement clos (retour sous seuil)")
        with self.assertRaises(UserError):
            ep.write({"sustained_overrun": 999})

    def test_write_is_refused_once_billed(self):
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Ouvert Facturé", 1000.0
        )
        start = datetime(2026, 5, 1, 0, 0, 0)
        # 72h = 3 jours entiers (voir remarque sur les jours entiers,
        # test_flow_024).
        counts = [200] * 72  # jamais refermé dans la fenêtre
        self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=71)
        volume, candidates = self.Episode._get_monthly_billable_overrun(
            owner.id, contract.id, start.date(), end.date()
        )
        invoice_line = self._invoice_note_line("Facture dépassement")
        candidates._wms_mark_billed(invoice_line)
        self.assertTrue(candidates.billed)
        with self.assertRaises(UserError):
            candidates.write({"sustained_overrun": 1})

    def test_billed_and_invoice_link_are_one_way(self):
        episode = self._billable_episode("Client Lien Immuable")
        first_line = self._invoice_note_line("Première facture")
        second_line = self._invoice_note_line("Autre facture")
        episode._wms_mark_billed(first_line)

        with self.assertRaises(UserError):
            episode.sudo().write({"billed": False})
        with self.assertRaises(UserError):
            episode.sudo().write({"invoice_line_id": second_line.id})
        with self.assertRaises(UserError):
            episode.sudo().with_context(_wms_release_billing_token=True).write(
                {"billed": False, "invoice_line_id": False}
            )
        self.assertTrue(episode.billed)
        self.assertEqual(episode.invoice_line_id, first_line)

    def test_only_a_never_posted_draft_releases_its_episodes(self):
        """Sauf la libération d'un brouillon jamais comptabilisé, que l'on
        annule : la fin de mois refacture alors l'épisode."""
        episode = self._billable_episode("Client Libération")
        line = self._invoice_note_line("Brouillon annulé")
        episode._wms_mark_billed(line)
        end = episode.end_datetime

        line.move_id.posted_before = True
        with self.assertRaises(UserError):
            self.Episode._wms_release_billing(line)
        self.assertTrue(episode.billed)

        line.move_id.posted_before = False
        self.assertEqual(self.Episode._wms_release_billing(line), episode)
        self.assertFalse(episode.billed)
        self.assertFalse(episode.invoice_line_id)
        self.assertEqual(episode.end_datetime, end, "still closed where billed")

    def test_create_rejects_pre_billed_or_pre_linked_episode(self):
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Création Protégée", 1000.0
        )
        invoice_line = self._invoice_note_line("Lien interdit à la création")
        base_vals = {
            "owner_id": owner.id,
            "contract_id": contract.id,
            "start_datetime": datetime(2026, 5, 1),
            "peak_overrun": 10,
            "sustained_overrun": 10,
            "state": BILLABLE,
        }
        for forbidden in (
            {"billed": True},
            {"invoice_line_id": invoice_line.id},
            {"billed": True, "invoice_line_id": invoice_line.id},
        ):
            with self.subTest(forbidden=forbidden), self.assertRaises(UserError):
                self.Episode.sudo().create({**base_vals, **forbidden})

    def test_direct_write_cannot_bypass_private_billing_transition(self):
        episode = self._billable_episode("Client Transition Privée")
        invoice_line = self._invoice_note_line("Tentative directe")
        with self.assertRaises(UserError):
            episode.sudo().write({"billed": True, "invoice_line_id": invoice_line.id})
        self.assertFalse(episode.billed)
        self.assertFalse(episode.invoice_line_id)

    def test_episode_identity_company_and_currency_are_immutable(self):
        episode = self._billable_episode("Client Identité Immuable")
        other_owner = self.env["res.partner"].create({"name": "Autre client"})
        mutations = {
            "owner_id": other_owner.id,
            "contract_id": episode.contract_id.id,
            "start_datetime": episode.start_datetime + timedelta(hours=1),
            "company_id": episode.company_id.id,
            "currency_id": episode.currency_id.id,
        }
        for field_name, value in mutations.items():
            with self.subTest(field_name=field_name), self.assertRaises(UserError):
                episode.sudo().write({field_name: value})

    def test_billed_requires_billable_state(self):
        owner, contract, _t = self._make_owner_with_forfait(
            "Client État Invalide", 1000.0
        )
        start = datetime(2026, 5, 1, 0, 0, 0)
        counts = [500] * 10 + [0]  # toléré, jamais facturable
        self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=len(counts) - 1)
        episodes = self.Episode._sync_episodes(owner.id, contract.id, start, end)
        self.assertEqual(episodes.state, TOLERATED)
        with self.assertRaises(UserError):
            episodes.write({"billed": True})

    def test_sustained_le_peak_constraint_in_database(self):
        """D-7 style : le CHECK est réellement exercé, pas seulement en Python."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client CHECK Sustained", 1000.0
        )

        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self.Episode.create(
                    {
                        "owner_id": owner.id,
                        "contract_id": contract.id,
                        "start_datetime": datetime(2026, 5, 1, 0, 0, 0),
                        "peak_overrun": 100,
                        "sustained_overrun": 200,
                        "state": TOLERATED,
                        "company_id": self.env.company.id,
                    }
                )

    def test_contract_start_identity_is_unique_in_database(self):
        episode = self._billable_episode("Client Clé Unique")
        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self.Episode.create(
                    {
                        "owner_id": episode.owner_id.id,
                        "contract_id": episode.contract_id.id,
                        "start_datetime": episode.start_datetime,
                        "peak_overrun": 10,
                        "sustained_overrun": 10,
                        "state": TOLERATED,
                    }
                )


class TestEpisodeAccess(TestWmsOverrunEpisodeBase):
    """Stock and billing roles may inspect evidence but never fabricate it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stock_manager = new_test_user(
            cls.env,
            login="task057_stock_manager",
            groups="base.group_user,stock.group_stock_manager",
        )
        cls.billing_user = new_test_user(
            cls.env,
            login="task057_billing_user",
            groups="base.group_user,wms_3pl_billing.group_resp_admin",
        )

    def test_stock_manager_and_billing_role_have_read_only_access(self):
        owner, contract, _tariff = self._make_owner_with_forfait("Client ACL", 1000.0)
        episode = self.Episode.create(
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "start_datetime": datetime(2026, 5, 1),
                "peak_overrun": 10,
                "sustained_overrun": 10,
                "state": TOLERATED,
                "company_id": self.env.company.id,
            }
        )
        create_vals = {
            "owner_id": owner.id,
            "contract_id": contract.id,
            "start_datetime": datetime(2026, 5, 2),
            "peak_overrun": 10,
            "sustained_overrun": 10,
            "state": TOLERATED,
            "company_id": self.env.company.id,
        }
        for user in (self.stock_manager, self.billing_user):
            self.assertEqual(
                episode.with_user(user).read(["state"])[0]["state"], TOLERATED
            )
            with self.assertRaises(AccessError):
                self.Episode.with_user(user).create(create_vals)
            with self.assertRaises(AccessError):
                episode.with_user(user).write({"peak_overrun": 11})
            with self.assertRaises(AccessError):
                episode.with_user(user).unlink()

    def test_company_rule_hides_other_company_and_currency_follows_contract(self):
        other_company = self.env["res.company"].create(
            {
                "name": "TASK-057 Other Company",
                "currency_id": self.env.ref("base.EUR").id,
            }
        )
        owner = self.env["res.partner"].create({"name": "Client autre société"})
        contract = self.env["contract.contract"].create(
            {
                "name": "Contrat autre société",
                "partner_id": owner.id,
                "company_id": other_company.id,
                "date_start": "2026-01-01",
            }
        )
        episode = self.Episode.sudo().create(
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "start_datetime": datetime(2026, 5, 1),
                "peak_overrun": 10,
                "sustained_overrun": 10,
                "state": TOLERATED,
            }
        )

        self.assertEqual(episode.company_id, other_company)
        self.assertEqual(episode.currency_id, other_company.currency_id)
        self.assertFalse(
            self.Episode.with_user(self.stock_manager).search([("id", "=", episode.id)])
        )
