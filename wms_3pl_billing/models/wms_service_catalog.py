# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import fields, models

# Les trois motifs qui rendent une re-palettisation refacturable.
# « Les palettes fournies par l'entrepôt peuvent notamment être refacturées lorsqu'une
# palette client présente plusieurs produits, plusieurs lots/DLC ou des
# dimensions incompatibles et doit être reconstituée. »
#
# Un seul motif par événement : la règle en énonce un par reconstitution, et une
# liste de motifs sur une ligne de facture ne serait opposable à personne.
WMS_REPALLETISATION_MOTIFS = [
    ("multi_product", "Plusieurs produits sur la palette"),
    ("multi_lot_dlc", "Plusieurs lots ou DLC sur la palette"),
    ("dimension_incompatible", "Dimensions incompatibles"),
]


class WmsServiceCatalog(models.Model):
    """Catalogue des douze prestations hors forfait.

    Le catalogue dit ce qui est *facturable* ; ``wms.service.event`` dit ce qui
    a été *fait* ; la ligne de contrat (``contract.line`` de ``qty_type``
    ``wms_service``) dit *combien*. Les trois sont séparés parce qu'ils
    changent à des rythmes différents : le catalogue à l'échelle de l'entrepôt, le
    tarif à l'échelle d'un contrat, l'événement à l'échelle d'une journée.

    Les douze prestations sont livrées en données (``noupdate="1"``) et
    modifiables : la liste se termine par « Autres prestations / Libre / Liste
    contractuelle », donc elle est faite pour être étendue par l'entrepôt sans
    redéveloppement.
    """

    _name = "wms.service.catalog"
    _description = "Accessory Service Catalog"
    _order = "sequence, code"

    sequence = fields.Integer(default=10)
    name = fields.Char(required=True, translate=True, index=True)
    code = fields.Char(
        required=True,
        copy=False,
        index=True,
        help="Code court de la prestation. Sert de clé stable quand l'entrepôt "
        "renomme un libellé commercial.",
    )
    unit_label = fields.Char(
        string="Unit",
        translate=True,
        help="Unité telle que la grille tarifaire l'écrit — « Palette », « Intervention "
        "/ heure », « Étiquette / palette », « Libre ». Volontairement du "
        "texte et non un uom.uom : « Mensuel / forfait » et « Libre » ne "
        "sont pas des unités de mesure convertibles, et les forcer dans "
        "le référentiel des UoM produirait des conversions fausses sur "
        "une facture.",
    )
    trigger_label = fields.Char(
        string="Trigger",
        translate=True,
        help="Déclencheur — « Intervention réelle », « Consommation effective "
        "», « Demande client ». Aide humaine à la saisie : aucun code ne "
        "le lit, parce qu'aucun événement de stock ne peut attester qu'un "
        "filmage a eu lieu (Resolved Decisions).",
    )
    show_when_zero = fields.Boolean(
        string="Show at zero tariff",
        default=True,
        help="« Si la valeur 0; la ligne doit être affichée dans la fac / si "
        "libre non ». Coché : une prestation rendue mais tarifée à zéro "
        "au contrat reste visible sur la facture — c'est la preuve "
        "qu'elle a été rendue, et sa gratuité est un geste commercial que "
        "le client doit voir. Décoché : elle est omise. Le drapeau existe "
        "parce que « si libre non » admet une seconde lecture (un tarif à "
        "saisie libre plutôt qu'une prestation non contractualisée) : l'entrepôt "
        "peut basculer prestation par prestation, sans redéveloppement.",
    )
    propose_on_repalletisation = fields.Boolean(
        string="Propose on re-palletisation",
        default=False,
        help="Prestation proposée à l'opérateur quand une palette est "
        "reconstituée pour un des trois motifs. Une *proposition*, jamais "
        "une facturation automatique : automatiser facturerait au client "
        "des reconstitutions décidées par l'entrepôt pour sa propre commodité. "
        "Porté par le catalogue et non par une liste d'xmlid en Python, "
        "pour que l'entrepôt puisse en ajouter une sans redéveloppement.",
    )
    active = fields.Boolean(default=True)

    _code_uniq = models.Constraint(
        "unique(code)",
        "Ce code de prestation est déjà utilisé par une autre entrée du "
        "catalogue des services accessoires.",
    )
