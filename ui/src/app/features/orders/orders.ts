import { DatePipe } from '@angular/common';
import { Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ApiService } from '../../core/api.service';
import { AuthService } from '../../core/auth.service';
import { Order, OrderStatus, OrderSummary } from '../../core/models';
import { MoneyPipe, STATUS_LABELS, errorMessage, failureLabel } from '../../shared/format';

const PAGE = 25;
const NEXT: Partial<Record<OrderStatus, 'preparing' | 'shipped' | 'delivered'>> = { paid: 'preparing', preparing: 'shipped', shipped: 'delivered' };

@Component({
  selector: 'app-orders',
  imports: [FormsModule, DatePipe, MoneyPipe],
  template: `
    <section class="page">
      <div class="page-head">
        @if (auth.isCustomer()) {
          <div><h1>Mes commandes</h1><p>Seules vos commandes sont renvoyées par l’API (filtre appliqué côté serveur, d’après votre jeton)</p></div>
        } @else {
          <div><h1>Commandes</h1><p>API REST /v1/orders — PostgreSQL, schéma orders (partitionné par mois)</p></div>
        }
        <div class="toolbar">
          <label class="field">Statut
            <select [ngModel]="status()" (ngModelChange)="status.set($event); offset.set(0); load()">
              <option [ngValue]="null">Tous</option>
              @for (s of statuses; track s) { <option [ngValue]="s">{{ label(s) }}</option> }
            </select>
          </label>
          <button class="btn" type="button" (click)="load()">Actualiser</button>
        </div>
      </div>
      @if (error()) { <div class="error-box" role="alert">{{ error() }}</div> }

      <div class="layout" [class.with-detail]="!!selected()">
        <div class="card">
          <div class="card-head"><h2>Commandes récentes</h2><span class="hint">{{ total() }} au total</span></div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Référence</th><th>Client</th><th class="right">Montant</th><th>Date</th><th>Statut</th></tr></thead>
              <tbody>
                @for (o of orders(); track o.id) {
                  <tr class="clickable" (click)="open(o)" [class.sel]="selected()?.id === o.id">
                    <td class="num">{{ o.reference }}</td>
                    <td>{{ o.customer_name }}</td>
                    <td class="right num">{{ o.total_cents | money: o.currency }}</td>
                    <td class="num">{{ o.created_at | date: 'dd/MM HH:mm:ss' }}</td>
                    <td><span class="pill" [class]="'pill ' + tone(o.status)">{{ label(o.status) }}</span></td>
                  </tr>
                } @empty { <tr><td colspan="5" class="empty">Aucune commande</td></tr> }
              </tbody>
            </table>
          </div>
          <div class="pager">
            <button class="btn" type="button" [disabled]="offset() === 0" (click)="offset.set(offset() - pageSize); load()">Précédent</button>
            <span class="muted num">{{ offset() + 1 }}–{{ offset() + orders().length }} / {{ total() }}</span>
            <button class="btn" type="button" [disabled]="offset() + pageSize >= total()" (click)="offset.set(offset() + pageSize); load()">Suivant</button>
          </div>
        </div>

        @if (selected(); as o) {
          <aside class="card detail">
            <div class="card-head"><h2>{{ o.reference }}</h2><button class="btn" type="button" (click)="selected.set(null)" aria-label="Fermer">✕</button></div>
            <dl>
              <dt>Client</dt><dd>{{ o.customer_name }}</dd>
              <dt>Statut</dt><dd><span class="pill" [class]="'pill ' + tone(o.status)">{{ label(o.status) }}</span></dd>
              @if (o.failure_reason) { <dt>Motif</dt><dd [title]="o.failure_reason">{{ reason(o.failure_reason) }}</dd> }
              <dt>Créée</dt><dd>{{ o.created_at | date: 'dd/MM/yyyy HH:mm:ss' }}</dd>
            </dl>
            <table>
              <thead><tr><th>Produit</th><th class="right">Qté</th><th class="right">Prix</th></tr></thead>
              <tbody>
                @for (i of o.items; track i.product_id) {
                  <tr><td>{{ i.product_name ?? 'Produit ' + i.product_id }}</td><td class="right num">{{ i.quantity }}</td><td class="right num">{{ i.unit_price_cents | money: o.currency }}</td></tr>
                }
              </tbody>
              <tfoot><tr><th colspan="2">Total</th><th class="right num">{{ o.total_cents | money: o.currency }}</th></tr></tfoot>
            </table>
            @if (nextStep(); as n) {
              @if (auth.hasAny('admin', 'logistics')) {
                <button class="btn primary" type="button" (click)="advance(o, n)">Passer à « {{ label(n) }} »</button>
              }
            }
            @if (o.status === 'payment_failed') {
              <p class="muted small">Paiement refusé : le stock réservé a été rendu automatiquement (compensation Saga).</p>
            }
          </aside>
        }
      </div>
    </section>
  `,
  styles: `
    .layout { display: grid; gap: 16px; }
    .layout.with-detail { grid-template-columns: minmax(0, 1fr) minmax(280px, 360px); }
    @media (max-width: 900px) { .layout.with-detail { grid-template-columns: 1fr; } }
    tr.sel { background: var(--surface-2); }
    .pager { display: flex; gap: 8px; align-items: center; justify-content: flex-end; margin-top: 12px; }
    .detail { display: grid; gap: 12px; align-content: start; }
    dl { display: grid; grid-template-columns: auto 1fr; gap: 6px 12px; margin: 0; }
    dt { color: var(--text-secondary); font-size: 12px; }
    dd { margin: 0; }
    .small { font-size: 12px; margin: 0; }
  `,
})
export class OrdersPage {
  private readonly api = inject(ApiService);
  protected readonly auth = inject(AuthService);
  readonly pageSize = PAGE;
  readonly statuses: OrderStatus[] = ['paid', 'payment_failed', 'preparing', 'shipped', 'delivered', 'cancelled', 'pending'];
  readonly orders = signal<OrderSummary[]>([]);
  readonly total = signal(0);
  readonly offset = signal(0);
  readonly status = signal<OrderStatus | null>(null);
  readonly selected = signal<Order | null>(null);
  readonly error = signal<string | null>(null);
  readonly nextStep = computed(() => {
    const o = this.selected();
    return o ? NEXT[o.status] ?? null : null;
  });

  constructor() {
    this.load();
    const timer = setInterval(() => this.load(), 10000);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
  }

  reason(code: string | null): string {
    return failureLabel(code);
  }

  label(s: string): string {
    return STATUS_LABELS[s] ?? s;
  }

  tone(s: OrderStatus): string {
    return s === 'payment_failed' || s === 'cancelled' ? 'critical' : s === 'pending' ? 'warning' : s === 'delivered' ? 'good' : 'neutral';
  }

  load(): void {
    this.api.orders(this.status(), PAGE, this.offset()).subscribe({
      next: (p) => {
        this.orders.set(p.items);
        this.total.set(p.total);
        this.error.set(null);
      },
      error: (e) => this.error.set(errorMessage(e)),
    });
  }

  open(o: OrderSummary): void {
    this.api.order(o.id).subscribe({ next: (d) => this.selected.set(d), error: (e) => this.error.set(errorMessage(e)) });
  }

  advance(o: Order, next: 'preparing' | 'shipped' | 'delivered'): void {
    this.api.advanceOrder(o.id, next).subscribe({
      next: (d) => {
        this.selected.set(d);
        this.load();
      },
      error: (e) => this.error.set(errorMessage(e)),
    });
  }
}
