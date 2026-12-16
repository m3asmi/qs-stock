Reception Control Valuation
===========================

.. |badge1| image:: https://img.shields.io/badge/maturity-Beta-yellow.png
    :target: https://odoo-community.org/page/development-status
    :alt: Beta
.. |badge2| image:: https://img.shields.io/badge/licence-AGPL--3-blue.svg
    :target: http://www.gnu.org/licenses/agpl-3.0-standalone.html
    :alt: License: AGPL-3

|badge1| |badge2|

Pont installé seul avec ``wms_reception_control`` et ``wms_reception_valuation``.
Le bouton « Palettes » d'une réception montre et compte aussi les palettes
ajoutées sur sa fiche de contrôle, que la validation seule lie à la réception :
le refus de validation pour valeur déclarée nulle y renvoie. Une palette liée à
une autre réception reste sous la sienne seulement ; aucun lien n'est posé plus
tôt et aucune règle de valeur déclarée ne change.
