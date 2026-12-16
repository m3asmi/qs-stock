# AGENTS.md — qs-stock

Dépôt de domaine de QS, pour Odoo 20.0 : stock, lots, WMS. Lire aussi `README.md`,
`../Architecture_couches_QS.md` (§7 bis) et `../addons_path.md`.

## Règles du dépôt

- **Ce qui entre ici.** Les modules communs de ce domaine : les modules neutres et les modules
  marocains (préfixe `l10n_ma_qs_`) du domaine vivent ensemble. Avant d'écrire du code : la
  configuration native, puis l'OCA (`../Plan_rangement_grilles_fonctionnelles.md`).
- **Ce qui n'entre pas ici.**
  - Ce qui relève d'un autre domaine va dans le dépôt de ce domaine (§7 bis).
  - Ce qui ne sert qu'un métier va dans le dépôt de ce métier.
  - Ce qui est propre à un client va dans `biz-<client>`.
- **Place dans la chaîne.** Une couche commune de la chaîne `SHARED` de
  `../scripts/qs_layers.py` : Odoo core → oca-qs → appstore → qs-base → qs-accounting → qs-sales → qs-purchase → qs-stock → qs-payroll → qs-manufacturing → qs-maintenance → qs-quality → qs-socle → l10n_ma → métiers → biz-*.
- **Dépendances.**
  - Le cœur d'Odoo et les couches placées avant ce dépôt dans cette chaîne : `oca-qs`, `appstore`, `qs-base`, `qs-accounting`, `qs-sales`, `qs-purchase`.
  - Aucun module propriétaire (OPL-1) d'`appstore` : un client ne reçoit que les modules qu'il a
    achetés, depuis son `biz-*`.
  - Jamais une couche placée après lui dans la chaîne, un dépôt métier ni un client.
  - Le script de test ne met que ces couches sur le chemin des modules : une dépendance interdite
    fait échouer le contrôle.
- **Valeurs neutres.** Ni valeur ni nom de client : une valeur propre à un client se redéfinit
  dans son `biz-*`, jamais ici.
- **Nommage.** Préfixe `qs_`, ou `l10n_ma_qs_` pour un module marocain ; auteur `Qamar Soft`,
  licence LGPL-3, version `20.0.x.y.z` (décisions de Rachid du 2026-10-05 ; cible Odoo 20.0
  depuis le 2026-10-06). Un module qui change de dépôt garde son nom technique (§7 bis).
- **Tests.**
  - Chaque module a ses tests, lancés sur une base neuve par
    `scripts/run_module_tests.sh <module>`.
  - `dev-ai check` lance `scripts/precommit_changed.sh`, puis tous les modules installables
    (`scripts/run_all_modules.sh`), dans un budget de 1800 secondes.
  - Un module sans test échoue.
- **Pas de dépôt distant** pour l'instant : jamais de push.

## Working with dev-ai

- Open the task with `dev-ai start` (author, its model, delivery). Work only inside the worktree it printed.
- Touch only the task's scope. A file the goal needs joins it with `dev-ai scope-add <path> --reason "…"`.
- Run each `dev-ai` command bare, from the main checkout: behind `cd …&&`, `env`, a pipe,
  a redirect or `&`, your harness's rules no longer match it.
- Run `dev-ai check` before calling the work done. A suite can outlast your shell tool's
  time limit: run it in the background with your harness's own tool and read
  `.dev-ai/tasks/<task>/test.log` in the main checkout. Running it again is always safe.
- Unless the patch is descriptive documentation only, run `dev-ai review` beside the check,
  both in the background; confirm or refute each blocking finding with `dev-ai review --resolve`,
  with evidence; fix what is confirmed, then check and review again. A patch touching a
  secret-bearing file fails its check and its review: take it out.
- Check passed, review passed or not needed: `dev-ai land -m "…" --merge`, within the mandate. Never push.
- End with what you decided without being told: the reviewer is asked exactly that.
