import { KeyValuePipe } from '@angular/common';
import { Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { ApiService } from '../../core/api.service';
import { AuthService } from '../../core/auth.service';
import { CartService } from '../../core/cart.service';
import { Category, Product } from '../../core/models';
import { TrackingService } from '../../core/tracking.service';
import { MoneyPipe, attributeLabel, attributeValue, errorMessage } from '../../shared/format';
import { ProductEditor } from './product-editor';

@Component({
  selector: 'app-catalog',
  imports: [FormsModule, MoneyPipe, KeyValuePipe, RouterLink, ProductEditor],
  template: `
    <section class="page">
      @if (!auth.isStaff()) {
        <header class="hero">
          <div class="hero-text">
            <span class="eyebrow">La boutique</span>
            <h1 class="hero-title">Des pièces <em>façonnées à la main</em>, choisies atelier par atelier</h1>
            <p class="secondary">Poterie, kilims, cuir, bois d'olivier, argent, épicerie fine.
              Parcourez librement : un compte n'est demandé qu'au moment de commander.</p>
          </div>
          <div class="hero-arches" aria-hidden="true">
            @for (p of featured(); track p.productId) {
              <figure class="arch-frame"><img [src]="p.imageUrl" alt="" /></figure>
            }
          </div>
        </header>
      } @else {
        <div class="page-head">
          <div><h1>Catalogue</h1><p>API GraphQL /v1/graphql — MongoDB, collection catalog (attributs propres à chaque produit)</p></div>
          @if (canEdit()) { <button class="btn primary" type="button" (click)="open(null)">+ Nouveau produit</button> }
        </div>
      }

      <div class="filters card">
        <div class="chips" role="group" aria-label="Catégories">
          <button type="button" class="chip" [class.on]="category === null" (click)="pickCategory(null)">Tout <span class="num">{{ allCount() }}</span></button>
          @for (c of categories(); track c.name) {
            <button type="button" class="chip" [class.on]="category === c.name" (click)="pickCategory(c.name)">{{ c.name }} <span class="num">{{ c.productCount }}</span></button>
          }
        </div>
        <div class="toolbar">
          <label class="field search">Recherche <input type="search" [(ngModel)]="search" (keyup.enter)="load()" placeholder="poterie, kilim, olivier…" /></label>
          <label class="check"><input type="checkbox" [(ngModel)]="withStock" (ngModelChange)="load()" /> Afficher le stock</label>
        </div>
      </div>

      @if (error()) { <div class="error-box" role="alert">{{ error() }}</div> }
      @if (justAdded(); as name) {
        <div class="toast" role="status">
          <span>« {{ name }} » ajouté au panier</span>
          <a class="btn primary" routerLink="/panier">Voir le panier ({{ cart.count() }})</a>
          <button class="close" type="button" (click)="justAdded.set(null)" aria-label="Fermer">×</button>
        </div>
      }
      @if (notice(); as msg) {
        <div class="toast" role="status"><span>{{ msg }}</span>
          <button class="close" type="button" (click)="notice.set(null)" aria-label="Fermer">×</button></div>
      }

      @if (editing(); as e) {
        <app-product-editor [product]="e.product" [categories]="categories()" [warehouses]="warehouses()" [known]="products()"
          [canEdit]="canEdit()" [canStock]="canStock()" [isAdmin]="auth.hasAny('admin')"
          (closed)="editing.set(null)" (done)="afterEdit($event)" />
      }

      <div class="layout">
        <div class="products">
          @for (p of products(); track p.productId) {
            <article class="product" [class.inactive]="p.status === 'INACTIVE'">
              <a class="visual" [routerLink]="['/catalog', p.productId]" [attr.aria-label]="'Voir ' + p.name">
                @if (p.imageUrl) {
                  <img [src]="p.imageUrl" [alt]="p.name" loading="lazy" />
                } @else {
                  <div class="placeholder" role="img" [attr.aria-label]="'Photo à venir : ' + p.name"><span>Photo à venir</span></div>
                }
                @if (p.region) { <span class="origin">{{ p.region }}</span> }
              </a>
              <div class="body">
                <span class="eyebrow">{{ p.category }}</span>
                <h2><a class="pname" [routerLink]="['/catalog', p.productId]">{{ p.name }}</a></h2>
                @if (p.attributes) {
                  <dl class="attrs">
                    @for (a of p.attributes | keyvalue; track a.key) { <dt>{{ label(a.key) }}</dt><dd>{{ show(a.value) }}</dd> }
                  </dl>
                }
              </div>
              <div class="foot">
                <span class="price num">{{ p.priceCents | money: p.currency }}</span>
                @if (withStock) {
                  <span class="pill" [class.critical]="p.availableStock != null && p.availableStock <= 0" [class.good]="(p.availableStock ?? 0) > 3" [class.warning]="(p.availableStock ?? 0) > 0 && (p.availableStock ?? 0) <= 3"
                    [title]="p.availableStock == null ? 'Service Stock injoignable : stock inconnu pour le moment' : ''">
                    {{ p.availableStock == null ? 'stock inconnu' : p.availableStock + ' en stock' }}</span>
                }
                @if (p.status === 'INACTIVE') { <span class="pill neutral">Archivé</span> }
                <span class="actions">
                  @if (!auth.isStaff() && p.status === 'ACTIVE') {
                    <button class="btn gold" type="button" (click)="addToCart(p)" [attr.aria-label]="'Ajouter ' + p.name + ' au panier'">Ajouter</button>
                  }
                  @if (canEdit() || canStock()) {
                    <button class="btn" type="button" (click)="open(p)" [attr.aria-label]="'Gérer ' + p.name">Gérer</button>
                  }
                </span>
              </div>
            </article>
          } @empty { <p class="empty">Aucun produit</p> }
        </div>

      </div>
      <p class="muted small">{{ total() }} produit(s) — requête GraphQL : seuls les champs affichés sont demandés{{ withStock ? ', dont availableStock (résolu par l’API Stock)' : '' }}.</p>
    </section>
  `,
  styles: `
    .hero { display: grid; grid-template-columns: minmax(0, 1.1fr) minmax(0, 1fr); gap: 48px; align-items: center; padding: 20px 0 12px; }
    .hero-title { font-size: clamp(32px, 4vw, 50px); line-height: 1.06; margin: 12px 0 16px; font-weight: 500; }
    .hero-title em { color: var(--gold); }
    .hero-text p { max-width: 50ch; margin: 0; font-size: 15px; }
    .hero-arches { display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; align-items: end; }
    .arch-frame { margin: 0; aspect-ratio: 3 / 4.4; border-radius: 999px 999px 0 0; overflow: hidden; outline: 1px solid var(--gold-soft); outline-offset: 5px; background: var(--surface-2); }
    .arch-frame:nth-child(2) { aspect-ratio: 3 / 5; }
    .arch-frame img { width: 100%; height: 100%; object-fit: cover; display: block; }
    @media (max-width: 860px) { .hero { grid-template-columns: 1fr; gap: 24px; } }

    .filters { display: grid; gap: 14px; padding: 16px 18px; }
    .chips { display: flex; flex-wrap: wrap; gap: 4px 18px; }
    .chip { appearance: none; border: 0; border-bottom: 1px solid transparent; background: none; color: var(--text-secondary); padding: 4px 0; font: inherit; font-size: 12px; font-weight: 600; letter-spacing: 0.12em; text-transform: uppercase; cursor: pointer; }
    .chip span { color: var(--text-muted); font-weight: 400; letter-spacing: 0; margin-left: 3px; }
    .chip:hover { color: var(--text-primary); }
    .chip.on { color: var(--text-primary); border-bottom-color: var(--gold); }
    .search { flex: 1; min-width: 220px; }
    .search input { width: 100%; }
    .check { display: flex; align-items: center; gap: 6px; font-size: 13px; color: var(--text-secondary); padding-bottom: 8px; }

    .layout { display: grid; gap: 28px; align-items: start; }
    .products { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 250px), 1fr)); gap: 36px 24px; }
    .product { display: flex; flex-direction: column; }
    .product.inactive { opacity: 0.55; }
    .pname { color: inherit; text-decoration: none; }
    .pname:hover { text-decoration: underline; }
    .visual { display: block; position: relative; aspect-ratio: 4 / 5; overflow: hidden; background: var(--surface-2); }
    .visual img { width: 100%; height: 100%; object-fit: cover; display: block; transition: transform 0.6s ease; }
    .product:hover .visual img { transform: scale(1.04); }
    .placeholder { width: 100%; height: 100%; display: grid; place-items: center; background: var(--ink-deep) var(--lattice); background-size: 56px 56px; }
    .placeholder span { font-family: var(--font-display); font-style: italic; color: var(--gold-soft); font-size: 14px; padding: 4px 12px; background: var(--ink-deep); }
    .origin { position: absolute; left: 12px; top: 12px; background: color-mix(in srgb, var(--page) 92%, transparent); color: var(--ink); font-size: 10px; font-weight: 600; letter-spacing: 0.18em; text-transform: uppercase; padding: 4px 9px; }
    .credit { display: block; margin-top: 5px; font-size: 10px; color: var(--text-muted); text-decoration: none; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .credit:hover { color: var(--text-secondary); text-decoration: underline; }
    .body { display: grid; gap: 6px; padding: 10px 0 8px; }
    .body h2 { font-size: 20px; font-weight: 500; }
    .attrs { display: grid; grid-template-columns: auto 1fr; gap: 2px 10px; margin: 2px 0 0; font-size: 12px; }
    .attrs dt { color: var(--text-muted); }
    .attrs dd { margin: 0; overflow-wrap: anywhere; color: var(--text-secondary); }
    .foot { margin-top: auto; display: flex; gap: 8px; align-items: center; flex-wrap: wrap; padding-top: 12px; border-top: 1px solid color-mix(in srgb, var(--gold) 40%, transparent); }
    .price { font-family: var(--font-display); font-size: 20px; }
    .actions { margin-left: auto; display: flex; flex-wrap: wrap; gap: 6px; }

    .small { font-size: 12px; margin: 0; }

    .toast { position: fixed; z-index: 20; right: 24px; bottom: 24px; display: flex; align-items: center; gap: 14px; padding: 12px 14px 12px 18px;
      background: var(--ink-deep); color: #f3ead6; box-shadow: 0 18px 40px -20px rgba(0, 0, 0, 0.6); border-top: 2px solid var(--gold); max-width: calc(100vw - 48px); }
    .toast span { font-family: var(--font-display); font-size: 15px; }
    .toast .btn.primary { background: var(--gold); border-color: var(--gold); color: #fff; }
    .close { background: none; border: 0; color: #d9cfbb; font-size: 20px; cursor: pointer; padding: 0 4px; }
  `,
})
export class CatalogPage {
  private readonly api = inject(ApiService);
  protected readonly auth = inject(AuthService);
  protected readonly cart = inject(CartService);
  private readonly tracking = inject(TrackingService);
  /** Dernière recherche signalée : changer de catégorie relance load() sans être une nouvelle recherche. */
  private trackedSearch = '';
  readonly justAdded = signal<string | null>(null);
  private toastTimer?: ReturnType<typeof setTimeout>;
  private noticeTimer?: ReturnType<typeof setTimeout>;
  readonly products = signal<Product[]>([]);
  readonly total = signal(0);
  readonly categories = signal<Category[]>([]);
  readonly warehouses = signal<{ id: number; name: string }[]>([]);
  readonly error = signal<string | null>(null);
  readonly notice = signal<string | null>(null);
  /** Panneau « Gérer » ouvert : product null = nouveau produit. */
  readonly editing = signal<{ product: Product | null } | null>(null);
  readonly canEdit = computed(() => this.auth.hasAny('admin', 'catalog_manager'));
  /** Mêmes rôles que PUT /v1/inventory : le stock appartient à la logistique, pas à l'équipe catalogue. */
  readonly canStock = computed(() => this.auth.hasAny('admin', 'logistics'));
  /** Vitrine du bandeau : trois produits réellement en base, de catégories différentes. */
  readonly featured = computed(() => {
    const seen = new Set<string>();
    return this.products().filter((p) => p.imageUrl && !seen.has(p.category) && seen.add(p.category)).slice(0, 3);
  });
  readonly allCount = computed(() => this.categories().reduce((n, c) => n + c.productCount, 0));
  search = '';
  category: string | null = null;
  withStock = false;

  constructor() {
    this.api.categories().subscribe({ next: (c) => this.categories.set(c), error: (e) => this.error.set(errorMessage(e)) });
    if (this.canEdit() || this.canStock()) {
      // Entrepôts lus dans le stock (API Stock) : la liste vient de la base, pas du code
      this.api.stockWarehouses().subscribe({ next: (w) => this.warehouses.set(w), error: () => this.warehouses.set([]) });
    }
    this.tracking.track('page_view');
    this.load();
  }

  addToCart(p: Product): void {
    if (!this.cart.add(p)) {
      this.error.set('Une commande ne contient qu’une seule devise : videz le panier pour ce produit.');
      return;
    }
    this.justAdded.set(p.name);
    clearTimeout(this.toastTimer);
    this.toastTimer = setTimeout(() => this.justAdded.set(null), 6000);
  }

  pickCategory(name: string | null): void {
    this.category = name;
    this.load();
  }

  label = attributeLabel;
  show = attributeValue;

  load(): void {
    const term = this.search.trim();
    if (term && term !== this.trackedSearch) this.tracking.track('search', { search_query: term.slice(0, 100) });
    this.trackedSearch = term;
    const filter = { category: this.category, search: term || null, status: this.canEdit() ? null : ('ACTIVE' as const) };
    this.api.products(filter, this.withStock).subscribe({
      next: (p) => {
        this.products.set(p.items);
        this.total.set(p.total);
        this.error.set(null);
      },
      error: (e) => this.error.set(errorMessage(e)),
    });
  }

  open(p: Product | null): void {
    this.notice.set(null);
    this.editing.set({ product: p });
  }

  /** Après une création, modification, suppression ou un changement de stock : on ferme, on le dit, on recharge. */
  afterEdit(message: string): void {
    this.editing.set(null);
    this.notice.set(message);
    clearTimeout(this.noticeTimer);
    this.noticeTimer = setTimeout(() => this.notice.set(null), 6000);
    this.api.categories().subscribe({ next: (c) => this.categories.set(c) });
    this.load();
  }
}
