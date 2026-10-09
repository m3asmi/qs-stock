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

Configuration
-------------

Les destinataires des deux alertes se règlent dans Inventaire > Configuration >
Paramètres, bloc « Opérations ». Chacun est un paramètre système
(``ir.config_parameter``) qui contient des ids ``res.partner`` séparés par des
virgules ; la vérification de mise en service lit ces clés telles quelles.

``wms_stock_snapshot.dlc_recipient_ids``
    Destinataires du courriel de l'alerte DLC, envoyé une fois par lot qui
    expire dans les sept jours (tâche planifiée « Alerte quotidienne de
    péremption (DLC) »).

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
