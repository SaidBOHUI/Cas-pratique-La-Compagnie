Index rejeté : Claude m'a initialement proposé un index composite (origin, destination) comme choix n°1, justifié par un besoin de filtrage sur une route spécifique. J'ai challengé ce choix car la Requête 2 du sujet est un GROUP BY global, pas un filtre — Postgres privilégiera un Seq Scan + HashAggregate et n'utilisera pas cet index. J'ai ensuite demandé à Gemini de critiquer, ce qui a confirmé le problème.


Index retenu : idx_incidents_flight_id sur la clé étrangère, car c'est le vrai goulot du JOIN de la Requête 2. À x100 en volume, c'est la différence entre un JOIN qui tient en mémoire efficacement et un qui sature. Ajout d'un index partiel idx_flights_delayed pour la Requête 1, qui ne traque que les vols ayant décollé (~10-15% de la table), une approche plus chirurgicale qu'un index plein.


Ce que j'en retiens : un LLM rationalise a posteriori — il choisit un index puis invente le use case qui le justifie, au lieu de partir des requêtes réelles. L'esprit critique humain reste indispensable sur les choix d'optimisation.





# CHATGPT_LOG.md — Journal d'utilisation de l'IA

> Outil principal utilisé : **Claude (Anthropic)** + **Gemini (Google)** pour challenger les réponses.
> Connexion MCP n8n active pour piloter les workflows directement depuis Claude.

---

## Prompt 1 — Modélisation SQL et choix d'index

**Prompt** :
> "Propose-moi un schéma Postgres optimal de 3 tables (flights, incidents, ai_insights) avec clés primaires, clés étrangères, et identifie LE meilleur index à créer avec l'explication métier."

**Ce que l'IA a bien fait** :
- Structure des 3 tables cohérente avec UUID, contraintes d'unicité pour l'idempotence, FK avec ON DELETE CASCADE.
- Bonne intuition sur le besoin d'idempotence via `ON CONFLICT`.

**Ce que j'ai corrigé** :
L'IA a proposé un index composite `(origin, destination)` comme choix principal, justifié par un besoin de filtrage sur une route spécifique. Cependant, la Requête 2 du sujet est un `GROUP BY` global sur toutes les routes — Postgres privilégie un Seq Scan + HashAggregate pour ce type d'agrégation, et n'utiliserait pas cet index.

J'ai soumis cette proposition à **Gemini** qui a confirmé la faille : l'IA avait rationalisé a posteriori un choix en inventant un use case qui n'était pas dans le sujet.

**Décision finale** : j'ai rejeté l'index route et priorisé `idx_incidents_flight_id` (clé étrangère) comme choix #1, car c'est le vrai goulot d'étranglement du JOIN de la Requête 2.

---

## Prompt 2 — Index partiel et honnêteté intellectuelle

**Prompt** :
> "Pourquoi dis-tu que seulement 10 à 15% des vols décollent ?"

**Ce que l'IA a mal fait** :
L'IA avait proposé un index partiel `WHERE actual_dep_utc IS NOT NULL` en affirmant qu'il ne couvrait que "10-15% de la table, le rendant très compact". C'est faux : dans une base historique, ~85-95% des vols ONT décollé. Le gain en compacité est quasi nul.

**Ce que j'ai appris** :
L'IA a reconnu son erreur et corrigé la justification : l'index partiel reste utile pour le tri pré-calculé (accélère le `ORDER BY delay_minutes DESC`), mais pas pour la compacité comme initialement annoncé.

**Leçon** : les LLM ont tendance à survendre leurs choix techniques. Il faut toujours vérifier les ordres de grandeur.

---

## Prompt 3 — Architecture workflow n8n

**Prompt** :
> "Décris l'enchaînement logique d'un workflow n8n. Le Load JSON appelle GET /ops/summary — est-ce cohérent ?"

**Ce que j'ai corrigé** :
L'IA avait créé un pipeline circulaire : le node "Load JSON" appelait `GET /ops/summary` (qui lit la base) puis le node suivant tentait d'upsert les mêmes données dans la base. C'est incohérent — on lirait de la base pour réécrire dans la base.

