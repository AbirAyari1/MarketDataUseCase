import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable, map } from 'rxjs';
import {
  AlertsResponse,
  BatchEngineState,
  BatchRun,
  Category,
  CustomerProfile,
  HourPoint,
  Order,
  OrderStatus,
  OrderSummary,
  Page,
  PlatformKpis,
  Product,
  RecommendationList,
  ServiceHealth,
  StockLine,
  Summary,
  WarehouseFill,
} from './models';

/** Toutes les données viennent de la gateway (/api/v1/...) : jamais de chiffre écrit à la main. */
@Injectable({ providedIn: 'root' })
export class ApiService {
  private readonly http = inject(HttpClient);

  // ---------------------------------------------------------------- tableau de bord
  summary(): Observable<Summary> {
    return this.http.get<Summary>('/api/v1/dashboard/summary');
  }
  ordersPerHour(): Observable<HourPoint[]> {
    return this.http.get<HourPoint[]>('/api/v1/dashboard/orders-per-hour');
  }
  lowStock(): Observable<StockLine[]> {
    return this.http.get<StockLine[]>('/api/v1/dashboard/low-stock');
  }
  alerts(limit = 20, type?: string): Observable<AlertsResponse> {
    let params = new HttpParams().set('limit', limit);
    if (type) params = params.set('type', type);
    return this.http.get<AlertsResponse>('/api/v1/alerts', { params });
  }
  acknowledge(alertId: string): Observable<unknown> {
    return this.http.post(`/api/v1/alerts/${encodeURIComponent(alertId)}/ack`, {});
  }

  // ---------------------------------------------------------------- commandes (REST)
  orders(status: OrderStatus | null, limit: number, offset: number): Observable<Page<OrderSummary>> {
    let params = new HttpParams().set('limit', limit).set('offset', offset);
    if (status) params = params.set('status', status);
    return this.http.get<Page<OrderSummary>>('/api/v1/orders', { params });
  }
  order(id: number): Observable<Order> {
    return this.http.get<Order>(`/api/v1/orders/${id}`);
  }
  /** Commande d'un client : son identité vient du jeton (pas de customer_id envoyé). */
  /** Le numéro de carte part une seule fois vers le service Commandes, qui le transmet au Paiement : jamais gardé. */
  createOrder(items: { product_id: number; quantity: number }[], idempotencyKey: string, cardNumber: string): Observable<Order> {
    return this.http.post<Order>('/api/v1/orders', { items, card_number: cardNumber }, { headers: { 'Idempotency-Key': idempotencyKey } });
  }
  myProfile(): Observable<CustomerProfile> {
    return this.http.get<CustomerProfile>('/api/v1/customers/me');
  }
  saveProfile(profile: CustomerProfile): Observable<CustomerProfile> {
    return this.http.put<CustomerProfile>('/api/v1/customers/me', profile);
  }
  advanceOrder(id: number, status: 'preparing' | 'shipped' | 'delivered'): Observable<Order> {
    return this.http.patch<Order>(`/api/v1/orders/${id}/status`, { status });
  }

  // ---------------------------------------------------------------- logistique
  warehouses(): Observable<{ items: WarehouseFill[]; threshold_pct: number; source: string }> {
    return this.http.get<{ items: WarehouseFill[]; threshold_pct: number; source: string }>('/api/v1/logistics/warehouses');
  }
  /** Entrepôts déduits des lignes de stock (GET /v1/stock, autorisé à l'équipe catalogue). */
  stockWarehouses(): Observable<{ id: number; name: string }[]> {
    return this.http.get<StockLine[]>('/api/v1/stock').pipe(
      map((lines) => [...new Map(lines.map((l) => [l.warehouse_id, { id: l.warehouse_id, name: l.warehouse_name }])).values()].sort((a, b) => a.id - b.id)),
    );
  }
  /** Stock d'un produit, entrepôt par entrepôt (GET /v1/stock/{id}). */
  productStock(productId: number): Observable<{ product_id: number; available: number; reserved: number; lines: StockLine[] }> {
    return this.http.get<{ product_id: number; available: number; reserved: number; lines: StockLine[] }>(`/api/v1/stock/${productId}`);
  }
  /** Corrige la quantité d'une ligne existante (admin, logistique) : jamais sous le réservé, capacité vérifiée. */
  setInventory(productId: number, warehouseId: number, quantity: number): Observable<StockLine> {
    return this.http.put<StockLine>(`/api/v1/inventory/${productId}`, { warehouse_id: warehouseId, quantity });
  }
  /** Place le produit dans un nouvel entrepôt (admin) : POST /v1/stock. */
  addStock(productId: number, warehouseId: number, quantity: number): Observable<StockLine> {
    return this.http.post<StockLine>('/api/v1/stock', { product_id: productId, warehouse_id: warehouseId, quantity });
  }

  // ---------------------------------------------------------------- observabilité
  platformHealth(): Observable<ServiceHealth[]> {
    return this.http.get<ServiceHealth[]>('/api/v1/platform/health');
  }
  platformKpis(): Observable<PlatformKpis> {
    return this.http.get<PlatformKpis>('/api/v1/platform/kpis');
  }

  // ---------------------------------------------------------------- moteur batch (admin, analyste ; lancement : admin)

  batchJobs(): Observable<BatchEngineState> {
    return this.http.get<BatchEngineState>('/api/v1/batch/jobs');
  }

