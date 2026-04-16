-- ============================================================================
-- QUERIES.SQL — Requêtes opérationnelles pour le dashboard ops
-- ============================================================================


-- ============================================================================
-- REQUÊTE 1 : Vols avec un retard au départ supérieur à 30 minutes
-- ============================================================================
-- Logique métier : un vol est "en retard" si actual_departure est renseigné
-- ET dépasse scheduled_departure de plus de 30 min.
-- On calcule le delta en minutes pour l'affichage dashboard.
--
-- Note : EXTRACT(EPOCH FROM interval) / 60 donne un résultat précis en
-- minutes décimales. On arrondit à l'entier pour la lisibilité ops.
-- ============================================================================

SELECT
    f.flight_number,
    f.origin,
    f.destination,
    f.scheduled_departure,
    f.actual_departure,
    ROUND(
        EXTRACT(EPOCH FROM (f.actual_departure - f.scheduled_departure)) / 60
    )::INT AS delay_minutes
FROM flights f
WHERE f.actual_departure IS NOT NULL
  AND f.actual_departure > f.scheduled_departure + INTERVAL '30 minutes'
ORDER BY delay_minutes DESC;


-- ============================================================================
-- REQUÊTE 2 : Nombre d'incidents par route avec sévérité moyenne
-- ============================================================================
-- Logique métier : une "route" = couple (origin, destination).
-- On agrège tous les incidents liés aux vols de chaque route.
-- avg_severity permet de prioriser les routes les plus problématiques.
--
-- Le ROUND(..., 1) donne un chiffre exploitable en briefing (ex: 3.2/5).
-- On trie par nombre d'incidents DESC pour faire remonter les routes chaudes.
-- ============================================================================

SELECT
    f.origin,
    f.destination,
    COUNT(i.id)                       AS incident_count,
    ROUND(AVG(i.severity), 1)         AS avg_severity
FROM flights f
INNER JOIN incidents i ON i.flight_id = f.id
GROUP BY f.origin, f.destination
ORDER BY incident_count DESC, avg_severity DESC;
