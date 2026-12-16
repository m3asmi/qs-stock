# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Jeu de catégories de zone neutre, pour les tests des modules qui en dépendent.

Un module métier ne cite pas, dans ses tests, les catégories d'un référentiel
réglementaire dont il ne dépend pas (``wms_onssa_ma``) : il crée les siennes et en
déclare l'incompatibilité par le mécanisme générique de ce module.

Le résultat est le même avec ou sans ``wms_onssa_ma`` installé. Sans parent ni
agrément, ces catégories sont toutes « non classées » pour lui ; la règle qui
isole une catégorie non classée d'une catégorie classée ne joue donc pas entre
elles, et seule la déclaration décide.

``ActionAnalysis`` sert aux tests de vues d'analyse : ce module est le plus bas
dans les dépendances des modules qui en ont, et n'y a pas de module de test commun.
"""
from lxml import etree

from odoo.fields import Command


class ActionAnalysis:
    """Le pivot et le graphique d'une action, chargés comme le client web.

    Tout passe par ``get_views`` sous ``user`` : les mesures sont celles que
    ``computeReportMeasures`` (web/views/utils.js) offrirait, et chacune s'agrège
    par l'``aggregator`` que le serveur annonce pour son champ. Une mesure écrite
    ``champ:avg`` en dur dans un test passerait sans cet attribut.
    """

    def __init__(self, env, action_xmlid, user):
        action = env.ref(action_xmlid)
        self.modes = [mode for _view, mode in action.views]
        self.model = env[action.res_model].with_user(user)
        self.loaded = self.model.get_views(
            action.views + [(action.search_view_id.id, "search")]
        )
        self.fields = self.loaded["models"][action.res_model]["fields"]

    def arch(self, mode):
        return etree.fromstring(self.loaded["views"][mode]["arch"])

    def measures(self, mode):
        """Les champs offerts en mesure par la vue, hors ``__count``."""
        hidden = set(self.arch(mode).xpath("./field[@invisible='1']/@name"))
        return {
            name
            for name, field in self.fields.items()
            if name != "id"
            and name not in hidden
            and field["type"] in ("integer", "float", "monetary")
            and field.get("aggregator")
        }

    def groups(self, mode, domain):
        """Les groupes de la vue, agrégés comme le client web les demande.

        Pivot : ``(cellules, lignes, colonnes, total)``. Graphique : ``(barres,)``.
        """
        arch = self.arch(mode)

        def axes(path):
            return [
                ":".join(filter(None, (node.get("name"), node.get("interval"))))
                for node in arch.xpath(path)
            ]

        rows = axes("./field[@type='row']")
        columns = axes("./field[@type='col']")
        bars = axes("./field[not(@type) and not(@invisible)]")
        grouping_sets = (
            [bars] if mode == "graph" else [rows + columns, rows, columns, []]
        )
        aggregates = ["__count"] + [
            "%s:%s" % (name, self.fields[name]["aggregator"])
            for name in sorted(self.measures(mode))
        ]
        return self.model.formatted_read_grouping_sets(
            domain, grouping_sets, aggregates
        )


def create_zone_category(env, name, code, incompatible=None):
    """Crée une catégorie, incompatible avec ``incompatible`` s'il est donné."""
    return env["wms.zone.category"].create(
        {
            "name": name,
            "code": code,
            "incompatible_category_ids": [
                Command.set(incompatible.ids if incompatible else [])
            ],
        }
    )


def neutral_zone_categories(env):
    """Trois catégories deux à deux incompatibles : ``(froid, frais, isolée)``.

    « Isolée » ne reçoit aucun emplacement dans les tests qui l'utilisent :
    c'est la catégorie pour laquelle le moteur n'a aucun candidat.
    """
    frozen = create_zone_category(env, "Froid négatif (test)", "TEST_FROZEN")
    fresh = create_zone_category(env, "Frais (test)", "TEST_FRESH", frozen)
    isolated = create_zone_category(
        env, "Isolée (test)", "TEST_ISOLATED", frozen | fresh
    )
    return frozen, fresh, isolated
