-- 000 — Modèle de référence du PDF (volet 1) : un schéma par service et les tables de départ.
-- Jouée en premier sur une base Market neuve ; sans effet sur une base déjà installée (IF NOT EXISTS partout),
-- car ce modèle y avait été créé à la main avant la première migration.
-- Les migrations suivantes le complètent (001 : partitionnement, réservations, idempotence, comptes techniques…).
-- Seules données : les référentiels sans lesquels la plateforme ne démarre pas (rôles RBAC, 3 entrepôts).

-- Un schéma par service ; aucune clé étrangère entre deux schémas (liens vérifiés par le code, ADR-006).
CREATE SCHEMA IF NOT EXISTS orders;
CREATE SCHEMA IF NOT EXISTS inventory;
CREATE SCHEMA IF NOT EXISTS payments;
CREATE SCHEMA IF NOT EXISTS auth;

------------------------------------------------------------------
-- orders : clients (orders.orders et order_items sont créées par 001, partitionnées)
------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS orders.customers (
    id    serial PRIMARY KEY,
    name  text NOT NULL,
    email text UNIQUE
);

------------------------------------------------------------------
-- inventory : entrepôts et stock par (produit, entrepôt)
------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS inventory.warehouses (
    id             serial PRIMARY KEY,
    name           text    NOT NULL,
    capacity_units integer NOT NULL,
    CONSTRAINT chk_warehouses_capacity CHECK (capacity_units >= 0)
);

CREATE TABLE IF NOT EXISTS inventory.stock (
    product_id   integer NOT NULL,          -- lien applicatif vers le catalogue (MongoDB), vérifié par son API
    warehouse_id integer NOT NULL,
    quantity     integer NOT NULL DEFAULT 0,
    CONSTRAINT pk_stock PRIMARY KEY (product_id, warehouse_id),
    CONSTRAINT fk_stock_warehouse FOREIGN KEY (warehouse_id) REFERENCES inventory.warehouses(id),
    CONSTRAINT chk_stock_quantity CHECK (quantity >= 0)
);
CREATE INDEX IF NOT EXISTS idx_stock_warehouse_id ON inventory.stock (warehouse_id);

------------------------------------------------------------------
-- payments
------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS payments.payments (
    id           serial PRIMARY KEY,
    order_id     integer     NOT NULL,      -- lien applicatif vers orders (seul orders-svc crée un paiement)
    amount_cents integer     NOT NULL,
    status       text        NOT NULL DEFAULT 'pending',
    created_at   timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_payments_amount CHECK (amount_cents >= 0)
);
CREATE INDEX IF NOT EXISTS idx_payments_order_id ON payments.payments (order_id);

------------------------------------------------------------------
-- auth (bonus) : users, roles, user_roles — mots de passe hachés (bcrypt), jamais en clair
------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS auth.users (
    id            serial PRIMARY KEY,
    email         text        NOT NULL UNIQUE,
    password_hash text        NOT NULL,
    is_active     boolean     NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS auth.roles (
    id          serial PRIMARY KEY,
    name        text NOT NULL UNIQUE,
    description text
);

CREATE TABLE IF NOT EXISTS auth.user_roles (
    user_id integer NOT NULL,
    role_id integer NOT NULL,
    CONSTRAINT pk_user_roles PRIMARY KEY (user_id, role_id),
    CONSTRAINT fk_user_roles_user FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE,
    CONSTRAINT fk_user_roles_role FOREIGN KEY (role_id) REFERENCES auth.roles(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_user_roles_role_id ON auth.user_roles (role_id);

------------------------------------------------------------------
-- Référentiels (le rôle customer est ajouté par 007 ; la ville des entrepôts, colonne ajoutée par 001, par 015)
------------------------------------------------------------------
INSERT INTO auth.roles (name, description)
SELECT v.name, v.description
FROM (VALUES
    (1, 'admin',           'Responsable plateforme : tout lire et écrire, gérer les utilisateurs'),
    (2, 'catalog_manager', 'Équipe catalogue : produits et prix, lecture des stocks'),
    (3, 'analyst',         'Équipe BI / marketing : lecture seule'),
    (4, 'logistics',       'Équipe logistique : commandes en lecture, stocks et entrepôts'),
    (5, 'service_account', 'Compte technique d''un service')
) AS v(ord, name, description)
WHERE NOT EXISTS (SELECT 1 FROM auth.roles r WHERE r.name = v.name)
ORDER BY v.ord;

-- ORDER BY : mêmes numéros que la base d'origine (Tunis 1, Sfax 2, Nabeul 3), sans dépendre du plan d'exécution.
INSERT INTO inventory.warehouses (name, capacity_units)
SELECT v.name, v.capacity_units
FROM (VALUES (1, 'Tunis', 400), (2, 'Sfax', 450), (3, 'Nabeul', 220)) AS v(ord, name, capacity_units)
WHERE NOT EXISTS (SELECT 1 FROM inventory.warehouses w WHERE w.name = v.name)
ORDER BY v.ord;
