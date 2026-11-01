# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, fields, models
from odoo.tools import SQL

# Les tables dont une ligne prouve qu'une société exerce déjà en 3PL. Lues en
# SQL : leurs modules sont plus haut que celui-ci et peuvent être absents.
_WMS_ACTIVITY_TABLES = ("wms_pallet", "wms_reception_control", "wms_outbound_request")


class ResCompany(models.Model):
    """La société exerce-t-elle l'activité d'entrepôt 3PL ?

    Une base peut porter des sociétés d'autres métiers (fabrication, immobilier,
    transit). Les gardes des modules wms_* (valeur déclarée, fiche de contrôle,
    circuit d'approbation, réservation par client, scan bloquant, droits sur le
    stock fait) ne valent que pour une société cochée : les autres reçoivent,
    livrent et corrigent leur stock comme avec Odoo seul.
    """

    _inherit = "res.company"

    wms_3pl = fields.Boolean(
        string="Société logistique 3PL",
        default=False,
        help="Cochée, la société suit les règles de l'entrepôt 3PL : valeur "
        "déclarée et fiche de contrôle à la réception, circuit d'approbation, "
        "sortie limitée au stock du client et scannée, stock fait corrigé par "
        "un responsable. Décochée, ses transferts suivent Odoo seul.",
    )

    @api.model
    def _wms_mark_3pl_companies(self):
        """Cocher les sociétés qui exercent déjà en 3PL, et la société unique.

        Appelée à l'installation et à la mise à niveau de ce module : une base
        où l'entrepôt tournait garde toutes ses gardes, et une base à une seule
        société qui installe l'entrepôt en fait sa société 3PL. Une base à
        plusieurs sociétés installée à neuf n'en coche aucune : l'administrateur
        ou la couche du client choisit.
        """
        company_ids = set()
        cr = self.env.cr
        for table in _WMS_ACTIVITY_TABLES:
            cr.execute("SELECT to_regclass(%s)", (table,))
            if cr.fetchone()[0]:
                cr.execute(
                    SQL(
                        "SELECT DISTINCT company_id FROM %s WHERE company_id IS NOT NULL",
                        SQL.identifier(table),
                    )
                )
                company_ids.update(row[0] for row in cr.fetchall())
        companies = self.sudo().with_context(active_test=False).search([])
        if len(companies) == 1:
            company_ids.update(companies.ids)
        marked = self.sudo().browse(company_ids).exists().filtered(lambda c: not c.wms_3pl)
        marked.write({"wms_3pl": True})
        return marked
