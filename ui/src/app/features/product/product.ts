import { KeyValuePipe } from '@angular/common';
import { Component, computed, effect, inject, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { catchError, forkJoin, map, of } from 'rxjs';
import { ApiService } from '../../core/api.service';
import { AuthService } from '../../core/auth.service';
import { CartService } from '../../core/cart.service';
import { Product } from '../../core/models';
import { TrackingService } from '../../core/tracking.service';
import { MoneyPipe, attributeLabel, attributeValue, errorMessage } from '../../shared/format';

/** Fiche produit /catalog/:id : grande photo, caractéristiques (MongoDB), disponibilité (API Stock), ajout au panier,
 *  et « achetés ensemble » (service Recommandations, graphe Neo4j). */
@Component({
  selector: 'app-product',
  imports: [KeyValuePipe, MoneyPipe, RouterLink],
  template: `
    <section class="page">
      <a class="crumb" routerLink="/catalog">← Retour au catalogue</a>
      @if (error()) { <div class="error-box" role="alert">{{ error() }}</div> }
      @if (product(); as p) {
        <article class="sheet">
          <figure class="photo">
            @if (p.imageUrl) {
              <img [src]="p.imageUrl" [alt]="p.name" />
            } @else {
              <div class="placeholder" role="img" [attr.aria-label]="'Photo à venir : ' + p.name"><span>Photo à venir</span></div>
            }
          </figure>
          <div class="details">
            <span class="eyebrow">{{ p.category }}@if (p.region) { · {{ p.region }} }</span>
            <h1>{{ p.name }}</h1>
            <p class="price num">{{ p.priceCents | money: p.currency }}</p>

            <p class="stock" [class.out]="available() === 0" [class.low]="available() > 0 && available() <= 3">
              <span class="dot" aria-hidden="true"></span>
              @if (p.availableStock === null || p.availableStock === undefined) { Disponibilité inconnue pour le moment }
              @else if (available() === 0) { Épuisé }
              @else if (available() <= 3) { Plus que {{ available() }} en stock }
              @else { En stock — {{ available() }} disponibles }
            </p>

            @if (p.description) { <p class="desc">{{ p.description }}</p> }

            @if (p.attributes) {
              <dl class="attrs">
                @for (a of p.attributes | keyvalue; track a.key) { <dt>{{ label(a.key) }}</dt><dd>{{ value(a.value) }}</dd> }
              </dl>
            }

            @if (p.status !== 'ACTIVE') {
              <p class="muted">Ce produit est archivé : il n'est plus en vente.</p>
            } @else if (!auth.isStaff()) {
              <div class="buy">
                <div class="qty">
                  <button type="button" (click)="setQty(qty() - 1)" aria-label="Un de moins">−</button>
                  <span class="num" aria-live="polite">{{ qty() }}</span>
                  <button type="button" (click)="setQty(qty() + 1)" aria-label="Un de plus">+</button>
                </div>
                <button class="btn gold big" type="button" [disabled]="available() === 0" (click)="add(p)">Ajouter au panier</button>
              </div>
              @if (added()) {
                <p class="added" role="status">Ajouté au panier. <a routerLink="/panier">Voir le panier ({{ cart.count() }})</a></p>
              }
            }
          </div>
        </article>

        @if (related().length) {
          <section class="related" aria-labelledby="related-title">
            <h2 id="related-title">Les clients qui ont acheté ceci ont aussi acheté</h2>
            <ul class="related-grid">
              @for (r of related(); track r.productId) {
                <li>
                  <a class="related-card" [routerLink]="['/catalog', r.productId]">
                    <figure>
                      @if (r.imageUrl) { <img [src]="r.imageUrl" alt="" loading="lazy" /> }
                      @else { <div class="placeholder small" aria-hidden="true"><span>Photo à venir</span></div> }
                    </figure>
                    <span class="eyebrow">{{ r.category }}</span>
                    <span class="name">{{ r.name }}</span>
                    <span class="num">{{ r.priceCents | money: r.currency }}</span>
                  </a>
                </li>
              }
            </ul>
          </section>
        }
      } @else if (!error()) {
        <p class="muted">Chargement…</p>
      }
    </section>
  `,
  styles: `
    .crumb { font-size: 13px; color: var(--text-secondary); text-decoration: none; }
    .crumb:hover { text-decoration: underline; }
    .sheet { display: grid; grid-template-columns: minmax(0, 1.1fr) minmax(0, 1fr); gap: 56px; align-items: start; margin-top: 8px; }
    @media (max-width: 900px) { .sheet { grid-template-columns: 1fr; gap: 24px; } }
    .photo { margin: 0; aspect-ratio: 4 / 5; overflow: hidden; background: var(--surface-2); outline: 1px solid var(--gold-soft); outline-offset: 8px; }
    .photo img { width: 100%; height: 100%; object-fit: cover; display: block; }
    .placeholder { width: 100%; height: 100%; display: grid; place-items: center; background: var(--ink-deep) var(--lattice); background-size: 64px 64px; }
    .placeholder span { font-family: var(--font-display); font-style: italic; color: var(--gold-soft); font-size: 18px; padding: 6px 14px; background: var(--ink-deep); }
    .details { display: grid; gap: 16px; position: sticky; top: 160px; }
    .details h1 { font-size: clamp(30px, 3.4vw, 44px); line-height: 1.1; font-weight: 500; }
    .price { margin: 0; font-family: var(--font-display); font-size: 28px; }
    .stock { margin: 0; display: flex; align-items: center; gap: 8px; font-size: 14px; color: var(--status-good, #3f7a4f); }
    .stock .dot { width: 8px; height: 8px; background: currentColor; transform: rotate(45deg); }
    .stock.low { color: var(--gold); }
    .stock.out { color: var(--status-critical, #a33a2c); }
    .desc { margin: 0; font-size: 15px; line-height: 1.6; color: var(--text-secondary); max-width: 52ch; }
    .attrs { display: grid; grid-template-columns: auto 1fr; gap: 8px 20px; margin: 0; padding: 16px 0; border-top: 1px solid var(--grid); border-bottom: 1px solid var(--grid); font-size: 14px; }
    .attrs dt { color: var(--text-muted); }
    .attrs dt::first-letter { text-transform: uppercase; }
    .attrs dd { margin: 0; }
    .buy { display: flex; gap: 12px; align-items: stretch; flex-wrap: wrap; }
    .qty { display: flex; align-items: center; border: 1px solid var(--border); }
    .qty button { width: 40px; height: 100%; min-height: 44px; background: none; border: 0; font-size: 18px; cursor: pointer; color: var(--text-primary); }
    .qty span { min-width: 32px; text-align: center; }
    .big { flex: 1; min-width: 200px; padding: 14px 18px; }
    .added { margin: 0; font-size: 14px; }
    .related { margin-top: 72px; padding-top: 32px; border-top: 1px solid var(--grid); }
    .related h2 { font-family: var(--font-display); font-weight: 500; font-size: clamp(22px, 2.4vw, 30px); margin: 0 0 24px; }
    .related-grid { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 28px; }
    .related-card { display: grid; gap: 6px; text-decoration: none; color: var(--text-primary); }
    .related-card figure { margin: 0 0 6px; aspect-ratio: 4 / 5; overflow: hidden; background: var(--surface-2); }
    .related-card img { width: 100%; height: 100%; object-fit: cover; display: block; transition: transform .3s ease; }
    .related-card:hover img, .related-card:focus-visible img { transform: scale(1.03); }
    .related-card:hover .name { text-decoration: underline; }
    .related-card .name { font-size: 15px; line-height: 1.3; }
    .related-card .num { font-size: 14px; color: var(--text-secondary); }
    .placeholder.small span { font-size: 14px; }
  `,
})
export class ProductPage {
  private readonly api = inject(ApiService);
  protected readonly auth = inject(AuthService);
  protected readonly cart = inject(CartService);
  private readonly tracking = inject(TrackingService);
  /** Paramètre de route :id (withComponentInputBinding). */
  readonly id = input.required<string>();
  readonly product = signal<Product | null>(null);
  readonly error = signal<string | null>(null);
  readonly qty = signal(1);
  readonly added = signal(false);
  readonly available = computed(() => Math.max(0, this.product()?.availableStock ?? 0));
  /** Produits souvent achetés avec celui-ci, dans l'ordre du score, limités aux produits encore en vente. */
  readonly related = signal<Product[]>([]);

  constructor() {
    // Rechargé à chaque changement d':id : cliquer sur un produit recommandé réutilise ce composant.
    effect(() => this.load(Number(this.id())));
  }

  private load(id: number): void {
    this.product.set(null);
    this.related.set([]);
    this.error.set(null);
    this.qty.set(1);
    this.added.set(false);
    if (!Number.isInteger(id) || id <= 0) {
      this.error.set('Produit introuvable');
      return;
    }
    this.api.product(id).subscribe({
      next: (p) => {
        if (!p) {
          this.error.set('Produit introuvable');
          return;
        }
        this.product.set(p);
        this.tracking.track('product_view', { product_id: p.productId });
      },
      error: (e) => this.error.set(errorMessage(e)),
    });
    // Bloc secondaire : s'il est indisponible (Neo4j arrêté...), la fiche s'affiche sans lui.
    forkJoin([this.api.boughtTogether(id, 8), this.api.products({ status: 'ACTIVE' }, false)])
      .pipe(
        map(([reco, page]) => {
          const byId = new Map(page.items.map((p) => [p.productId, p]));
          return reco.items.map((r) => byId.get(r.product_id)).filter((p): p is Product => !!p).slice(0, 4);
        }),
        catchError(() => of([] as Product[])),
      )
      .subscribe((items) => {
        if (Number(this.id()) === id) this.related.set(items);
      });
  }

  setQty(n: number): void {
    const max = this.product()?.availableStock ? Math.min(this.available(), 100) : 100;
    this.qty.set(Math.max(1, Math.min(max, n)));
  }

  add(p: Product): void {
    if (this.cart.add(p, this.qty())) {
      this.added.set(true);
      this.error.set(null);
    } else {
      this.error.set('Une commande ne contient qu’une seule devise : videz le panier pour ajouter ce produit.');
    }
  }

  label = attributeLabel;
  value = attributeValue;
}
