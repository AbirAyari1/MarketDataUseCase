// Types alignés sur les contrats (contracts/openapi/*.yaml, contracts/graphql/catalog.graphql)

export type Role = 'admin' | 'catalog_manager' | 'analyst' | 'logistics' | 'service_account' | 'customer';

/** Rôles de l'équipe interne (tout sauf le client de la boutique). */
export const STAFF_ROLES: Role[] = ['admin', 'catalog_manager', 'analyst', 'logistics', 'service_account'];
export type OrderStatus = 'pending' | 'paid' | 'payment_failed' | 'preparing' | 'shipped' | 'delivered' | 'cancelled';

export interface TokenPair {
  access_token: string;
  refresh_token: string | null;
  token_type: 'Bearer';
  expires_in: number;
}

export interface CurrentUser {
  id: number;
  email: string;
  roles: Role[];
}

export interface CustomerProfile {
  id?: number;
  name: string;
  city: string | null;
  country: string;
}

export interface Summary {
  date: string;
  orders: number;
  orders_paid: number;
  orders_failed: number;
  revenue_cents: number;
  average_basket_cents: number;
  payment_failure_rate: number;
  stockout_rate: number;
  currency: string;
  source: string;
  last_update: string | null;
  /** Même période (minuit → même heure) hier, ou le dernier jour d'activité ; null sans historique. */
  compare: SummaryBaseline | null;
}

export interface SummaryBaseline {
  date: string;
  is_yesterday: boolean;
  until: string;
  orders: number;
  orders_paid: number;
  orders_failed: number;
  revenue_cents: number;
  average_basket_cents: number;
  payment_failure_rate: number;
}

export interface HourPoint {
  hour: number;
  orders: number;
  paid: number;
  failed: number;
  revenue_cents: number;
}

export interface StockLine {
  product_id: number;
  product_name?: string | null;
  warehouse_id: number;
  warehouse_name: string;
  quantity: number;
  reserved: number;
  available: number;
  low_threshold: number;
  /** Dernier mouvement de la ligne (quantité ou réservation). */
  updated_at: string;
}

export type AlertType = 'low_stock' | 'payment_failure' | 'payment_failure_spike' | 'fraud_suspected' | 'order_spike' | 'abandoned_cart' | 'warehouse_saturation';

export interface Alert {
  alert_id: string;
  alert_type: AlertType;
  severity: 'info' | 'warning' | 'critical';
  title: string;
  details: Record<string, unknown>;
  event_time: string;
  detected_at: string;
  acknowledged: boolean;
  detection_delay_s: number;
  /** Nom lu dans le Catalogue quand l'alerte porte sur un produit. */
  product_name?: string | null;
}

export interface AlertsResponse {
  items: Alert[];
  today_by_type: Partial<Record<AlertType, number>>;
}

export interface OrderSummary {
  id: number;
  reference: string;
  customer_id: number;
  customer_name: string;
  status: OrderStatus;
  total_cents: number;
  currency: string;
  created_at: string;
}

export interface OrderItem {
  product_id: number;
  product_name: string | null;
  quantity: number;
  unit_price_cents: number;
}

export interface Order extends OrderSummary {
  items: OrderItem[];
  failure_reason: string | null;
}

export interface Page<T> {
  items: T[];
  total: number;
}

export interface Product {
  productId: number;
  name: string;
  category: string;
  priceCents: number;
  currency: 'TND' | 'EUR';
  status: 'ACTIVE' | 'INACTIVE';
  region: string | null;
  tags: string[];
  description: string | null;
  attributes: Record<string, unknown> | null;
  imageUrl?: string | null;
  /** Crédit exigé par la licence de la photo (CC BY, CC BY-SA). */
  imageCredit?: { author: string; license: string; source: string } | null;
  availableStock?: number | null;
}

/** Service Recommandations (graphe Neo4j) : produits souvent achetés avec un autre. */
export interface Recommendation {
  product_id: number;
  /** Similarité cosinus pondérée par l'ancienneté des achats (0 à 1). */
  score: number;
  orders_together: number;
}

export interface RecommendationList {
  product_id: number;
  items: Recommendation[];
  algorithm: string;
  half_life_days: number;
  min_orders_together: number;
}

/** Moteur batch : jobs planifiés et historique de leurs exécutions. */
export type BatchRunStatus = 'running' | 'succeeded' | 'failed' | 'timeout' | 'skipped';

export interface BatchRun {
  id: number;
  job_id: string;
  /** schedule, catchup, retry, after:<job> ou manual:<user_id> */
  trigger: string;
  attempt: number;
  status: BatchRunStatus;
  started_at: string;
  finished_at: string | null;
  duration_s: number | null;
  message: string | null;
}

export interface BatchJob {
  id: string;
  description: string;
  schedule: string;
  after: string | null;
  spark: boolean;
  retries: number;
  timeout_min: number;
  state: 'idle' | 'queued' | 'running' | 'retry_scheduled';
  next_run_at: string | null;
  last_success_at: string | null;
  last_run: BatchRun | null;
}

export interface BatchEngineState {
  jobs: BatchJob[];
  running: string | null;
  queued: string[];
  free_memory_mb: number;
}

export interface Category {
  name: string;
  productCount: number;
}

export interface WarehouseFill {
  id: number;
  name: string;
  capacity_units: number;
  used_units: number;
  reserved_units: number;
  stock_lines: number;
  low_stock_lines: number;
  fill_rate: number;
  status: 'normal' | 'near_saturation';
  last_event: string;
}

export interface PlatformKpis {
  available: boolean;
  api_latency_p95_ms: number | null;
  slowest_service: { service: string; latency_p95_ms: number } | null;
  api_error_rate_pct: number | null;
  api_requests_per_second: number | null;
  kafka_messages_per_second: number | null;
  kafka_by_topic: Record<string, number>;
  kafka_lag: number | null;
  objectives: { latency_p95_ms: number; error_rate_pct: number; kafka_lag: number };
  window: string;
}

export interface ServiceHealth {
  service: string;
  status: 'ok' | 'degraded';
  latency_ms?: number;
  freshness_s?: number | null;
  kafka_lag?: number | null;
}

export interface ApiError {
  code: string;
  message: string;
  trace_id?: string;
}
