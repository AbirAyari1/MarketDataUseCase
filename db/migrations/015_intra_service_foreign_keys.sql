-- 015 — Deux clés étrangères qui manquaient À L'INTÉRIEUR d'un même service (flèches pleines du modèle).
-- Entre deux services : jamais de clé étrangère (liens vérifiés par le code, ADR-006). Dans un même schéma, la base
-- doit garantir le lien elle-même. Vérifié avant ajout : 0 ligne orpheline dans les deux tables.

-- Une réservation porte sur une ligne de stock existante (même produit, même entrepôt).
ALTER TABLE inventory.reservations
    ADD CONSTRAINT fk_reservations_stock
    FOREIGN KEY (product_id, warehouse_id) REFERENCES inventory.stock (product_id, warehouse_id);

-- Une clé d'idempotence désigne une commande existante. La clé de partition (created_at) fait partie de la clé
-- primaire de orders.orders : la clé étrangère porte donc sur (order_id, order_created_at).
ALTER TABLE orders.idempotency_keys
    ADD CONSTRAINT fk_idempotency_keys_order
    FOREIGN KEY (order_id, order_created_at) REFERENCES orders.orders (id, created_at) ON DELETE CASCADE;

-- Limite connue : orders.saga_compensations(order_id) ne stocke pas la date de la commande, et la clé primaire
-- d'une table partitionnée inclut la clé de partition : pas de clé étrangère possible. Couvert par le job de
-- réconciliation et par le contrôle de cohérence de nuit.

-- Base neuve : la colonne city (ajoutée par 001) des 3 entrepôts de référence créés par 000. Sans effet ailleurs.
UPDATE inventory.warehouses SET city = name WHERE city IS NULL AND name IN ('Tunis', 'Sfax', 'Nabeul');
