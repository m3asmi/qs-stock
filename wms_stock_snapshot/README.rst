Stock Snapshot
==============

.. |badge1| image:: https://img.shields.io/badge/maturity-Beta-yellow.png
    :target: https://odoo-community.org/page/development-status
    :alt: Beta
.. |badge2| image:: https://img.shields.io/badge/licence-LGPL--3-blue.svg
    :target: http://www.gnu.org/licenses/lgpl-3.0-standalone.html
    :alt: License: LGPL-3

|badge1| |badge2|

Relevés de stock à date (mensuels, quotidiens avec rétention), alerte de
péremption (DLC) et alerte de dépassement du seuil forfaitaire.

Usage
-----

La liste des relevés n'a pas de bouton « Nouveau » : les relevés sont produits
par les tâches planifiées et par l'assistant « Créer un relevé manuel ». Tapée
à la main, une ligne quotidienne prenait sans message la place de celle de la
tâche du jour, qui saute une ligne déjà présente. Le modèle, lui, ne change
pas : un relevé quotidien ou manuel reste créable et modifiable par le code.

Configuration
-------------

Les destinataires des deux alertes se règlent dans Inventaire > Configuration >
Paramètres, bloc « Opérations ». Chacun est un paramètre système
(``ir.config_parameter``) qui contient des ids ``res.partner`` séparés par des
virgules ; la vérification de mise en service lit ces clés telles quelles.

``wms_stock_snapshot.dlc_alert_days``
    Seuil de l'alerte DLC, en jours (« Seuil de l'alerte DLC », 7 par défaut ;
    une valeur absente, illisible ou nulle vaut 7). La tâche planifiée
    « Alerte quotidienne de péremption (DLC) » signale les lots dont une ligne
    de palette en stock (reçue et rangée ; pas une palette annoncée) porte une DLC
    (``wms.pallet.lot.expiry_date``) au plus tard à ce seuil, périmés compris.
    Le rapport « Produits proches péremption, produits périmés » du tableau de
    bord lit la même sélection.

    - Une activité « Alerte DLC » par lot, ouverte jusqu'à son traitement ;
      traitée, elle n'est pas recréée pour la même DLC.
    - Le courriel part seulement quand l'activité est créée.
    - La même tâche lance le contrôle de traçabilité manquante de
      ``wms_pallet`` ; la tâche propre de ce contrôle est désactivée à chaque
      installation ou mise à jour de ce module.

``wms_stock_snapshot.dlc_recipient_ids``
    Destinataires du courriel de l'alerte DLC, envoyé une fois par activité
    créée.

    - Seuls les contacts d'utilisateurs internes actifs sont acceptés : un
      contact sans utilisateur, un contact du portail, ou un contact qu'un
      utilisateur du portail partage avec un utilisateur interne est refusé à
      l'enregistrement, et écarté, avec un avertissement au journal, s'il
      figure dans la valeur enregistrée.
    - Vide, ou sans contact valable : le courriel part au contact de
      l'entrepôt, à défaut à celui de la société.
    - L'activité « Alerte DLC » reste assignée à l'utilisateur du contact de
      l'entrepôt, quel que soit le réglage.
    - Aucune valeur par défaut : à renseigner à la mise en service.

``wms_stock_snapshot.alert_recipient_ids``
    Destinataires de l'alerte de dépassement du seuil forfaitaire. Vide :
    l'alerte part au contact de la société.
