# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
# Vocabulaire du projet (dp-docs/domain/UBIQUITOUS_LANGUAGE.md) :
#   `Declared value`, `Reception 3PL`.
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

#: Partagé avec `res.config.settings` : deux listes divergentes finiraient par
#: proposer à l'écran un mode que le modèle ne connaît pas.
N3_MODE_SELECTION = [
    ("toujours", "Validation finale exigée sur toute réception"),
    ("conditionnel", "Validation finale exigée au-delà du seuil ou de l'écart"),
]


#: Les paliers livrés par ce module (data/tier_definition_data.xml).
TIERS = (
    "wms_picking_workflow.tier_def_incoming_n2",
    "wms_picking_workflow.tier_def_incoming_n3",
    "wms_picking_workflow.tier_def_outgoing_n2",
)


class ResCompany(models.Model):
    """Réglages du troisième niveau de validation des réceptions.

    La règle métier ne rend N3 obligatoire que « si valeur déclarée >
    seuil OU écart > 5 % » — mais il ne chiffre nulle part ce seuil. Le montant
    est donc un réglage de la société, et non une constante.

    Le défaut du champ reste ``toujours`` ; une politique livrée par les
    données d'un module client (mode, seuil) est posée par
    ``_wms_apply_n3_policy`` sur les seules sociétés restées au réglage d'usine
    (INV-146 : une décision prise sur la base n'est jamais écrasée).
    """

    _inherit = "res.company"

    wms_n3_mode = fields.Selection(
        selection=N3_MODE_SELECTION,
        string="Validation finale des réceptions",
        default="toujours",
        required=True,
        help="« Validation finale exigée sur toute réception » reproduit le "
        "comportement historique. « Validation finale exigée au-delà du seuil "
        "ou de l'écart » applique la "
        "règle conditionnelle, et exige un seuil renseigné.",
    )
    wms_seuil_n3 = fields.Monetary(
        string="Seuil de valeur déclarée (validation finale)",
        currency_field="currency_id",
        default=0.0,
        help="Au-dessus de ce montant, la réception exige la validation du "
        "responsable logistique. Sans valeur, le mode conditionnel ne peut "
        "pas être activé.",
    )
    wms_taux_ecart_n3 = fields.Float(
        string="Écart déclenchant la validation finale (%)",
        default=5.0,
        help="Écart entre palettes annoncées et palettes reçues, en "
        "pourcentage, au-delà duquel la réception exige la validation du "
        "responsable logistique.",
    )

    @api.constrains("wms_taux_ecart_n3")
    def _check_wms_taux_ecart(self):
        """Le taux reste un pourcentage, et le 5 % de la règle N3 reste atteignable.

        Sans borne, un taux porté à 10 000 % neutraliserait en silence la
        moitié de la règle : l'écart ne déclencherait plus jamais N3, et rien
        ne le signalerait.
        """
        for company in self:
            if not 0 < company.wms_taux_ecart_n3 <= 100:
                raise ValidationError(
                    _(
                        "Société %(company)s : l'écart déclenchant la validation "
                        "finale doit être un pourcentage compris "
                        "entre 0 exclu et 100 inclus.",
                        company=company.display_name,
                    )
                )

    @api.constrains("wms_n3_mode", "wms_seuil_n3")
    def _check_wms_n3_threshold(self):
        """INV-147 — le mode conditionnel ne s'arme jamais à vide.

        Un seuil nul avec le mode conditionnel rendrait la condition
        « valeur déclarée > seuil » vraie pour toute réception de valeur
        positive, ou fausse pour une réception à zéro — dans les deux cas
        c'est un réglage que personne n'a voulu. Le refus vaut mieux qu'un
        circuit d'approbation silencieusement faux.
        """
        for company in self:
            if company.wms_n3_mode == "conditionnel" and company.wms_seuil_n3 <= 0:
                raise ValidationError(
                    _(
                        "Société %(company)s : le seuil de valeur déclarée doit "
                        "être renseigné avant d'exiger la validation finale "
                        "uniquement au-delà du seuil. Sans seuil, la validation "
                        "finale ne "
                        "serait plus exigé de façon fiable.",
                        company=company.display_name,
                    )
                )

    def write(self, vals):
        """Une société qui cesse d'être 3PL voit ses transferts ouverts libérés
        des demandes d'approbation des paliers livrés."""
        leaving = self.browse()
        if "wms_3pl" in vals and not vals["wms_3pl"]:
            leaving = self.filtered("wms_3pl")
        result = super().write(vals)
        if leaving:
            tiers = self.env["tier.definition"]
            for name in TIERS:
                tiers |= self.env.ref(name, raise_if_not_found=False) or tiers.browse()
            leaving._wms_release_tier_reviews(tiers)
        return result

    def _wms_release_tier_reviews(self, tiers):
        """Retire les demandes non approuvées de ces paliers sur les transferts
        non faits de ces sociétés : tant qu'elles existent,
        stock_picking_tier_validation refuse la validation du bon. Les
        approbations déjà données restent dans l'historique."""
        if not self or not tiers:
            return
        reviews = (
            self.env["tier.review"]
            .sudo()
            .search(
                [
                    ("definition_id", "in", tiers.ids),
                    ("model", "=", "stock.picking"),
                    ("status", "in", ("waiting", "pending", "rejected")),
                ]
            )
        )
        pickings = self.env["stock.picking"].sudo().browse(reviews.mapped("res_id"))
        released = pickings.exists().filtered(
            lambda picking: picking.company_id in self
            and picking.state not in ("done", "cancel")
        )
        reviews.filtered(lambda review: review.res_id in released.ids).unlink()

    @api.model
    def _wms_apply_n3_policy(self, mode, threshold):
        """Pose la politique N3 livrée sur les sociétés restées au réglage d'usine.

        Appelée par les données du module client qui porte les valeurs, à
        son installation. Une société dont le mode ou le seuil a déjà été touché
        garde son réglage : la politique livrée ne remplace jamais une
        décision prise sur la base.
        """
        untouched = self.sudo().search(
            [("wms_n3_mode", "=", "toujours"), ("wms_seuil_n3", "<=", 0.0)]
        )
        # One company at a time: the threshold is monetary, and a single write
        # on companies of different currencies raises "Got multiple currencies".
        for company in untouched:
            company.write({"wms_n3_mode": mode, "wms_seuil_n3": threshold})
        return untouched
