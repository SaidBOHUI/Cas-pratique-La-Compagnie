-- ============================================================================
-- SEED.SQL — Données de test réalistes pour le prototype
-- ============================================================================
-- À exécuter APRÈS schema.sql. Utilise des UUID fixes pour pouvoir
-- référencer les vols dans les incidents de manière déterministe.
-- ============================================================================

-- Vols
INSERT INTO flights (id, flight_number, scheduled_departure, origin, destination, status, actual_departure, actual_arrival)
VALUES
    ('a1000000-0000-0000-0000-000000000001', 'AF1234', '2025-04-15 08:00:00+00', 'CDG', 'JFK', 'arrived',   '2025-04-15 08:47:00+00', '2025-04-15 17:20:00+00'),
    ('a1000000-0000-0000-0000-000000000002', 'AF990',  '2025-04-15 10:30:00+00', 'CDG', 'NRT', 'arrived',   '2025-04-15 10:32:00+00', '2025-04-16 05:10:00+00'),
    ('a1000000-0000-0000-0000-000000000003', 'LH456',  '2025-04-15 14:00:00+00', 'FRA', 'CDG', 'arrived',   '2025-04-15 14:55:00+00', '2025-04-15 16:10:00+00'),
    ('a1000000-0000-0000-0000-000000000004', 'BA789',  '2025-04-16 06:00:00+00', 'LHR', 'CDG', 'scheduled', NULL, NULL),
    ('a1000000-0000-0000-0000-000000000005', 'AF1234', '2025-04-16 08:00:00+00', 'CDG', 'JFK', 'boarding',  NULL, NULL)
ON CONFLICT (flight_number, scheduled_departure) DO NOTHING;

-- Incidents
INSERT INTO incidents (id, flight_id, incident_ref, severity, category, description, occurred_at)
VALUES
    ('b2000000-0000-0000-0000-000000000001', 'a1000000-0000-0000-0000-000000000001', 'INC-2025-04-00101', 3, 'mechanical',
     'Hydraulic pressure warning on left main gear during pushback. Maintenance team dispatched. Delay of 47 minutes before clearance.',
     '2025-04-15 08:05:00+00'),

    ('b2000000-0000-0000-0000-000000000002', 'a1000000-0000-0000-0000-000000000001', 'INC-2025-04-00102', 2, 'pax',
     'Passenger in seat 14C experienced medical distress (suspected allergic reaction). Cabin crew administered first aid. No diversion required.',
     '2025-04-15 12:30:00+00'),

    ('b2000000-0000-0000-0000-000000000003', 'a1000000-0000-0000-0000-000000000003', 'INC-2025-04-00103', 4, 'weather',
     'Severe turbulence encounter at FL350 over the Alps. Three cabin crew minor injuries reported. Flight diverted to lower altitude.',
     '2025-04-15 15:10:00+00'),

    ('b2000000-0000-0000-0000-000000000004', 'a1000000-0000-0000-0000-000000000002', 'INC-2025-04-00104', 1, 'security',
     'Unattended bag found in galley area during pre-departure checks. Bag belonged to crew member. Resolved without delay.',
     '2025-04-15 10:15:00+00')
ON CONFLICT (incident_ref) DO NOTHING;
