# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Palettes reçues, pour les fixtures de facturation."""


def create_received_pallets(pallets, vals_list):
    """Créer des palettes reçues : rangées, chacune dans son colis.

    Une palette se facture depuis son arrivée (décision du 9 octobre 2026) :
    encore en brouillon — annoncée, jamais reçue —, elle n'entre ni dans
    l'assiette de l'entreposage ni dans la couverture du risque. Une fixture
    qui doit être facturée crée donc des palettes rangées, à la date de
    réception qu'elle choisit. L'état « rangée » exige un emplacement, que la
    palette tient de son colis : une palette sans colis reçoit le sien, posé
    sur le stock de sa société.

    ``pallets`` est le modèle ``wms.pallet`` dans l'environnement voulu
    (société, utilisateur).
    """
    env = pallets.env
    vals_list = [dict(vals, state=vals.get("state", "stored")) for vals in vals_list]
    unpacked = [vals for vals in vals_list if not vals.get("package_id")]
    stock_by_company = {}
    for vals in unpacked:
        company_id = vals.get("company_id") or env.company.id
        if company_id not in stock_by_company:
            stock_by_company[company_id] = (
                env["stock.warehouse"]
                .search([("company_id", "=", company_id)], limit=1)
                .lot_stock_id
            )
    packages = env["stock.package"].create(
        [
            {
                "location_id": stock_by_company[
                    vals.get("company_id") or env.company.id
                ].id
            }
            for vals in unpacked
        ]
    )
    for vals, package in zip(unpacked, packages):
        vals["package_id"] = package.id
    return pallets.create(vals_list)
