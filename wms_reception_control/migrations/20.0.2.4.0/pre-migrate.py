# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les lignes de contrôle d'avant la date du contrôle restent sans date.

``control_date`` vaut par défaut le jour de la saisie. Créée par l'ORM à la
mise à jour, la colonne recevrait ce jour sur toutes les lignes existantes
(``Field._init_column_data``), contrôlées bien avant. La colonne est donc
créée vide ici, avant le chargement du module : l'ORM la trouve et n'y écrit
rien. Les statuts qualité et préparation, eux, reçoivent bien leur valeur
par défaut « conforme ». Rejouable : ``IF NOT EXISTS``.
"""


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        ALTER TABLE wms_reception_control_line
        ADD COLUMN IF NOT EXISTS control_date date
        """
    )
