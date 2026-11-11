Reception Valuation
===================

.. |badge1| image:: https://img.shields.io/badge/maturity-Beta-yellow.png
    :target: https://odoo-community.org/page/development-status
    :alt: Beta
.. |badge2| image:: https://img.shields.io/badge/licence-AGPL--3-blue.svg
    :target: http://www.gnu.org/licenses/agpl-3.0-standalone.html
    :alt: License: AGPL-3

|badge1| |badge2|

Valeur déclarée et estimation de l'assurance des réceptions, et relevé
quotidien des réceptions bloquées sans valeur déclarée.

Configuration
-------------

Inventaire > Configuration > Paramètres, bloc « Opérations » :

``wms_reception_valuation.missing_value_recipient_ids``
    Destinataires du relevé quotidien des réceptions bloquées sans valeur
    déclarée (tâche planifiée « Relevé des réceptions sans valeur déclarée »).
    Paramètre système (``ir.config_parameter``) qui contient des ids
    ``res.partner`` séparés par des virgules ; la vérification de mise en
    service lit cette clé telle quelle.

    - Seuls les contacts d'utilisateurs internes actifs sont acceptés : un
      contact sans utilisateur, un contact du portail, ou un contact qu'un
      utilisateur du portail partage avec un utilisateur interne est refusé à
      l'enregistrement, et écarté, avec un avertissement au journal, s'il
      figure dans la valeur enregistrée.
    - Vide, ou sans contact valable : le relevé part aux membres du groupe
      « Responsable logistique » dotés d'une adresse, à défaut au contact de
      la société.
    - Aucune valeur par défaut : à renseigner à la mise en service.

Le taux d'assurance des réceptions se règle au même endroit ; il est porté
par la société.
