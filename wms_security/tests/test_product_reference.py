# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Référence interne obligatoire, unique par client (CDC v3 §12.1).

Décision du client du 17/11 : un article d'une société 3PL porte une référence
interne, unique pour un même client propriétaire dans la société ; deux clients
peuvent employer la même référence ; un article sans propriétaire est partagé.
Une société hors 3PL garde Odoo seul. Les données existantes ne sont refusées
qu'une fois leur référence, leur client, leur société ou leur activité touchés.
"""

from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.fields import Command
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestProductReference(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_3pl = cls.env.company
        cls.company_3pl.wms_3pl = True
        cls.company_other = cls.env["res.company"].create(
            {"name": "Société hors 3PL référence"}
        )
        cls.client_a = cls.env["res.partner"].create({"name": "Client A référence"})
        cls.client_b = cls.env["res.partner"].create({"name": "Client B référence"})
        cls.Template = cls.env["product.template"]
        cls.Product = cls.env["product.product"]

    def _template(self, name, code=False, company=None, owner=None, **vals):
        company = self.company_3pl if company is None else company
        return self.Template.create(
            {
                "name": name,
                "default_code": code,
                "company_id": company.id,
                "wms_owner_id": owner.id if owner else False,
                **vals,
            }
        )

    # I2 — référence obligatoire
    def test_reference_required_on_3pl_template(self):
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            self._template("Sans référence")

    def test_reference_required_on_a_template_created_without_variant(self):
        """Relecture, tour 14 : `create_product_product=False` saute la
        génération des variantes ; l'article sans attribut garde l'obligation."""
        Template = self.Template.with_context(create_product_product=False)
        self.Template = Template
        for owner, company in ((None, None), (self.client_a, self.company_other)):
            with self.subTest(owner=owner):
                with self.assertRaisesRegex(ValidationError, "internal reference is required"):
                    self._template("Sans variante ni référence", company=company, owner=owner)
        template = self._template("Sans variante avec référence", "REF-NOVAR")
        self.assertFalse(template.product_variant_ids)
        self.assertEqual(template.default_code, "REF-NOVAR")
        template = self._template(
            "Sans variante à attributs", attribute_line_ids=self._attribute_lines()
        )
        self.assertFalse(template.default_code)

    def test_variantless_template_keeps_its_reference_on_write(self):
        """Relecture, tour 15 : un article sans variante ni attribut ne perd pas
        sa référence et n'entre pas sans elle dans une société 3PL ou chez un client."""
        self.Template = self.Template.with_context(create_product_product=False)
        template = self._template("Sans variante écrite", "REF-NOVAR-W")
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            template.default_code = False
        other = self._template("Sans variante hors 3PL", company=self.company_other)
        self.assertFalse(other.product_variant_ids or other.default_code)
        for vals in ({"company_id": self.company_3pl.id}, {"wms_owner_id": self.client_a.id}):
            with self.subTest(vals=vals):
                with self.assertRaisesRegex(ValidationError, "internal reference is required"):
                    other.write(vals)

    def test_variantless_template_reference_is_unique_per_client(self):
        """Relecture, tour 16 (I3) : un article sans variante ni attribut tient
        sa référence unique par client et société, contre un autre article sans
        variante comme contre une variante, dans les deux sens."""
        plain = self.Template
        variantless = self.Template.with_context(create_product_product=False)
        self.Template = variantless
        self._template("Sans variante A1", "REF-NV-DUP", owner=self.client_a)
        with self.assertRaisesRegex(ValidationError, "REF-NV-DUP.*Client A référence"):
            self._template("Sans variante A2", " REF-NV-DUP ", owner=self.client_a)
        self.Template = plain
        with self.assertRaisesRegex(ValidationError, "REF-NV-DUP"):
            self._template("Avec variante A", "REF-NV-DUP", owner=self.client_a)
        self._template("Avec variante A bis", "REF-NV-VAR", owner=self.client_a)
        self.Template = variantless
        with self.assertRaisesRegex(ValidationError, "REF-NV-VAR"):
            self._template("Sans variante A3", "REF-NV-VAR", owner=self.client_a)
        written = self._template("Sans variante A4", "REF-NV-OTHER", owner=self.client_a)
        with self.assertRaisesRegex(ValidationError, "REF-NV-VAR"):
            written.default_code = "REF-NV-VAR"
        # Même référence chez un autre client : permise.
        other = self._template("Sans variante B", "REF-NV-DUP", owner=self.client_b)
        self.assertEqual(other.default_code, "REF-NV-DUP")

    def test_removing_every_attribute_line_requires_the_reference(self):
        """Relecture, tour 15 : sans ses attributs, l'article redevient simple et
        sa variante unique exige sa référence."""
        template = self._template(
            "Article qui perd ses attributs",
            owner=self.client_a,
            attribute_line_ids=self._attribute_lines(),
        )
        removal = [Command.delete(line.id) for line in template.attribute_line_ids]
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            template.write({"attribute_line_ids": removal})
        template.write({"attribute_line_ids": removal, "default_code": "REF-NOATTR"})
        self.assertFalse(template.attribute_line_ids)
        self.assertEqual(template.product_variant_ids.default_code, "REF-NOATTR")

    def test_removing_attribute_lines_directly_requires_the_reference(self):
        """Relecture, tour 15b : la même règle quand les lignes d'attribut sont
        supprimées ou archivées hors de l'écriture de l'article."""
        for action in ("unlink", "archive"):
            with self.subTest(action=action):
                template = self._template(
                    "Article lignes %s" % action,
                    owner=self.client_a,
                    attribute_line_ids=self._attribute_lines(),
                )
                lines = template.attribute_line_ids
                with self.assertRaisesRegex(ValidationError, "internal reference is required"):
                    if action == "unlink":
                        lines.unlink()
                    else:
                        lines.write({"active": False})

    def test_reference_required_on_3pl_variant(self):
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            self.Product.create(
                {"name": "Variante sans référence", "company_id": self.company_3pl.id}
            )

    def test_reference_required_with_client_owner(self):
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            self.Product.create(
                {"name": "Article du client sans référence", "wms_owner_id": self.client_a.id}
            )

    def test_reference_cannot_be_cleared(self):
        template = self._template("Référence vidée", "REF-CLEAR")
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            template.default_code = False
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            template.product_variant_id.write({"default_code": False})

    def test_reference_required_for_a_restricted_user(self):
        """La règle tient sous un utilisateur qui crée des articles, pas seulement l'admin."""
        manager = new_test_user(
            self.env,
            login="gestionnaire_articles_reference",
            groups="stock.group_stock_manager,product.group_product_manager",
            company_id=self.company_3pl.id,
        )
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            self.Template.with_user(manager).create(
                {"name": "Sans référence utilisateur", "company_id": self.company_3pl.id}
            )
        product = self.Template.with_user(manager).create(
            {
                "name": "Avec référence utilisateur",
                "default_code": "REF-USER",
                "company_id": self.company_3pl.id,
            }
        )
        self.assertEqual(product.default_code, "REF-USER")

    def test_variant_created_with_its_reference(self):
        product = self.Product.create(
            {
                "name": "Variante avec référence",
                "default_code": "REF-VARIANT",
                "company_id": self.company_3pl.id,
                "wms_owner_id": self.client_a.id,
            }
        )
        self.assertEqual(product.product_tmpl_id.wms_owner_id, self.client_a)

    # I3 — unicité par client
    def test_same_reference_for_two_clients_is_allowed(self):
        first = self._template("Article A", "REF-SHARED", owner=self.client_a)
        second = self._template("Article B", "REF-SHARED", owner=self.client_b)
        self.assertEqual(first.default_code, second.default_code)

    def test_same_reference_for_one_client_is_refused(self):
        self._template("Article A1", "REF-DUP", owner=self.client_a)
        with self.assertRaisesRegex(ValidationError, "REF-DUP.*Client A référence"):
            self._template("Article A2", "REF-DUP", owner=self.client_a)

    def test_same_reference_among_shared_articles_is_refused(self):
        self._template("Partagé 1", "REF-SHR")
        with self.assertRaisesRegex(ValidationError, "REF-SHR"):
            self._template("Partagé 2", "REF-SHR")

    def test_client_article_and_shared_article_may_share_a_reference(self):
        self._template("Partagé", "REF-MIX")
        owned = self._template("Du client", "REF-MIX", owner=self.client_a)
        self.assertEqual(owned.wms_owner_id, self.client_a)

    def test_same_reference_in_another_company_is_allowed(self):
        self._template("Société 1", "REF-CMP", owner=self.client_a)
        other_3pl = self.env["res.company"].create(
            {"name": "Autre société 3PL référence", "wms_3pl": True}
        )
        product = self._template("Société 2", "REF-CMP", company=other_3pl, owner=self.client_a)
        self.assertEqual(product.company_id, other_3pl)

    def test_changing_owner_into_a_duplicate_is_refused(self):
        self._template("Article A", "REF-MOVE", owner=self.client_a)
        product_b = self._template("Article B", "REF-MOVE", owner=self.client_b)
        with self.assertRaisesRegex(ValidationError, "REF-MOVE"):
            product_b.wms_owner_id = self.client_a

    def test_writing_a_duplicate_reference_is_refused(self):
        self._template("Article A", "REF-W1", owner=self.client_a)
        product = self._template("Article A bis", "REF-W2", owner=self.client_a)
        with self.assertRaisesRegex(ValidationError, "REF-W1"):
            product.product_variant_id.default_code = "REF-W1"

    def test_archived_article_frees_its_reference(self):
        old = self._template("Ancien", "REF-ARCH", owner=self.client_a)
        old.action_archive()
        new = self._template("Nouveau", "REF-ARCH", owner=self.client_a)
        self.assertTrue(new.active)
        with self.assertRaisesRegex(ValidationError, "REF-ARCH"):
            old.action_unarchive()

    # I5 — hors 3PL, rien ne change
    def test_non_3pl_company_is_unchanged(self):
        first = self._template("Hors 3PL sans référence", company=self.company_other)
        self.assertFalse(first.default_code)
        self._template("Hors 3PL 1", "REF-OTHER", company=self.company_other)
        second = self._template("Hors 3PL 2", "REF-OTHER", company=self.company_other)
        self.assertEqual(second.default_code, "REF-OTHER")

    # I2 — décision du 17/11 : une variante qu'Odoo génère depuis les attributs
    # de l'article naît sans référence ; la fiche de la variante la demande.
    # Toute autre création d'une variante sans référence reste refusée.
    def _attribute_lines(self, create_variant="always", names=("Petit", "Grand")):
        attribute = self.env["product.attribute"].create(
            {
                "name": "Calibre référence %s" % create_variant,
                "create_variant": create_variant,
                "value_ids": [Command.create({"name": name}) for name in names],
            }
        )
        return [
            Command.create(
                {"attribute_id": attribute.id, "value_ids": [Command.set(attribute.value_ids.ids)]}
            )
        ]

    def _legacy_template(self, name, **vals):
        """Un article sans référence d'une société devenue 3PL après sa création."""
        legacy_company = self.env["res.company"].create({"name": "Société %s" % name})
        template = self._template(name, company=legacy_company, **vals)
        legacy_company.wms_3pl = True
        return template

    def test_variants_generated_at_creation_are_accepted_without_reference(self):
        for code in ("REF-VAR", False):
            with self.subTest(code=code):
                template = self._template(
                    "Article à variantes %s" % code,
                    code,
                    owner=self.client_a,
                    attribute_line_ids=self._attribute_lines(),
                )
                self.assertEqual(len(template.product_variant_ids), 2)
                self.assertFalse(any(template.product_variant_ids.mapped("default_code")))

    def test_single_generated_variant_is_accepted_without_reference(self):
        """Relecture, constat 1 : un article à une seule valeur d'attribut naît
        sans référence, comme la fiche le permet ; sa variante unique est générée
        par Odoo. Sans attribut, l'article reste refusé (I2)."""
        template = self._template(
            "Article à une valeur",
            owner=self.client_a,
            attribute_line_ids=self._attribute_lines("always", names=("Unique",)),
        )
        self.assertEqual(len(template.product_variant_ids), 1)
        self.assertFalse(template.product_variant_ids.default_code)
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            self._template("Sans attribut ni référence", owner=self.client_a)

    def test_client_change_of_an_article_with_unreferenced_variants(self):
        """Décision (b) du 17/11 : changer le client, la société ou l'activité
        d'un article à attributs ne juge que l'unicité de ses variantes ; sans
        attribut, la référence reste obligatoire."""
        template = self._template(
            "Article à variantes client", owner=self.client_a,
            attribute_line_ids=self._attribute_lines(),
        )
        template.wms_owner_id = self.client_b
        self.assertEqual(template.product_variant_ids.wms_owner_id, self.client_b)
        template.product_variant_ids[:1].default_code = "REF-MV"
        self._template("Article A même référence", "REF-MV", owner=self.client_a)
        with self.assertRaisesRegex(ValidationError, "REF-MV"):
            template.wms_owner_id = self.client_a
        legacy = self._legacy_template("Historique sans attribut")
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            legacy.wms_owner_id = self.client_a

    def test_variants_added_to_an_article_are_accepted_without_reference(self):
        """Une troisième variante s'ajoute aussi (relecture codex, tour 3)."""
        template = self._template("Article sans variante", "REF-ADD")
        template.attribute_line_ids = self._attribute_lines()
        self.assertEqual(len(template.product_variant_ids), 2)
        line = template.attribute_line_ids
        medium = self.env["product.attribute.value"].create(
            {"name": "Moyen", "attribute_id": line.attribute_id.id}
        )
        line.value_ids = [Command.link(medium.id)]
        self.assertEqual(len(template.product_variant_ids), 3)

    def test_variants_added_to_an_article_without_reference_are_accepted(self):
        template = self._legacy_template("Historique à variantes")
        template.attribute_line_ids = self._attribute_lines()
        self.assertEqual(len(template.product_variant_ids), 2)

    def test_dynamic_variant_is_accepted_without_reference(self):
        template = self._template(
            "Article dynamique", "REF-DYN", attribute_line_ids=self._attribute_lines("dynamic")
        )
        small = template.attribute_line_ids.product_template_value_ids[:1]
        variant = template._create_product_variant(small)
        self.assertTrue(variant)
        self.assertFalse(variant.default_code)

    def test_variant_created_by_rpc_without_reference_is_refused(self):
        """Hors de la génération par Odoo, même avec la clé en contexte."""
        template = self._template(
            "Article dynamique RPC", "REF-RPC", attribute_line_ids=self._attribute_lines("dynamic")
        )
        small = template.attribute_line_ids.product_template_value_ids[:1]
        vals = {
            "product_tmpl_id": template.id,
            "product_template_attribute_value_ids": [Command.set(small.ids)],
        }
        for context in ({}, {"wms_security_generating_variants": True}):
            with self.subTest(context=context):
                with self.assertRaisesRegex(ValidationError, "internal reference is required"):
                    self.Product.with_context(**context).create(dict(vals))

    def test_variant_reactivated_by_generation_keeps_its_reference_unique(self):
        """La génération exempte la seule obligation de référence, pas l'unicité."""
        template = self._template(
            "Article régénéré",
            owner=self.client_a,
            attribute_line_ids=self._attribute_lines(),
        )
        variant = template.product_variant_ids[:1]
        variant.default_code = "REF-REGEN"
        variant.action_archive()
        self._template("Autre article même référence", "REF-REGEN", owner=self.client_a)
        with self.assertRaisesRegex(ValidationError, "REF-REGEN"):
            template._create_variant_ids()

    def test_blank_reference_is_missing(self):
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            self._template("Référence blanche", "   ")
        template = self._template("Référence à vider", "REF-BLANK")
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            template.product_variant_id.default_code = "  "

    def test_padded_reference_is_a_duplicate(self):
        self._template("Référence nette", "REF-PAD", owner=self.client_a)
        with self.assertRaisesRegex(ValidationError, "REF-PAD"):
            self.Product.create(
                {
                    "name": "Référence avec espaces",
                    "default_code": " REF-PAD ",
                    "company_id": self.company_3pl.id,
                    "wms_owner_id": self.client_a.id,
                }
            )

    def test_unicode_padded_reference_is_another_reference(self):
        """Relecture, tour 18 : seuls les blancs ASCII que SQL ôte (`SQL_BLANKS`)
        entourent une référence ; une espace insécable ou cadratin en fait partie,
        en Python comme en SQL, à l'unicité comme à la recherche."""
        plain = self._template("Référence ASCII", "REF-NB", owner=self.client_a)
        nbsp = self._template("Référence insécable", "REF-NB ", owner=self.client_a)
        emsp = self._template("Référence cadratin", " REF-NB", owner=self.client_a)
        self.assertEqual(nbsp.default_code, "REF-NB ")
        self.assertEqual(emsp.default_code, " REF-NB")
        with self.assertRaisesRegex(ValidationError, "REF-NB"):
            self._template("Référence insécable bis", "\tREF-NB  ", owner=self.client_a)
        with self.assertRaisesRegex(ValidationError, "REF-NB"):
            self._template("Référence ASCII bis", " REF-NB\n", owner=self.client_a)
        self.assertTrue(plain.active and nbsp.active and emsp.active)

    def test_unicode_blank_reference_is_a_reference(self):
        """Une référence faite d'une espace insécable n'est pas vide : SQL ne
        l'ôte pas, Python non plus (relecture, tour 18)."""
        template = self._template("Référence insécable seule", " ")
        self.assertEqual(template.default_code, " ")

    def test_generated_variant_reactivated_without_reference_is_refused(self):
        template = self._template(
            "Article réactivé", "REF-REACT", attribute_line_ids=self._attribute_lines()
        )
        variant = template.product_variant_ids[:1]
        variant.action_archive()
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            variant.action_unarchive()

    def test_template_form_with_several_variants_saves_without_reference(self):
        """Les variantes ne sont générées qu'à l'enregistrement : la fiche d'un
        article à plusieurs valeurs d'attribut ne demande pas sa référence."""
        attribute = self.env["product.attribute"].create(
            {
                "name": "Calibre fiche",
                "value_ids": [Command.create({"name": "S"}), Command.create({"name": "L"})],
            }
        )
        # Les attributs de la fiche ne s'affichent qu'avec les variantes activées.
        self.env.user.group_ids = [
            Command.link(self.env.ref("product.group_product_variant").id)
        ]
        form = self._form(self.company_3pl, "product.template", self.TEMPLATE_FORM)
        form.name = "Fiche à variantes sans référence"
        with form.attribute_line_ids.new() as line:
            line.attribute_id = attribute
            for value in attribute.value_ids:
                line.value_ids.add(value)
        template = form.save()
        self.assertEqual(len(template.product_variant_ids), 2)
        self.assertFalse(template.default_code)

    def test_variant_form_requires_the_reference_of_a_generated_variant(self):
        template = self._template(
            "Article fiche variante", "REF-VFORM", attribute_line_ids=self._attribute_lines()
        )
        variant = template.product_variant_ids[:1]
        form = Form(variant, view=self.VARIANT_FORM)
        form.barcode = "VFORM-1"
        with self.assertRaisesRegex(AssertionError, "default_code"):
            form.save()
        form.default_code = "REF-VFORM-1"
        self.assertEqual(form.save().default_code, "REF-VFORM-1")

    def test_non_3pl_variants_are_unchanged(self):
        template = self._template(
            "Hors 3PL à variantes",
            "REF-OTHER-VAR",
            company=self.company_other,
            attribute_line_ids=self._attribute_lines(),
        )
        self.assertFalse(any(template.product_variant_ids.mapped("default_code")))

    # Article sans société (cas d'un client 3PL), décision du 17/11 : l'ORM ne le juge
    # que s'il a un client ; la fiche exige sa référence sous une société 3PL.
    def _no_company_env(self, company):
        return self.Template.with_context(allowed_company_ids=company.ids)

    def test_article_without_company_nor_owner_is_not_refused_by_the_orm(self):
        Template = self._no_company_env(self.company_3pl)
        product = Template.create({"name": "Article sans société"})
        self.assertFalse(product.company_id or product.default_code)
        Template.create({"name": "Sans société 1", "default_code": "REF-NOCO-SHR"})
        second = Template.create({"name": "Sans société 2", "default_code": "REF-NOCO-SHR"})
        self.assertEqual(second.default_code, "REF-NOCO-SHR")

    def test_article_without_company_unique_per_owner(self):
        Template = self._no_company_env(self.company_3pl)

        def vals(name, owner):
            return {"name": name, "default_code": "REF-NOCO", "wms_owner_id": owner.id}

        Template.create(vals("Sans société A", self.client_a))
        other = Template.create(vals("Sans société B", self.client_b))
        self.assertFalse(other.company_id)
        with self.assertRaisesRegex(ValidationError, "REF-NOCO.*Client A référence"):
            Template.create(vals("Sans société A bis", self.client_a))
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            Template.create(
                {"name": "Sans société ni référence", "wms_owner_id": self.client_a.id}
            )

    # Écran : la fiche exige la référence sous une société courante 3PL.
    TEMPLATE_FORM = "product.product_template_only_form_view"
    VARIANT_FORM = "product.product_normal_form_view"

    def _form(self, companies, model, view):
        """La fiche sous `companies`, la première étant la société courante."""
        return Form(self.env[model].with_context(allowed_company_ids=companies.ids), view=view)

    def test_form_requires_the_reference_in_a_3pl_company(self):
        for model, view in (
            ("product.template", self.TEMPLATE_FORM),
            ("product.product", self.VARIANT_FORM),
        ):
            with self.subTest(model=model):
                form = self._form(self.company_3pl, model, view)
                form.name = "Fiche sans référence"
                with self.assertRaisesRegex(AssertionError, "default_code"):
                    form.save()
                form.default_code = "REF-FORM-%s" % model
                self.assertEqual(form.save().default_code, "REF-FORM-%s" % model)

    def test_form_saves_without_reference_in_a_non_3pl_company(self):
        for model, view in (
            ("product.template", self.TEMPLATE_FORM),
            ("product.product", self.VARIANT_FORM),
        ):
            with self.subTest(model=model):
                form = self._form(self.company_other, model, view)
                form.name = "Fiche hors 3PL sans référence"
                self.assertFalse(form.save().default_code)

    def test_form_of_a_non_3pl_article_in_a_3pl_company_saves_without_reference(self):
        """La société de l'article passe avant la société courante (I5)."""
        form = self._form(
            self.company_3pl | self.company_other, "product.template", self.TEMPLATE_FORM
        )
        form.name = "Article d'une société hors 3PL"
        form.company_id = self.company_other
        self.assertFalse(form.save().default_code)

    # I6 — données existantes et mise à niveau
    def test_existing_articles_stay_editable_until_their_reference_is_touched(self):
        """Une société qui devient 3PL garde ses articles sans référence ou en doublon.

        Ils restent modifiables (nom, prix) ; seule une écriture de leur
        référence, de leur client, de leur société ou de leur activité les juge.
        """
        legacy_company = self.env["res.company"].create({"name": "Société historique"})
        no_reference = self._template("Historique sans référence", company=legacy_company)
        dup_1 = self._template("Historique 1", "REF-OLD", company=legacy_company)
        dup_2 = self._template("Historique 2", "REF-OLD", company=legacy_company)
        legacy_company.wms_3pl = True
        no_reference.write({"name": "Historique renommé", "list_price": 12.0})
        dup_2.product_variant_id.write({"standard_price": 3.0})
        self.assertEqual(dup_1.default_code, dup_2.default_code)
        with self.assertRaisesRegex(ValidationError, "internal reference is required"):
            no_reference.wms_owner_id = self.client_a
        with self.assertRaisesRegex(ValidationError, "REF-OLD"):
            dup_2.default_code = "REF-OLD"

    def test_like_wildcards_are_compared_exactly(self):
        """Relecture, tour 17 : l'unicité d'une référence `_` ou `%` ne charge
        que les articles de cette référence exacte, jamais le catalogue du
        client ; un doublon entouré d'espaces reste refusé."""
        for index in range(4):
            self._template(f"Catalogue joker {index}", f"REF-JK-{index}", owner=self.client_a)
        joker = self._template("Joker _", "_", owner=self.client_a).product_variant_id
        percent = self._template("Joker %", "%", owner=self.client_a).product_variant_id
        loaded = []
        spies = []
        for model in (self.Product, self.Template):
            search = type(model).search

            def spy(records, domain, *args, _search=search, **kwargs):
                found = _search(records, domain, *args, **kwargs)
                loaded.append(len(found))
                return found

            spies.append(patch.object(type(model), "search", spy))
        with spies[0], spies[1]:
            self.Product._wms_check_unique_references(joker | percent)
        self.assertTrue(loaded)
        self.assertLessEqual(max(loaded), 2)
        with self.assertRaisesRegex(ValidationError, "Internal reference _ is already"):
            self._template("Joker _ bis", " _ ", owner=self.client_a)

    def test_no_database_constraint_on_references(self):
        """Pas de contrainte SQL : une mise à niveau ne bute pas sur les données existantes."""
        self.env.cr.execute(
            """
            SELECT indexrelid::regclass::text FROM pg_index
             WHERE indrelid IN ('product_template'::regclass, 'product_product'::regclass)
               AND indisunique
               AND (pg_get_indexdef(indexrelid) ILIKE %s OR pg_get_indexdef(indexrelid) ILIKE %s)
            """,
            ("%default_code%", "%wms_owner_id%"),
        )
        self.assertFalse(self.env.cr.fetchall())
        self.env.cr.execute(
            """
            SELECT conname FROM pg_constraint
             WHERE conrelid IN ('product_template'::regclass, 'product_product'::regclass)
               AND contype IN ('c', 'u', 'x')
            """
        )
        self.assertFalse(self.env.cr.fetchall())
