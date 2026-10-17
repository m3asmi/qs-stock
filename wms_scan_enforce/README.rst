Scan Enforce
============

.. |badge1| image:: https://img.shields.io/badge/maturity-Beta-yellow.png
    :target: https://odoo-community.org/page/development-status
    :alt: Beta
.. |badge2| image:: https://img.shields.io/badge/licence-LGPL--3-blue.svg
    :target: http://www.gnu.org/licenses/lgpl-3.0-standalone.html
    :alt: License: LGPL-3

|badge1| |badge2|

Scan bloquant à la sortie et contrôle au chargement : comparaison sur six
dimensions avec la demande de sortie, bon de livraison non validable sur écart
non traité, et relevé quotidien des sorties bloquées faute de scan.

Au rangement, le même « Scan bloquant », coché à la main sur un type
d'opération interne, refuse la validation tant que chaque ligne n'a pas sa
palette scannée puis son emplacement de destination scanné sur l'écran de scan
(groupe d'options « INT » de ``stock_barcodes``). Une ligne sans palette, ou
dont l'emplacement ou la palette a changé depuis le scan, est refusée.

Configuration
-------------

Type d'opération, case « Scan bloquant » : armée d'office sur les types de
sortie ; sur le type de rangement (interne), à cocher par la couche du client,
avec le groupe d'options « INT » comme écran de scan.

Inventaire > Configuration > Paramètres, bloc « Opérations » :

``wms_scan_enforce.unscanned_recipient_ids``
    Destinataires du relevé quotidien des sorties bloquées faute de scan
    (tâche planifiée « Relevé des sorties bloquées faute de scan »).
    Paramètre système (``ir.config_parameter``) qui contient des ids
    ``res.partner`` séparés par des virgules ; la vérification de mise en
    service lit cette clé telle quelle.

    - Seuls les contacts d'utilisateurs internes actifs sont acceptés : un
      contact sans utilisateur, un contact du portail, ou un contact qu'un
      utilisateur du portail partage avec un utilisateur interne est refusé à
      l'enregistrement, et écarté, avec un avertissement au journal, s'il
      figure dans la valeur enregistrée.
    - Vide, ou sans contact valable : le relevé part aux membres du groupe
      « Coordinateur logistique » dotés d'une adresse, à défaut au contact de
      la société.
    - Aucune valeur par défaut : à renseigner à la mise en service.
