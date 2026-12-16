import { Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { ApiService } from '../../core/api.service';
import { AuthService } from '../../core/auth.service';
import { CartService } from '../../core/cart.service';
import { CustomerProfile, Order } from '../../core/models';
import { TrackingService } from '../../core/tracking.service';
import { MoneyPipe, STATUS_LABELS, errorMessage } from '../../shared/format';

/** Clé de Luhn : refuse une faute de frappe avant d'appeler la banque (le serveur revérifie). */
function luhnValid(digits: string): boolean {
  if (!/^\d{12,19}$/.test(digits)) return false;
  let sum = 0;
  for (let i = 0; i < digits.length; i++) {
    let d = Number(digits[digits.length - 1 - i]);
    if (i % 2) d = d * 2 > 9 ? d * 2 - 9 : d * 2;
    sum += d;
  }
  return sum % 10 === 0;
}

/** Panier : lignes, quantités, fiche de livraison à la première commande, puis commande (POST /v1/orders). */
@Component({
  selector: 'app-cart',
  imports: [FormsModule, MoneyPipe, RouterLink],
  template: `
    <section class="page">
      <div class="page-head"><div><span class="eyebrow">Votre sélection</span><h1>Panier</h1></div></div>

      @if (error()) { <div class="error-box" role="alert">{{ error() }}</div> }

      @if (lastOrder(); as o) {
        <div class="card done" role="status">
          <span class="eyebrow">{{ o.status === 'payment_failed' ? 'Paiement refusé' : 'Merci !' }}</span>
          <h2>Commande {{ o.reference }}</h2>
          <p>{{ statusLabel(o.status) }} — {{ o.total_cents | money: o.currency }}.
            @if (o.status === 'payment_failed') { {{ failureLabel(o.failure_reason) }} Aucun article n'a été débité du stock ; votre panier est conservé, vous pouvez réessayer avec une autre carte. }</p>
          <div class="row"><a class="btn primary" routerLink="/orders">Voir mes commandes</a><a class="btn" routerLink="/catalog">Continuer mes achats</a></div>
        </div>
      }

      @if (cart.count() === 0) {
        @if (!lastOrder()) {
          <div class="card empty-cart">
            <p>Votre panier est vide.</p>
            <a class="btn primary" routerLink="/catalog">Découvrir le catalogue</a>
          </div>
        }
      } @else {
        <div class="layout">
          <ul class="lines card">
            @for (l of cart.lines(); track l.productId) {
              <li>
                <a class="thumb" [routerLink]="['/catalog', l.productId]">
                  @if (l.imageUrl) { <img [src]="l.imageUrl" [alt]="l.name" /> } @else { <span></span> }
                </a>
                <div class="info">
                  <a class="lname" [routerLink]="['/catalog', l.productId]">{{ l.name }}</a>
                  <span class="muted num">{{ l.priceCents | money: l.currency }} l'unité</span>
                  <button class="link" type="button" (click)="cart.setQuantity(l.productId, 0)">Retirer</button>
                </div>
                <div class="qty">
                  <button type="button" (click)="cart.setQuantity(l.productId, l.quantity - 1)" [attr.aria-label]="'Retirer un ' + l.name">−</button>
                  <span class="num">{{ l.quantity }}</span>
                  <button type="button" (click)="cart.setQuantity(l.productId, l.quantity + 1)" [attr.aria-label]="'Ajouter un ' + l.name">+</button>
                </div>
                <strong class="sub num">{{ l.priceCents * l.quantity | money: l.currency }}</strong>
              </li>
            }
          </ul>

          <aside class="card summary" aria-label="Récapitulatif">
            <h2>Récapitulatif</h2>
            <div class="total"><span>Total</span><strong class="num">{{ cart.totalCents() | money: cart.currency() }}</strong></div>
            <p class="muted small">Le prix définitif est relu dans le catalogue au moment de la commande.</p>

            @if (needProfile()) {
              <form class="profile" (ngSubmit)="saveProfileAndOrder()" #pf="ngForm">
                <p class="small">Première commande : à quel nom et où livrer ?</p>
                <label class="field">Nom complet <input name="pname" required minlength="2" [(ngModel)]="profile.name" /></label>
                <label class="field">Ville <input name="pcity" [(ngModel)]="profile.city" /></label>
                <label class="field">Pays (code ISO) <input name="pcountry" required pattern="[A-Z]{2}" maxlength="2" [(ngModel)]="profile.country" /></label>
                <button class="btn gold wide" type="submit" [disabled]="busy() || !pf.valid">Enregistrer et commander</button>
              </form>
            } @else {
              @if (auth.isStaff()) {
                <p class="muted small">Les commandes en ligne sont réservées aux comptes clients.</p>
              } @else {
                @if (!auth.isLoggedIn()) { <p class="muted small">Connectez-vous ou créez un compte pour commander : votre panier est conservé.</p> }
                @else {
                  <label class="field pay">Numéro de carte <span class="pill neutral">mode test</span>
                    <input name="card" inputmode="numeric" autocomplete="cc-number" maxlength="23" placeholder="4242 4242 4242 4242"
                           [ngModel]="cardNumber()" (ngModelChange)="cardNumber.set(formatCard($event))" [attr.aria-invalid]="cardError() ? true : null" />
                  </label>
                  @if (cardError(); as ce) { <p class="small card-error" role="alert">{{ ce }}</p> }
                  <details class="small test-cards"><summary>Cartes de test</summary>
                    <ul>
                      <li><code>4242 4242 4242 4242</code> — acceptée</li>
                      <li><code>4000 0000 0000 9995</code> — fonds insuffisants</li>
                      <li><code>4000 0000 0000 9979</code> — carte signalée volée</li>
                    </ul>
                    Le numéro n'est jamais enregistré : seuls ses 4 derniers chiffres sont gardés avec le paiement.
                  </details>
                }
                <button class="btn gold wide" type="button" [disabled]="busy() || (auth.isLoggedIn() && !cardValid())" (click)="checkout()">
                  {{ busy() ? 'Commande en cours…' : auth.isLoggedIn() ? 'Commander' : 'Se connecter pour commander' }}
                </button>
              }
            }
            <a class="back" routerLink="/catalog">Continuer mes achats</a>
          </aside>
        </div>
      }
    </section>
  `,
  styles: `
    .layout { display: grid; grid-template-columns: minmax(0, 1fr) 340px; gap: 28px; align-items: start; }
    @media (max-width: 900px) { .layout { grid-template-columns: 1fr; } }
    .lines { list-style: none; margin: 0; padding: 8px 20px; }
    .lines li { display: grid; grid-template-columns: 88px minmax(0, 1fr) auto auto; gap: 18px; align-items: center; padding: 16px 0; border-bottom: 1px solid var(--grid); }
    .lines li:last-child { border-bottom: 0; }
    .thumb { display: block; width: 88px; aspect-ratio: 4 / 5; overflow: hidden; background: var(--ink-deep) var(--lattice); background-size: 40px 40px; }
    .thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
    .info { display: grid; gap: 4px; }
    .lname { font-family: var(--font-display); font-size: 18px; color: var(--text-primary); text-decoration: none; }
    .lname:hover { text-decoration: underline; }
    .link { justify-self: start; background: none; border: 0; padding: 0; color: var(--text-muted); font: inherit; font-size: 12px; text-decoration: underline; cursor: pointer; }
    .qty { display: flex; align-items: center; border: 1px solid var(--border); }
    .qty button { width: 32px; height: 32px; background: none; border: 0; font-size: 16px; cursor: pointer; color: var(--text-primary); }
    .qty span { min-width: 28px; text-align: center; }
    .sub { font-family: var(--font-display); font-size: 18px; font-weight: 500; min-width: 90px; text-align: right; }
    @media (max-width: 600px) { .lines li { grid-template-columns: 72px 1fr; } .qty, .sub { grid-column: 2; justify-self: start; } }
    .summary { position: sticky; top: 160px; display: grid; gap: 14px; border-top: 2px solid var(--gold); }
    .total { display: flex; justify-content: space-between; align-items: baseline; }
    .total strong { font-family: var(--font-display); font-size: 26px; font-weight: 500; }
    .wide { width: 100%; padding: 12px; }
    .pay { display: grid; gap: 6px; font-size: 13px; }
    .pay input { width: 100%; font-variant-numeric: tabular-nums; letter-spacing: 0.04em; }
    .card-error { color: var(--critical-text); }
    .test-cards ul { margin: 6px 0; padding-left: 18px; }
    .test-cards summary { cursor: pointer; }
    .profile { display: grid; gap: 10px; }
    .profile input { width: 100%; }
    .small { font-size: 12px; margin: 0; }
    .back { font-size: 13px; text-align: center; }
    .empty-cart { display: grid; justify-items: center; gap: 14px; padding: 48px; text-align: center; font-family: var(--font-display); font-size: 18px; }
    .done { display: grid; gap: 8px; border-left: 3px solid var(--gold); }
    .done p { margin: 0; }
    .row { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 6px; }
  `,
})
export class CartPage {
  private readonly api = inject(ApiService);
  protected readonly auth = inject(AuthService);
  protected readonly cart = inject(CartService);
  private readonly router = inject(Router);
  private readonly tracking = inject(TrackingService);
  readonly busy = signal(false);
  readonly needProfile = signal(false);
  readonly error = signal<string | null>(null);
  readonly lastOrder = signal<Order | null>(null);
  profile: CustomerProfile = { name: '', city: '', country: 'FR' };
  /** Numéro de carte tapé (ADR-012) : gardé seulement dans ce composant, effacé après une commande payée. */
  readonly cardNumber = signal('');
  private readonly cardDigits = computed(() => this.cardNumber().replace(/\D/g, ''));
  readonly cardValid = computed(() => luhnValid(this.cardDigits()));
  readonly cardError = computed(() => {
    const d = this.cardDigits();
    if (d.length < 12) return null; // en cours de saisie
    return this.cardValid() ? null : 'Numéro de carte invalide : vérifiez les chiffres.';
  });

  /** Groupes de 4 chiffres, comme sur la carte. */
  formatCard(value: string): string {
    return (value ?? '').replace(/\D/g, '').slice(0, 19).replace(/(\d{4})(?=\d)/g, '$1 ');
  }

  failureLabel(reason: string | null): string {
    return reason === 'CARD_DECLINED_INSUFFICIENT_FUNDS' ? 'La banque a refusé le paiement (fonds insuffisants).'
      : reason === 'CARD_REPORTED_STOLEN' ? 'La banque a refusé le paiement (carte signalée volée).'
      : reason === 'CARD_UNKNOWN' ? 'Carte inconnue : en mode test, seules les cartes de test sont acceptées.'
      : 'Le paiement n’a pas abouti.';
  }
  /** Même clé tant que le panier n'a pas abouti : un double clic ou un réseau lent ne crée qu'une commande. */
  private orderKey: string | null = null;

  statusLabel(s: string): string {
    return STATUS_LABELS[s] ?? s;
  }

  checkout(): void {
    this.error.set(null);
    if (!this.auth.isLoggedIn()) {
      this.router.navigate(['/login'], { queryParams: { returnUrl: '/panier' } });
      return;
    }
    // Passage en caisse : pour Spark, ce panier n'est plus « abandonné », même si la commande échoue ensuite.
    this.tracking.track('checkout_started');
    this.busy.set(true);
    this.api.myProfile().subscribe({
      next: () => this.placeOrder(),
      error: (e) => {
        this.busy.set(false);
        if (e?.status === 404) this.needProfile.set(true);
        else this.error.set(errorMessage(e));
      },
    });
  }

  saveProfileAndOrder(): void {
    this.busy.set(true);
    this.api.saveProfile({ name: this.profile.name.trim(), city: this.profile.city?.trim() || null, country: this.profile.country }).subscribe({
      next: () => {
        this.needProfile.set(false);
        this.placeOrder();
      },
      error: (e) => {
        this.busy.set(false);
        this.error.set(errorMessage(e));
      },
    });
  }

  private placeOrder(): void {
    this.orderKey ??= crypto.randomUUID();
    const items = this.cart.lines().map((l) => ({ product_id: l.productId, quantity: l.quantity }));
    this.api.createOrder(items, this.orderKey, this.cardDigits()).subscribe({
      next: (o) => {
        this.busy.set(false);
        this.lastOrder.set(o);
        if (o.status === 'paid') {
          for (const l of this.cart.lines()) this.tracking.track('purchase', { product_id: l.productId, quantity: l.quantity });
          this.tracking.endVisit();
        }
        // Paiement refusé : le panier reste, comme dans toute boutique, pour réessayer avec une autre carte.
        // La commande refusée est close (stock rendu) ; le nouvel essai est une nouvelle commande (nouvelle clé).
        if (o.status !== 'payment_failed') {
          this.cart.clear();
          this.cardNumber.set('');
        }
        this.orderKey = null;
      },
      error: (e) => {
        this.busy.set(false);
        // 409 stock insuffisant : commande annulée côté serveur, une nouvelle clé servira au prochain essai
        if (e?.status === 409) this.orderKey = null;
        this.error.set(errorMessage(e));
      },
    });
  }
}
