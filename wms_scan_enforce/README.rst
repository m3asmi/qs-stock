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

La même règle vaut sur un type de réception armé à la main : en réception en
une étape, la palette est rangée sur la réception même. La palette y est le
colis de destination de la ligne (elle n'a pas encore de stock), lu par
l'option « colis de destination » (``result_package_id``) de l'écran ;
l'emplacement de destination doit aussi y être scanné.

Le rangement est jugé sur les lignes finales, après toutes les surcharges de
la validation (``_pre_action_done_hook``) : avec ``wms_reception_control``, la
ligne de chaque palette prend l'emplacement validé sur la fiche de contrôle, et
c'est là que la palette doit avoir été scannée. Une réception sans listing n'a
de colis qu'à la validation : sa palette, qui ne peut pas être scannée avant,
est exemptée. Seule l'est la ligne dont le colis, celui d'une palette, n'existait
pas quand la validation a commencé ; la note des colis existants est gardée côté
serveur, jamais lue dans le contexte. Une réception annoncée, dont les palettes
ont leur colis dès la confirmation du listing, reste soumise au scan. À la
réception, un mouvement sans ligne ne reçoit rien et n'est pas refusé.

Une réception sans listing comptée en moins se valide en deux temps (assistant de
reliquat) : au second, le colis de la palette existe déjà et n'est plus exempté.
L'opérateur scanne alors la palette à l'emplacement de la fiche, puis valide.

Un bon dont le type exige le scan (sortie, rangement ou réception) ne passe pas
sur un type d'opération qui ne l'exige pas : seul un responsable du stock, qui
peut déjà décocher « Scan bloquant » sur le type, le peut. Entre deux types
armés, ou vers un type armé, le changement reste libre.

Configuration
-------------

Type d'opération, case « Scan bloquant » : armée d'office sur les types de
sortie ; sur le type de rangement (interne), à cocher par la couche du client,
avec le groupe d'options « INT » comme écran de scan. Sur un type de
réception, à cocher par la couche du client avec le groupe d'options
« Réception rangée » de ce module (palette, article et lot, emplacement,
quantité, confirmation par le magasinier), qu'aucun type ne reçoit d'office :
le groupe « IN » de ``stock_barcodes`` ne lit aucun colis, et son option
d'emplacement de destination, à l'étape 1 quand toutes ses options requises
sont à l'étape 0, n'est jamais proposée au scan.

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
