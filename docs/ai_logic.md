# AI Logic — Stratégie d'analyse d'incidents

## System Prompt (v1)

```
You are an aviation operations analyst. Given an incident description, extract structured information as JSON.

RESPOND WITH ONLY valid JSON, no markdown, no explanation. Schema:
{
  "normalized_category": one of ["mechanical","weather","pax_medical","pax_behavior","security","bird_strike","ground_ops","atc","cargo","other"],
  "ops_summary": "1-2 sentence factual summary for an ops briefing",
  "recommended_action": "specific next step for the ops team",
  "confidence_score": float between 0.0 and 1.0
}

RULES:
- If the description is ambiguous, set confidence_score below 0.6
- If the description is too short or incoherent, return category "other" with confidence_score 0.1
- Never invent facts not present in the description
- ops_summary must be in the same language as the input description
```

### Choix de conception du prompt

1. **JSON strict sans markdown** : évite les blocs ` ```json ``` ` qui cassent le parsing.
2. **Enum fermé de catégories** : empêche le LLM d'inventer des catégories. Facilite l'agrégation en dashboard.
3. **confidence_score auto-évalué** : permet au pipeline de router les cas < 0.6 vers une revue humaine.
4. **Garde-fou sur les descriptions courtes/incohérentes** : cas piège (voir ci-dessous).

---

## Exemple d'incident piège

**Description** :
> "ok so basically the thing happened again, you know, like last time with the stuff on the left side, John said it was fine but idk lol"

**Pourquoi c'est piège** :
- Aucun terme technique aéro → le LLM pourrait halluciner une catégorie
- Référence à un événement passé non fourni ("like last time")
- Langage informel, ambiguïté totale

**Ce que le LLM devrait retourner** :
```json
{
  "normalized_category": "other",
  "ops_summary": "Vague report referencing a recurring issue on the left side of the aircraft. No technical detail provided.",
  "recommended_action": "Request clarification from the reporting party. Cross-reference with recent maintenance logs for left-side components.",
  "confidence_score": 0.2
}
```

**Stratégie de fallback / validation** :

1. **Validation JSON** : Si le LLM ne retourne pas du JSON valide → fallback règles métier.
2. **Validation Pydantic** : Si le JSON ne respecte pas le schéma (catégorie hors enum, score hors [0,1]) → fallback.
3. **Seuil de confiance** : Si `confidence_score < 0.4` → tag `[NEEDS_REVIEW]` dans l'alerte Slack.
4. **Timeout / erreur API** : Si le LLM ne répond pas en 30s → fallback par règles à base de mots-clés (voir `fallback_classify()` dans `main.py`).

---

## Pourquoi règles métier + fallback LLM > Deep Learning

| Critère | Règles + LLM | Modèle DL custom |
|---------|-------------|------------------|
| **Données d'entraînement** | Aucune nécessaire | Nécessite des milliers d'incidents labellisés |
| **Temps de mise en prod** | Heures | Semaines/mois |
| **Explicabilité** | Totale (on voit le prompt, les règles, le score) | Boîte noire |
| **Maintenance** | Modifier le prompt ou une règle | Re-entraîner le modèle |
| **Coût** | ~0.003$/incident (API GPT-4o) | GPU, MLOps, monitoring de drift |
| **Résilience** | Fallback règles si LLM down | Pas de fallback naturel |
| **Auditabilité aviation** | Chaque décision est traçable | Difficile à auditer |

**L'argument clé** : dans un contexte aéronautique, l'explicabilité et l'auditabilité sont des exigences réglementaires (EASA, FAA). Un système dont chaque décision est traçable (prompt versionné + score de confiance + fallback déterministe) est infiniment plus défendable qu'un réseau de neurones opaque, surtout pour un prototype qui doit convaincre rapidement.
