# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""TASK-090 — le journal d'audit lisible par la direction et la finance, sans
élargir l'administration.

Décision D-090-3 : le mécanisme filtre sur `model_id` (le seul champ
dont `auditlog.log` dispose), pas sur la règle qui a produit la trace —
`auditlog.log` n'a pas de `rule_id` (voir `wms_audit_config/security/
wms_audit_rules.xml`). `auditlog.rule` porte
`unique(model_id)` : au plus une règle par modèle audité, donc les tests
« six modèles » n'ont pas besoin de faire vivre une règle réelle — un
`auditlog.log` créé directement avec `model_id` fixé au modèle audité illustre
exactement le mécanisme sous test (le domaine ne consulte jamais l'existence
d'une règle), et sert aussi de preuve pour INV-145 : la visibilité tient au
modèle, jamais à la règle qui a pu la produire ou disparaître depuis.

Pour la trace hors liste, en revanche, une vraie règle + une écriture réelle
sont fabriquées sur `res.partner` (aucune des six règles métier ne le couvre) :
c'est le scénario explicitement demandé pour INV-141 et INV-145 (b), et cela
évite de toucher aux six règles existantes, qui sont hors périmètre.

Second tour d'amendement (2026-09-10) : INV-141 couvre désormais explicitement
« les traces et les lignes de traces ». Les tests `*_lines_directly`
interrogent `auditlog.log.line` sans jamais passer par `log_id` côté client,
pour distinguer la seconde `ir.rule` (`security/wms_audit_rules.xml`,
`log_id.model_id.model`) d'un simple filtrage de vue.

Chaque assertion tourne `.with_user(...)`, jamais dans l'environnement admin
par défaut du test (même discipline que `wms_dashboard/tests/
test_dashboard_portal_isolation.py`).
"""
import ast

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase

#: Les six modèles audités par les règles métier existantes (TASK-090, quatre
#: fichiers de données recensés dans le contrat) — copie volontaire
#: de la liste de `security/wms_audit_rules.xml` : un test qui lirait le
#: domaine depuis le module sous test ne détecterait pas une régression du
#: domaine lui-même.
AUDITED_MODELS = (
    "wms.tariff.config",
    "account.move",
    "wms.occupancy.record",
    "wms.pallet",
    "stock.picking",
    "wms.zone.derogation",
    # Exigence client du 12 octobre 2026.
    "stock.lot",
    "stock.location",
    "contract.contract",
    "contract.line",
)

OUT_OF_SCOPE_MODEL = "res.partner"


class TestAuditVisibility(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env

        cls._setup_business_users(env)
        cls._setup_admin_users(env)
        cls._setup_in_scope_traces(env)
        cls._setup_out_of_scope_trace(env)

    @classmethod
    def _setup_business_users(cls, env):
        """Les deux groupes cibles et les trois profils métier qui les portent."""
        cls.group_dg = env.ref("wms_3pl_billing.group_dg")
        cls.group_resp_admin = env.ref("wms_3pl_billing.group_resp_admin")

        cls.user_resp_admin = env["res.users"].create(
            {
                "name": "QA Resp Admin Audit",
                "login": "qa_resp_admin_audit",
                "email": "qa_resp_admin_audit@example.com",
                "group_ids": [(6, 0, [cls.group_resp_admin.id])],
            }
        )
        cls.user_dg = env["res.users"].create(
            {
                "name": "QA DG Audit",
                "login": "qa_dg_audit",
                "email": "qa_dg_audit@example.com",
                "group_ids": [(6, 0, [cls.group_dg.id])],
            }
        )
        # Cas limite : un utilisateur qui cumule les deux groupes métier.
        # Les deux règles métier portant le même domaine, l'union vaut ce
        # domaine : il voit les six modèles, ni plus, ni moins.
        cls.user_both = env["res.users"].create(
            {
                "name": "QA Both Groups Audit",
                "login": "qa_both_groups_audit",
                "email": "qa_both_groups_audit@example.com",
                "group_ids": [
                    (6, 0, [cls.group_dg.id, cls.group_resp_admin.id])
                ],
            }
        )

    @classmethod
    def _setup_admin_users(cls, env):
        """Les deux profils administrateur, dont le cumulant qui éprouve INV-143."""
        # Administrateur système existant (démo Odoo) : INV-143 ne doit rien
        # changer à son accès, pas la peine d'en créer un dédié.
        cls.user_admin = env.ref("base.user_admin")
        # Cas limite d'INV-143, et le seul ou l'union des regles se retourne
        # contre son porteur : `ir_rule._get_rules` ne retourne que les regles
        # globales ou liees a un groupe de l'utilisateur, et `_compute_domain`
        # n'unit que celles-la. Un administrateur qui detient aussi un groupe
        # metier matche donc les regles metier, et sans regle d'administration
        # sur le modele l'union se reduit a ce seul terme : il perdrait les
        # journaux hors perimetre. C'est ce que les deux regles
        # rule_auditlog_log*_system_admin_full rouvrent, et ce que ce compte
        # verifie.
        cls.user_admin_and_dg = env["res.users"].create(
            {
                "name": "QA Admin Plus DG Audit",
                "login": "qa_admin_dg_audit",
                "email": "qa_admin_dg_audit@example.com",
                "group_ids": [
                    (
                        6,
                        0,
                        [
                            env.ref("base.group_system").id,
                            cls.group_dg.id,
                        ],
                    )
                ],
            }
        )

    @classmethod
    def _setup_in_scope_traces(cls, env):
        """Une trace et une ligne par modèle audité, au périmètre."""
        # Une trace par modèle audité, fabriquée directement sur
        # auditlog.log : le domaine sous test ne regarde que model_id, jamais
        # l'existence d'une règle (D-090-3) — ces logs le prouvent sans
        # dépendre de la mécanique d'écriture des six règles réelles (déjà
        # couverte par wms_audit_config/tests/test_audit_rules.py). Chaque
        # trace porte une ligne (auditlog.log.line) : la seconde règle
        # (log_id.model_id.model) se teste directement sur ce modèle, sans
        # passer par le log parent (second tour d'amendement, INV-141).
        cls.in_scope_logs = env["auditlog.log"].sudo()
        cls.in_scope_lines = env["auditlog.log.line"].sudo()
        for model_name in AUDITED_MODELS:
            model_id = env["ir.model"]._get(model_name).id
            log = env["auditlog.log"].sudo().create(
                {
                    "model_id": model_id,
                    "method": "write",
                    "user_id": env.uid,
                    "log_type": "full",
                    "name": "QA in-scope trace (%s)" % model_name,
                }
            )
            cls.in_scope_logs |= log
            field = env["ir.model.fields"].sudo().search(
                [("model", "=", model_name)], limit=1
            )
            cls.in_scope_lines |= env["auditlog.log.line"].sudo().create(
                {
                    "log_id": log.id,
                    "field_id": field.id,
                    "old_value": "before",
                    "new_value": "after",
                }
            )

    @classmethod
    def _setup_out_of_scope_trace(cls, env):
        """Une vraie règle d'audit hors périmètre, et la trace qu'elle produit."""
        # Une règle réelle, hors liste, sur res.partner — le scénario
        # explicitement demandé pour INV-141 et INV-145 (b). Reverted via
        # addClassCleanup : _patch_methods monkey-patche res.partner.write
        # au niveau de la classe Python, ce que le rollback transactionnel de
        # TransactionCase ne défait pas.
        partner_model_id = env["ir.model"]._get(OUT_OF_SCOPE_MODEL).id
        cls.oos_rule = env["auditlog.rule"].create(
            {
                "name": "QA out-of-scope rule (res.partner)",
                "model_id": partner_model_id,
                "log_read": False,
                "log_create": False,
                "log_write": True,
                "log_unlink": False,
                "log_type": "full",
                "state": "confirmed",
            }
        )
        cls.addClassCleanup(cls.oos_rule.set_to_draft)

        cls.oos_partner = env["res.partner"].create({"name": "QA OOS Partner"})
        cls.oos_partner.write({"name": "QA OOS Partner Renamed"})
        cls.oos_log = (
            env["auditlog.log"]
            .sudo()
            .search(
                [
                    ("model_model", "=", OUT_OF_SCOPE_MODEL),
                    ("res_id", "=", cls.oos_partner.id),
                ],
                order="id desc",
                limit=1,
            )
        )
        cls.oos_log_line = env["auditlog.log.line"].sudo().search(
            [("log_id", "=", cls.oos_log.id)], limit=1
        )

    def setUp(self):
        super().setUp()
        self.assertTrue(
            self.oos_log,
            "la regle QA sur res.partner n'a produit aucune trace : "
            "verifier que log_write patch bien write() a la creation",
        )

    # ---------------------------------------------------------------
    # INV-141 — perimetre exact : les six modeles, rien d'autre
    # ---------------------------------------------------------------

    def test_resp_admin_alone_sees_the_six_audited_models(self):
        found = (
            self.env["auditlog.log"]
            .with_user(self.user_resp_admin)
            .search([])
        )
        self.assertTrue(
            set(self.in_scope_logs.ids) <= set(found.ids),
            "group_resp_admin doit lire les traces des six modeles audites",
        )

    def test_dg_alone_sees_the_six_audited_models(self):
        found = self.env["auditlog.log"].with_user(self.user_dg).search([])
        self.assertTrue(set(self.in_scope_logs.ids) <= set(found.ids))

    def test_resp_admin_does_not_see_out_of_scope_trace(self):
        found = (
            self.env["auditlog.log"]
            .with_user(self.user_resp_admin)
            .search([])
        )
        self.assertNotIn(self.oos_log.id, found.ids)
        with self.assertRaises(AccessError):
            self.env["auditlog.log"].with_user(self.user_resp_admin).browse(
                self.oos_log.id
            ).read(["name"])

    def test_dg_does_not_see_out_of_scope_trace(self):
        found = self.env["auditlog.log"].with_user(self.user_dg).search([])
        self.assertNotIn(self.oos_log.id, found.ids)
        with self.assertRaises(AccessError):
            self.env["auditlog.log"].with_user(self.user_dg).browse(
                self.oos_log.id
            ).read(["name"])

    def test_user_with_both_business_groups_sees_the_six_models(self):
        """Cas limite : cumul des deux groupes, union des droits, pas d'erreur."""
        found = self.env["auditlog.log"].with_user(self.user_both).search([])
        self.assertTrue(set(self.in_scope_logs.ids) <= set(found.ids))
        self.assertNotIn(self.oos_log.id, found.ids)

    # ---------------------------------------------------------------
    # INV-141 (second tour) — meme perimetre sur auditlog.log.line,
    # interroge directement, sans passer par le log parent. C'est le test
    # qui distingue la porte fermee de la porte entrouverte.
    # ---------------------------------------------------------------

    def test_resp_admin_alone_sees_the_six_models_lines_directly(self):
        found = (
            self.env["auditlog.log.line"]
            .with_user(self.user_resp_admin)
            .search([])
        )
        self.assertTrue(
            set(self.in_scope_lines.ids) <= set(found.ids),
            "group_resp_admin doit lire, en interrogeant auditlog.log.line "
            "directement, les lignes des six modeles audites",
        )
        self.assertNotIn(
            self.oos_log_line.id,
            found.ids,
            "une ligne hors perimetre ne doit pas remonter sur une "
            "recherche directe de auditlog.log.line",
        )

    def test_dg_alone_sees_the_six_models_lines_directly(self):
        found = (
            self.env["auditlog.log.line"].with_user(self.user_dg).search([])
        )
        self.assertTrue(set(self.in_scope_lines.ids) <= set(found.ids))
        self.assertNotIn(self.oos_log_line.id, found.ids)

    def test_business_profiles_cannot_browse_out_of_scope_line_directly(self):
        for user in (self.user_resp_admin, self.user_dg):
            with self.subTest(user=user.login):
                with self.assertRaises(AccessError):
                    self.env["auditlog.log.line"].with_user(user).browse(
                        self.oos_log_line.id
                    ).read(["old_value"])

    # ---------------------------------------------------------------
    # INV-142 — lecture seule, jamais d'ecriture/creation/suppression
    # ---------------------------------------------------------------

    def test_business_profiles_cannot_write_log(self):
        for user in (self.user_resp_admin, self.user_dg):
            with self.subTest(user=user.login):
                with self.assertRaises(AccessError):
                    self.in_scope_logs[0].with_user(user).write(
                        {"name": "tampered"}
                    )

    def test_business_profiles_cannot_create_log(self):
        model_id = self.env["ir.model"]._get(AUDITED_MODELS[0]).id
        for user in (self.user_resp_admin, self.user_dg):
            with self.subTest(user=user.login):
                with self.assertRaises(AccessError):
                    self.env["auditlog.log"].with_user(user).create(
                        {"model_id": model_id}
                    )

    def test_business_profiles_cannot_unlink_log(self):
        for user in (self.user_resp_admin, self.user_dg):
            with self.subTest(user=user.login):
                with self.assertRaises(AccessError):
                    self.in_scope_logs[0].with_user(user).unlink()

    def test_business_profiles_cannot_write_log_line(self):
        line = self.in_scope_lines[0]
        for user in (self.user_resp_admin, self.user_dg):
            with self.subTest(user=user.login):
                with self.assertRaises(AccessError):
                    line.with_user(user).write({"old_value": "tampered"})

    def test_business_profiles_cannot_create_log_line(self):
        for user in (self.user_resp_admin, self.user_dg):
            with self.subTest(user=user.login):
                with self.assertRaises(AccessError):
                    self.env["auditlog.log.line"].with_user(user).create(
                        {
                            "log_id": self.in_scope_logs[0].id,
                            "field_id": self.env.ref(
                                "base.field_res_partner__name"
                            ).id,
                        }
                    )

    def test_business_profiles_cannot_unlink_log_line(self):
        self.assertTrue(
            self.oos_log_line,
            "la trace QA hors liste doit porter une ligne (name modifie)",
        )
        for user in (self.user_resp_admin, self.user_dg):
            with self.subTest(user=user.login):
                with self.assertRaises(AccessError):
                    self.oos_log_line.with_user(user).unlink()

    # ---------------------------------------------------------------
    # INV-143 — l'administrateur systeme voit tout, inchange
    # ---------------------------------------------------------------

    def test_system_admin_sees_every_trace_in_and_out_of_scope(self):
        found = (
            self.env["auditlog.log"].with_user(self.user_admin).search([])
        )
        self.assertTrue(set(self.in_scope_logs.ids) <= set(found.ids))
        self.assertIn(self.oos_log.id, found.ids)

    def test_system_admin_sees_every_line_in_and_out_of_scope(self):
        found = (
            self.env["auditlog.log.line"]
            .with_user(self.user_admin)
            .search([])
        )
        self.assertTrue(set(self.in_scope_lines.ids) <= set(found.ids))
        self.assertIn(self.oos_log_line.id, found.ids)

    def test_system_admin_holding_a_business_group_still_sees_everything(self):
        # Retirer rule_auditlog_log_system_admin_full fait echouer ce test et
        # lui seul parmi les INV-143 : c'est la difference entre un
        # administrateur pur, qui ne matche aucune regle, et un administrateur
        # qui matche une regle metier et se retrouve borne par elle.
        found = (
            self.env["auditlog.log"]
            .with_user(self.user_admin_and_dg)
            .search([])
        )
        self.assertTrue(set(self.in_scope_logs.ids) <= set(found.ids))
        self.assertIn(
            self.oos_log.id,
            found.ids,
            "un administrateur systeme portant aussi group_dg doit garder les "
            "journaux hors perimetre : sans regle d'administration, l'union des "
            "regles se reduit a la seule regle metier qui le matche",
        )

    def test_system_admin_holding_a_business_group_still_sees_every_line(self):
        found = (
            self.env["auditlog.log.line"]
            .with_user(self.user_admin_and_dg)
            .search([])
        )
        self.assertTrue(set(self.in_scope_lines.ids) <= set(found.ids))
        self.assertIn(
            self.oos_log_line.id,
            found.ids,
            "meme exigence sur le modele enfant : la regle d'administration y "
            "est symetrique de celle du parent",
        )

    # ---------------------------------------------------------------
    # INV-144 — ni la regle d'audit, ni les traces de session/requete HTTP
    # ---------------------------------------------------------------

    def test_business_profiles_have_no_access_to_rule_and_http_models(self):
        restricted_models = (
            "auditlog.rule",
            "auditlog.http.session",
            "auditlog.http.request",
        )
        for user in (self.user_resp_admin, self.user_dg):
            for model_name in restricted_models:
                with self.subTest(user=user.login, model=model_name):
                    with self.assertRaises(AccessError):
                        self.env[model_name].with_user(user).search([])

    # ---------------------------------------------------------------
    # INV-145 — l'histoire survit au retrait d'une regle ; un modele hors
    # liste ne devient jamais visible, meme avec une regle vivante
    # ---------------------------------------------------------------

    def test_trace_on_audited_model_is_visible_without_any_live_rule(self):
        """Le domaine ne consulte jamais l'existence d'une regle : les six
        traces QA (setUpClass) le prouvent deja sans qu'aucune regle QA n'ait
        ete creee pour elles. Equivalent, sans toucher aux six regles
        protegees, a « la regle est retiree, la trace reste lisible »."""
        found = (
            self.env["auditlog.log"]
            .with_user(self.user_resp_admin)
            .search([])
        )
        self.assertTrue(set(self.in_scope_logs.ids) <= set(found.ids))

    def test_rule_added_later_on_out_of_scope_model_does_not_become_visible(
        self,
    ):
        """La regle QA sur res.partner existe et est confirmee (setUpClass) :
        sa trace n'en devient pas visible pour autant, le perimetre est
        borne par la liste des six modeles, pas par la presence d'une regle."""
        found = (
            self.env["auditlog.log"]
            .with_user(self.user_resp_admin)
            .search([])
        )
        self.assertNotIn(self.oos_log.id, found.ids)

    def test_line_on_audited_model_is_visible_without_any_live_rule(self):
        """Meme raisonnement que pour le log, applique a la ligne : la
        seconde regle (log_id.model_id.model) ne consulte pas non plus
        l'existence d'une regle vivante — les lignes QA (setUpClass) sont
        lisibles sans qu'aucune regle QA n'ait jamais existe pour les six
        modeles audites. Une regle parente supprimee arreterait la collecte,
        elle n'efface pas la ligne deja ecrite."""
        found = (
            self.env["auditlog.log.line"]
            .with_user(self.user_resp_admin)
            .search([])
        )
        self.assertTrue(set(self.in_scope_lines.ids) <= set(found.ids))

    def test_line_added_later_on_out_of_scope_model_does_not_become_visible(
        self,
    ):
        found = (
            self.env["auditlog.log.line"]
            .with_user(self.user_resp_admin)
            .search([])
        )
        self.assertNotIn(self.oos_log_line.id, found.ids)

    # ---------------------------------------------------------------
    # Cas limite — base sans aucune trace correspondante : pas d'exception
    # ---------------------------------------------------------------

    def test_empty_result_raises_no_exception(self):
        found = (
            self.env["auditlog.log"]
            .with_user(self.user_resp_admin)
            .search([("method", "=", "__no_such_method__")])
        )
        self.assertFalse(found)

    # ---------------------------------------------------------------
    # Le complément : le domaine ne borne que les six, et rien de plus
    # ---------------------------------------------------------------
    # Les tests ci-dessus prouvent que les six modèles sont visibles et qu'un
    # septième, absent du domaine, ne l'est pas. Aucun ne tombe si un septième
    # modèle est *ajouté* au domaine : la trace correspondante n'existe pas
    # dans la base de test, donc rien ne la révèle. Ces trois assertions
    # ferment ce mode d'échec en comparant la liste réellement écrite dans le
    # domaine à `AUDITED_MODELS`, la copie indépendante tenue en tête de
    # fichier — c'est la raison d'être de cette copie.

    def _domain_models(self, xml_id, field_path):
        """Les modèles listés par le `in` du domaine, sans passer par l'ORM."""
        domain = ast.literal_eval(self.env.ref(xml_id).domain)
        leaves = [leaf for leaf in domain if leaf[0] == field_path]
        self.assertEqual(len(leaves), 1, "un seul terme borne le domaine")
        self.assertEqual(leaves[0][1], "in")
        return set(leaves[0][2])

    def test_log_rule_domain_lists_exactly_the_six_audited_models(self):
        self.assertEqual(
            self._domain_models(
                "wms_audit_config.rule_auditlog_log_wms_billing_scope",
                "model_id.model",
            ),
            set(AUDITED_MODELS),
        )

    def test_line_rule_domain_lists_exactly_the_six_audited_models(self):
        self.assertEqual(
            self._domain_models(
                "wms_audit_config.rule_auditlog_log_line_wms_billing_scope",
                "log_id.model_id.model",
            ),
            set(AUDITED_MODELS),
        )

    def test_menu_action_domain_matches_the_rule_domain(self):
        domain = ast.literal_eval(
            self.env.ref("wms_audit_config.action_wms_audit_log").domain
        )
        leaves = [leaf for leaf in domain if leaf[0] == "model_model"]
        self.assertEqual(len(leaves), 1)
        self.assertEqual(set(leaves[0][2]), set(AUDITED_MODELS))

    def test_finance_opens_the_menu_action(self):
        """Recette du 27 octobre 2026 : le domaine du menu ne lit pas
        ``ir.model``, que la finance ne lit pas ; il filtre sur le nom
        technique stocké sur la trace."""
        finance = self.env["res.users"].create(
            {
                "name": "QA Finance Audit",
                "login": "qa_finance_audit",
                "email": "qa_finance_audit@example.com",
                "group_ids": [(6, 0, [self.env.ref("wms_security.group_finance").id])],
            }
        )
        domain = ast.literal_eval(
            self.env.ref("wms_audit_config.action_wms_audit_log").domain
        )
        found = self.env["auditlog.log"].with_user(finance).search(domain)
        self.assertTrue(set(self.in_scope_logs.ids) <= set(found.ids))
        self.assertNotIn(self.oos_log, found)