  batchRuns(limit = 15): Observable<BatchRun[]> {
    return this.http.get<BatchRun[]>('/api/v1/batch/runs', { params: new HttpParams().set('limit', limit) });
  }

  runBatchJob(jobId: string): Observable<{ job_id: string; state: string }> {
    return this.http.post<{ job_id: string; state: string }>(`/api/v1/batch/jobs/${encodeURIComponent(jobId)}/run`, {});
  }

  batchRunLog(runId: number): Observable<{ run_id: number; job_id: string; status: string; lines: string[] }> {
    return this.http.get<{ run_id: number; job_id: string; status: string; lines: string[] }>(`/api/v1/batch/runs/${runId}/log`);
  }

  // ---------------------------------------------------------------- recommandations (graphe Neo4j)
  /** Public : produits souvent achetés avec celui-ci (identifiants et scores ; les fiches viennent du catalogue). */
  boughtTogether(productId: number, limit = 4): Observable<RecommendationList> {
    return this.http.get<RecommendationList>(`/api/v1/recommendations/products/${productId}`, { params: new HttpParams().set('limit', limit) });
  }

  // ---------------------------------------------------------------- catalogue (GraphQL)
  private graphql<T>(query: string, variables: Record<string, unknown> = {}): Observable<T> {
    return this.http.post<{ data: T; errors?: { message: string; extensions?: { code?: string } }[] }>('/api/v1/graphql', { query, variables }).pipe(
      map((r) => {
        if (r.errors?.length) throw { error: { code: r.errors[0].extensions?.code ?? 'GRAPHQL_ERROR', message: r.errors[0].message } };
        return r.data;
      }),
    );
  }

  /** L'écran ne demande que les champs qu'il affiche (intérêt de GraphQL). */
  products(filter: { category?: string | null; search?: string | null; status?: 'ACTIVE' | 'INACTIVE' | null }, withStock: boolean): Observable<Page<Product>> {
    const stock = withStock ? 'availableStock' : '';
    return this.graphql<{ products: Page<Product> }>(
      `query Products($filter: ProductFilter) {
        products(filter: $filter, limit: 100) { total items { productId name category priceCents currency status region tags description attributes imageUrl ${stock} } }
      }`,
      { filter },
    ).pipe(map((d) => d.products));
  }
  /** Fiche produit : un seul produit, avec son stock disponible (résolu par l'API Stock). */
  product(productId: number): Observable<Product | null> {
    return this.graphql<{ product: Product | null }>(
      `query Product($id: Int!) {
        product(productId: $id) { productId name category priceCents currency status region description attributes imageUrl availableStock }
      }`,
      { id: productId },
    ).pipe(map((d) => d.product));
  }
  /** Page « Crédits photos » : auteur et licence de chaque photo (obligatoire pour les licences CC BY / BY-SA). */
  photoCredits(): Observable<Product[]> {
    return this.graphql<{ products: Page<Product> }>(
      '{ products(filter: {status: ACTIVE}, limit: 100) { items { productId name imageUrl imageCredit { author license source } } } }',
    ).pipe(map((d) => d.products.items.filter((p) => p.imageCredit)));
  }
  categories(): Observable<Category[]> {
    return this.graphql<{ categories: Category[] }>('{ categories { name productCount } }').pipe(map((d) => d.categories));
  }
  createProduct(input: Record<string, unknown>): Observable<Product> {
    return this.graphql<{ createProduct: Product }>(
      'mutation Create($input: ProductCreateInput!) { createProduct(input: $input) { productId name } }',
      { input },
    ).pipe(map((d) => d.createProduct));
  }
  updateProduct(productId: number, input: Record<string, unknown>): Observable<Product> {
    return this.graphql<{ updateProduct: Product }>(
      'mutation Update($id: Int!, $input: ProductUpdateInput!) { updateProduct(productId: $id, input: $input) { productId name priceCents } }',
      { id: productId, input },
    ).pipe(map((d) => d.updateProduct));
  }
  archiveProduct(productId: number): Observable<Product> {
    return this.graphql<{ archiveProduct: Product }>('mutation Archive($id: Int!) { archiveProduct(productId: $id) { productId status } }', {
      id: productId,
    }).pipe(map((d) => d.archiveProduct));
  }
  /** Photo choisie sur l'ordinateur (JPEG déjà réduit par l'interface) → S3, via le service Catalogue. */
  uploadPhoto(productId: number, photo: Blob): Observable<{ product_id: number; image_url: string }> {
    return this.http.put<{ product_id: number; image_url: string }>(`/api/v1/media/products/${productId}.jpg`, photo, {
      headers: { 'Content-Type': 'image/jpeg' },
    });
  }
  restoreProduct(productId: number): Observable<Product> {
    return this.graphql<{ restoreProduct: Product }>('mutation Restore($id: Int!) { restoreProduct(productId: $id) { productId status } }', {
      id: productId,
    }).pipe(map((d) => d.restoreProduct));
  }
  /** Supprime un produit jamais commandé ; déjà commandé, il est seulement archivé (outcome ARCHIVED). */
  deleteProduct(productId: number): Observable<{ productId: number; outcome: 'DELETED' | 'ARCHIVED'; message: string }> {
    return this.graphql<{ deleteProduct: { productId: number; outcome: 'DELETED' | 'ARCHIVED'; message: string } }>(
      'mutation Delete($id: Int!) { deleteProduct(productId: $id) { productId outcome message } }',
      { id: productId },
    ).pipe(map((d) => d.deleteProduct));
  }
}
