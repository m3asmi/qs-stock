# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ResPartner(models.Model):
    """Identification et profil commercial du client 3PL.

    La création du client est l'étape zéro : aucun flux régulier ne
    s'ouvre sans fiche client. Cette couche porte l'identité et le commercial ;
    le contractuel, la palette et la facturation — Tariff, Forfait, Declared
    value — vivent sur ``contract.contract``.
    Elle pose les champs et n'en consomme aucun — le moteur de facturation les
    lit depuis TASK-075 et suivantes.
    """

    _inherit = "res.partner"

    wms_client_code = fields.Char(
        string="Client Code",
        index=True,
        copy=False,
        help="Code client unique. Axe d'identification et de traçabilité : "
        "toute facture, tout listing et tout mouvement remontent à un "
        "propriétaire unique par ce code.",
    )
    wms_client_category = fields.Selection(
        selection=[
            ("industriel", "Industriel"),
            ("distributeur", "Distributeur"),
            ("importateur", "Importateur"),
            ("exportateur", "Exportateur"),
            ("autre", "Autre"),
        ],
        string="Client Category",
        help="Catégorie client, statut Obligatoire.",
    )
    wms_client_level = fields.Selection(
        selection=[
            ("strategique", "Stratégique"),
            ("majeur", "Majeur"),
            ("standard", "Standard"),
            ("occasionnel", "Occasionnel"),
        ],
        string="Client Level",
        help="Niveau / importance client, statut Recommandé : il sert la "
        "politique tarifaire — le choix du Tariff appliqué au contrat — "
        "comme aide à la décision humaine, et n'entre dans aucun calcul "
        "automatique.",
    )

    # Odoo 19 replaced the _sql_constraints list with models.Constraint
    # attributes; the list form is silently ignored, which would leave INV-105
    # unenforced at database level while still passing every screen-level test.
    # Postgres treats NULLs as distinct in a UNIQUE constraint, so every
    # partner without a client code — each non-3PL contact in the database —
    # stays creatable and none of them collide with another.
    _wms_client_code_uniq = models.Constraint(
        "unique(wms_client_code)",
        "Ce code client est déjà porté par un autre partenaire.",
    )

    def _wms_assert_client_code_available(self, code, exclude=None):
        """Nommer le partenaire déjà porteur du code (FLOW-071).

        Le contrôle court *avant* l'écriture, et non dans un
        ``@api.constrains`` : une contrainte Python s'exécute après le
        ``INSERT``, donc la contrainte de base aurait déjà levé son
        ``IntegrityError`` anonyme et le refus nommé n'aurait jamais lieu.

        Cette couche s'ajoute à la garantie de base, elle ne la remplace
        pas : la Décision 23 rejette une contrainte Python *seule*, parce
        qu'elle ne survivrait ni à l'import de masse ni à l'écriture SQL
        directe. La base reste l'autorité ; ce contrôle existe pour produire
        la sortie attendue — un refus qui nomme le client déjà
        porteur du code, et non un « valeur déjà prise » anonyme.
        """
        if not code:
            return
        domain = [("wms_client_code", "=", code)]
        if exclude:
            domain.append(("id", "not in", exclude.ids))
        holder = self.sudo().with_context(active_test=False).search(domain, limit=1)
        if holder:
            raise ValidationError(
                _(
                    "Client code '%(code)s' is already held by "
                    "'%(holder)s'.",
                    code=code,
                    holder=holder.display_name,
                )
            )

    @api.model_create_multi
    def create(self, vals_list):
        seen = {}
        for vals in vals_list:
            code = vals.get("wms_client_code")
            if not code:
                continue
            if code in seen:
                raise ValidationError(
                    _(
                        "Client code '%(code)s' appears twice in the same "
                        "creation batch.",
                        code=code,
                    )
                )
            seen[code] = True
            self._wms_assert_client_code_available(code)
        return super().create(vals_list)

    def write(self, vals):
        if "wms_client_code" in vals:
            self._wms_assert_client_code_available(
                vals["wms_client_code"], exclude=self
            )
            if vals["wms_client_code"] and len(self) > 1:
                raise ValidationError(
                    _(
                        "One client code cannot be assigned to %(count)s "
                        "partners at once.",
                        count=len(self),
                    )
                )
        return super().write(vals)