**Décision** : j'ai restructuré l'architecture en 3 workflows distincts :
1. **WF1** — Rapport matinal (Schedule → Postgres → Slack)
2. **WF2** — Formulaire simulateur (Form Trigger → POST webhook)
3. **WF3** — Pipeline incident (Webhook → Upsert Postgres → Analyse IA → Upsert Analyse Postgres → Slack)

Cette séparation est plus réaliste : le WF2 simule une plateforme externe de signalement, le WF3 traite les incidents en temps réel, et le WF1 envoie un récap chaque matin.

---

## Prompt 4 — Protection contre les injections SQL

**Prompt** :
> "Prends en compte les injections SQL, notamment les apostrophes dans les descriptions."

**Ce que l'IA a mal fait (première tentative)** :
L'IA a tenté d'utiliser des requêtes paramétrées avec `$1, $2...` mais a utilisé le mauvais nom de paramètre dans le node Postgres de n8n (`queryParameters` au lieu de `queryReplacement`). Le node affichait "No properties" et l'erreur `there is no parameter $1`.

**Ce que j'ai appris** :
Après consultation de la documentation du node Postgres n8n, le vrai nom du champ est `queryReplacement`, pas `queryParameters`.

**Résultat final** : requêtes paramétrées fonctionnelles avec `$1, $2...` et `queryReplacement` en expression tableau : `={{ [ $json.body.incident_id, $json.body.severity, ... ] }}`.

---

## Prompt 5 — Choix Node.js vs Python

**Prompt** :
> "Quels seraient les avantages et inconvénients de faire l'API en Node.js plutôt que Python ?"

**Ce que l'IA a bien fait** :
Analyse équilibrée : Node.js serait cohérent avec l'écosystème n8n (TypeScript), mais Python est le standard pour un poste Data/IA, avec un écosystème LLM plus riche et FastAPI qui génère la doc OpenAPI automatiquement.

**Ma décision** : rester sur Python, cohérent avec le profil du poste et l'écosystème IA.

---

## Décision où je n'ai PAS suivi l'IA

### Choix de l'index principal (Partie A)

L'IA (Claude) a proposé un index composite `(origin, destination)` comme choix n°1, justifié par un filtrage sur une route spécifique. J'ai challengé ce choix avec Gemini qui a confirmé que pour un `GROUP BY` global, Postgres ne l'utiliserait pas.

J'ai rejeté cette suggestion pour prioriser `idx_incidents_flight_id`, qui est le vrai goulot d'étranglement du JOIN nécessaire au calcul de la sévérité moyenne par route.

### Architecture circulaire du workflow

L'IA avait créé un seul workflow avec un Schedule Trigger qui appelait l'API `/ops/summary` puis tentait de réécrire les données en base. J'ai identifié le problème de circularité et restructuré en 3 workflows avec des responsabilités distinctes.

### Exposition directe de Postgres

Quand l'IA a suggéré de connecter n8n au Postgres via le port externe (3000) exposé sur internet, j'ai soulevé le problème de sécurité : n'importe qui pourrait tenter de se connecter à la base. J'ai préféré utiliser le Postgres interne du stack n8n (même réseau Docker, aucune exposition externe).

---

## Bilan

**L'IA est excellente pour** :
- Générer rapidement une structure de base (schéma SQL, boilerplate API, Dockerfile)
- Explorer des alternatives techniques (Node.js vs Python)
- Produire des prompts LLM structurés avec des garde-fous

**L'IA nécessite une vigilance sur** :
- Les justifications techniques qu'elle rationalise a posteriori (index, ordres de grandeur)
- Les noms exacts de paramètres dans des outils spécifiques (n8n node config)
- La cohérence architecturale globale (un pipeline qui se mord la queue)

**L'esprit critique humain reste indispensable** pour valider les choix d'optimisation, détecter les incohérences de flux, et prendre les décisions de sécurité.