# qs-stock — dépôt de domaine (Odoo 20.0)

Domaine : stock, lots, WMS.

Dépôt de domaine de QS, créé le 2026-12-16 à partir du kit commun des dépôts
(`../scripts/kit_depot_metier/`), sur la décision de Rachid du 2026-12-15 : les dépôts communs
se rangent par domaine, extraits de `qs-socle`, de `l10n_ma` et de `logistics` du bas vers le
haut (`../Architecture_couches_QS.md`, §7 bis). Un module y arrive avec son historique et garde
son nom technique : aucune migration de base, seul le chemin des modules change.

## Position dans l'`addons_path`

```
Odoo core → oca-qs → appstore → qs-base → qs-accounting → qs-sales → qs-purchase → qs-stock → qs-payroll → qs-manufacturing → qs-maintenance → qs-quality → qs-socle → l10n_ma → métiers → biz-*
```

- Une couche commune de la chaîne `SHARED` de `../scripts/qs_layers.py`.
- Ce dépôt ne dépend que du cœur et des couches placées avant lui dans cette chaîne
  (`oca-qs`, `appstore`, `qs-base`, `qs-accounting`, `qs-sales`, `qs-purchase`), jamais d'une couche placée après lui, d'un métier ni d'un client.

Rôle de chaque couche : `../Architecture_couches_QS.md`.

## Ce qui entre ici

- Les modules communs du domaine, neutres et marocains ensemble ; un module marocain garde le
  préfixe `l10n_ma_qs_`.
- Ni valeur ni nom de client : une valeur propre à un client se redéfinit dans son `biz-*`.

L'ordre ne change pas : d'abord la configuration native, puis l'OCA, et ce dépôt seulement pour un
manque commun à ce domaine.

## Ce qui n'entre pas ici

- Ce qui relève d'un autre domaine : le dépôt de ce domaine (§7 bis).
- Ce qui ne sert qu'un métier : le dépôt de ce métier.
- Ce qui est propre à un client : `biz-<client>`.

## Modules

Un dossier par module à la racine, arrivé avec son historique (`git log --follow`).

## Tests et méthode

- Un module : `bash scripts/run_module_tests.sh <module>`, sur une base neuve, sans données de
  démonstration. Le chemin des modules contient le cœur, `oca-qs`, `appstore`, `qs-base`, `qs-accounting`, `qs-sales`, `qs-purchase` et ce dépôt.
- Tout le dépôt : `bash scripts/run_all_modules.sh`.
- Chaque tâche passe par dev-ai (`AGENTS.md`), dans un budget de 1800 secondes.

## Statut du dépôt

- Licence LGPL-3 pour tout le code de QS (décision de Rachid du 2026-10-05).
- Aucun dépôt distant : le dépôt GitHub à créer est `m3asmi/qs-stock`.
- pre-commit est installé, avec la configuration du kit.
