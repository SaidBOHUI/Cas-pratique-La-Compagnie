Index rejeté : Claude m'a initialement proposé un index composite (origin, destination) comme choix n°1, justifié par un besoin de filtrage sur une route spécifique. J'ai challengé ce choix car la Requête 2 du sujet est un GROUP BY global, pas un filtre — Postgres privilégiera un Seq Scan + HashAggregate et n'utilisera pas cet index. J'ai ensuite demandé à Gemini de critiquer, ce qui a confirmé le problème.


Index retenu : idx_incidents_flight_id sur la clé étrangère, car c'est le vrai goulot du JOIN de la Requête 2. À x100 en volume, c'est la différence entre un JOIN qui tient en mémoire efficacement et un qui sature. Ajout d'un index partiel idx_flights_delayed pour la Requête 1, qui ne traque que les vols ayant décollé (~10-15% de la table), une approche plus chirurgicale qu'un index plein.


Ce que j'en retiens : un LLM rationalise a posteriori — il choisit un index puis invente le use case qui le justifie, au lieu de partir des requêtes réelles. L'esprit critique humain reste indispensable sur les choix d'optimisation.

