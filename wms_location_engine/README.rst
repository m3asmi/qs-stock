Location Proposal Engine
========================

.. |badge1| image:: https://img.shields.io/badge/maturity-Beta-yellow.png
    :target: https://odoo-community.org/page/development-status
    :alt: Beta
.. |badge2| image:: https://img.shields.io/badge/licence-LGPL--3-blue.svg
    :target: http://www.gnu.org/licenses/lgpl-3.0-standalone.html
    :alt: License: LGPL-3

|badge1| |badge2|

Socle du moteur de proposition d'emplacement et ses quatre critères durs.

Dépendance clé : ``wms_pallet_dimension.wms_package_type_id`` → ``stock.package.type``
→ ``stock.storage.category.capacity_ids``.  Voir ci-dessous pour la politique de
donnée manquante.

Public API
----------

``suggest_locations(pallet, limit=5)``
    Retourne jusqu'à ``limit`` emplacements candidats, dans l'ordre.
    Le classement porte sur au moins ``max(limit, _WMS_RANKING_POOL)``
    survivants (``_WMS_RANKING_POOL = 5``) : une, trois ou cinq propositions
    demandées donnent la même première, et ``explain`` classe ce même lot.
    Post-filtre de capacité (places libres par format de palette, puis
    ``_check_can_be_used``) par fenêtres successives de
    ``max(limit, 5) × _WMS_CANDIDATE_WINDOW`` candidats : une fenêtre
    suivante n'est lue que tant que moins de ``max(limit, 5)`` emplacements
    ont survécu (jamais un parcours Python du recordset complet d'un coup).
    Les alvéoles réservées au client de la palette sont parcourues d'abord ;
    les alvéoles mutualisées ne complètent que s'il en manque.

``explain(pallet, location)``
    Raison d'éligibilité ou de rejet d'un emplacement.
    Sans ``location`` : message nommant le critère bloquant (INV-044).

``_rank_candidates(candidates, pallet)``
    Hook étendu par TASK-060.  Ne doit jamais réintroduire un candidat
    déjà exclu par un filtre dur.

Critères durs (filtres SQL)
----------------------------

- Critère 1, sanitaire + température — ``wms_zone_category_id``
- Critère 7, dimension — ``stock.storage.category.capacity_ids`` via
  ``wms_package_type_id``
- Critère 8, capacité — ``allow_new_product`` + ``_check_can_be_used``, puis
  les places libres du format de la palette : seuls les colis de ce type se
  comptent contre sa ligne de capacité. Une catégorie « vide seulement »
  (``allow_new_product = 'empty'``) est occupée dès qu'une ligne de
  mouvement ouverte y amène une autre palette, colis typé, sans type ou
  sans colis, ou qu'une ligne de fiche de contrôle de réception encore
  ouverte (réception ni faite ni annulée, ligne non « non conforme ») la
  retient pour une autre palette — lue seulement quand
  ``wms_reception_control`` est installé : ni proposée ni choisie sans
  avertissement, sauf pour la palette en route ou retenue elle-même.

Politique de donnée manquante
------------------------------

- ``dimension.wms_package_type_id`` vide → critère 7 ignoré (fail-open
  documenté).
- Catégorie de stockage sans capacité déclarée → idem.
- ``pallet.sanitary_category_id`` et ``product.wms_zone_category_id``
  vides → refus explicite de suggérer (pas de fail-open).

Classe ABC de l'article
-----------------------

``product.template.abc_classification`` (A, B, C) est définie ici, dans le
seul module qui la lit : le classement la compare à celle des articles déjà
stockés dans la zone (C5, regroupement) et en ajuste la profondeur (C11 : A en
façade, C au fond).  Saisie sur la fiche article, onglet Inventaire.
