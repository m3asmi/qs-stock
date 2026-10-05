# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Les expressions de vue sont évaluées par le client web, pas par Python.

L'évaluateur d'Odoo 19 ne connaît pas len() : une expression qui l'appelle
lève une EvalError au rendu et la fiche ne s'ouvre plus. Rien ne le signale
à l'installation — la vue se charge, c'est son affichage qui échoue.
"""

import re

from lxml import etree

from odoo.tests.common import TransactionCase

MODIFIERS = ("invisible", "readonly", "required", "column_invisible")
LEN_CALL = re.compile(r"\blen\s*\(")


class TestViewExpressions(TransactionCase):
    def test_no_wms_view_expression_calls_len(self):
        view_ids = (
            self.env["ir.model.data"]
            .search([("model", "=", "ir.ui.view"), ("module", "=like", "wms\\_%")])
            .mapped("res_id")
        )
        offenders = []
        for view in self.env["ir.ui.view"].browse(view_ids).exists():
            if view.type == "qweb":
                continue  # QWeb s'évalue côté serveur, où len() existe
            # arch_db de chaque vue, extensions comprises : chacune est lue
            # pour ce qu'elle apporte.
            for node in etree.fromstring(view.arch_db).iter():
                for attr in MODIFIERS:
                    if LEN_CALL.search(node.get(attr) or ""):
                        offenders.append(
                            "%s : %s=%r" % (view.xml_id, attr, node.get(attr))
                        )
        self.assertFalse(offenders, "\n".join(sorted(offenders)))
