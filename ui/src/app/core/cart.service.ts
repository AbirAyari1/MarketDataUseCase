import { Injectable, computed, inject, signal } from '@angular/core';
import { Product } from './models';
import { TrackingService } from './tracking.service';

export interface CartLine {
  productId: number;
  name: string;
  priceCents: number;
  currency: 'TND' | 'EUR';
  quantity: number;
  imageUrl?: string | null;
}

const KEY = 'mit.cart';

/**
 * Panier du visiteur, gardé dans le navigateur (localStorage) : il survit à la connexion, à la fermeture
 * de l'onglet, et reste le même dans tous les onglets (événement « storage »).
 * Les prix affichés sont indicatifs — le service Commandes relit toujours les prix dans le catalogue.
 * Chaque ajout ou retrait est signalé au suivi de navigation (add_to_cart / remove_from_cart) ; vider le panier
 * après une commande ne l'est pas : ce n'est pas un retrait du visiteur.
 */
@Injectable({ providedIn: 'root' })
export class CartService {
  private readonly tracking = inject(TrackingService);
  readonly lines = signal<CartLine[]>(this.restore());

  constructor() {
    addEventListener('storage', (e) => {
      if (e.key === KEY) this.lines.set(this.restore());
    });
  }
  readonly count = computed(() => this.lines().reduce((n, l) => n + l.quantity, 0));
  readonly totalCents = computed(() => this.lines().reduce((n, l) => n + l.quantity * l.priceCents, 0));
  readonly currency = computed(() => this.lines()[0]?.currency ?? 'EUR');

  /** Une commande = une seule devise (règle du service Commandes) : renvoie false si la devise diffère. */
  add(p: Product, quantity = 1): boolean {
    const lines = this.lines();
    if (lines.length && lines[0].currency !== p.currency) return false;
    const found = lines.find((l) => l.productId === p.productId);
    const before = found?.quantity ?? 0;
    const after = Math.min(before + quantity, 100);
    this.save(
      found
        ? lines.map((l) => (l === found ? { ...l, quantity: after } : l))
        : [...lines, { productId: p.productId, name: p.name, priceCents: p.priceCents, currency: p.currency, quantity: after, imageUrl: p.imageUrl ?? null }],
    );
    if (after > before) this.tracking.track('add_to_cart', { product_id: p.productId, quantity: after - before });
    return true;
  }

  setQuantity(productId: number, quantity: number): void {
    const q = Math.max(0, Math.min(100, Math.floor(quantity || 0)));
    const before = this.lines().find((l) => l.productId === productId)?.quantity ?? 0;
    this.save(q === 0 ? this.lines().filter((l) => l.productId !== productId) : this.lines().map((l) => (l.productId === productId ? { ...l, quantity: q } : l)));
    if (q > before) this.tracking.track('add_to_cart', { product_id: productId, quantity: q - before });
    else if (q < before) this.tracking.track('remove_from_cart', { product_id: productId, quantity: before - q });
  }

  clear(): void {
    this.save([]);
  }

  private save(lines: CartLine[]): void {
    this.lines.set(lines);
    try {
      localStorage.setItem(KEY, JSON.stringify(lines));
    } catch {
      /* stockage indisponible : panier perdu au rechargement */
    }
  }

  private restore(): CartLine[] {
    try {
      const raw = localStorage.getItem(KEY);
      return raw ? (JSON.parse(raw) as CartLine[]) : [];
    } catch {
      return [];
    }
  }
}
