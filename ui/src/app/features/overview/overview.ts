import { DatePipe, DecimalPipe, NgTemplateOutlet } from '@angular/common';
import { Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { forkJoin } from 'rxjs';
import { ApiService } from '../../core/api.service';
import { AuthService } from '../../core/auth.service';
import { Alert, HourPoint, PlatformKpis, StockLine, Summary, SummaryBaseline } from '../../core/models';
import { AlertList } from '../../shared/alert-list';
import { MoneyPipe, errorMessage } from '../../shared/format';
import { HourChart } from '../../shared/hour-chart';

const REFRESH_MS = 2000; // alertes en direct : au même rythme que les micro-batches Spark (2 s)

@Component({
  selector: 'app-overview',
  imports: [HourChart, AlertList, MoneyPipe, DecimalPipe, DatePipe, NgTemplateOutlet],
  template: `
    <section class="page">
      <div class="page-head">
        <div>
          <h1>Vue d'ensemble</h1>
          <p>Activité du jour en direct — Kafka → Spark Streaming → API</p>
        </div>
        <div class="head-right">
          @if (kpis(); as k) {
            <div class="obs" aria-label="Observabilité de la plateforme">
              @if (k.available) {
                <span [attr.title]="'Latence API p95 sur 5 min, objectif < ' + k.objectives.latency_p95_ms + ' ms' + (k.slowest_service ? ' · plus lent : ' + k.slowest_service.service + ' (' + k.slowest_service.latency_p95_ms + ' ms)' : '')">
                  <span class="pill" [class]="'pill ' + level(k.api_latency_p95_ms, k.objectives.latency_p95_ms)"></span>p95 <b class="num">{{ k.api_latency_p95_ms != null ? (k.api_latency_p95_ms | number: '1.0-0') + ' ms' : '—' }}</b></span>
                <span [attr.title]="'Réponses 5xx sur 5 min, objectif < ' + k.objectives.error_rate_pct + ' % · ' + (k.api_requests_per_second ?? 0) + ' requêtes/s'">
                  <span class="pill" [class]="'pill ' + level(k.api_error_rate_pct, k.objectives.error_rate_pct)"></span>erreurs <b class="num">{{ k.api_error_rate_pct != null ? (k.api_error_rate_pct | number: '1.0-2') + ' %' : '—' }}</b></span>
                <span [attr.title]="kafkaTitle(k)">
                  <span class="pill" [class]="'pill ' + (k.kafka_lag == null ? 'critical' : level(k.kafka_lag, k.objectives.kafka_lag))"></span>Kafka <b class="num">{{ k.kafka_messages_per_second != null ? (k.kafka_messages_per_second | number: '1.0-1') + ' msg/s' : '—' }}</b></span>
              } @else { <span class="muted">Prometheus ne répond pas</span> }
            </div>
          }
          <span class="muted live">
            @if (summary()?.last_update; as t) { Dernier calcul {{ t | date: 'HH:mm:ss' }} } @else { En attente du flux… }
          </span>
        </div>
      </div>

      @if (error()) { <div class="error-box" role="alert">{{ error() }}</div> }

      <div class="tiles">
        <div class="card tile"><div class="label">Commandes</div><div class="value num">{{ summary()?.orders ?? '—' }}</div>
          <ng-container *ngTemplateOutlet="trendTpl; context: { $implicit: trends().orders }" />
          <div class="sub muted">{{ summary()?.orders_paid ?? 0 }} payées</div></div>
        <div class="card tile"><div class="label">Chiffre d'affaires</div><div class="value num">{{ summary()?.revenue_cents | money: summary()?.currency }}</div>
          <ng-container *ngTemplateOutlet="trendTpl; context: { $implicit: trends().revenue }" />
          <div class="sub muted">commandes payées</div></div>
        <div class="card tile"><div class="label">Panier moyen</div><div class="value num">{{ summary()?.average_basket_cents | money: summary()?.currency }}</div>
          <ng-container *ngTemplateOutlet="trendTpl; context: { $implicit: trends().basket }" />
          <div class="sub muted">sur les paiements réussis</div></div>
        <div class="card tile"><div class="label">Taux de rupture</div><div class="value num">{{ summary()?.stockout_rate ?? 0 | number: '1.0-1' }} %</div>
          <div class="trend muted" title="Le stock n'est gardé que dans son état actuel : pas d'historique à comparer">état actuel, sans historique</div>
          <div class="sub muted">produits sans stock disponible</div></div>
        <div class="card tile"><div class="label">Échecs de paiement</div><div class="value num">{{ summary()?.payment_failure_rate ?? 0 | number: '1.0-1' }} %</div>
          <ng-container *ngTemplateOutlet="trendTpl; context: { $implicit: trends().failures }" />
          <div class="sub muted">{{ summary()?.orders_failed ?? 0 }} commande(s)</div></div>
      </div>

      <ng-template #trendTpl let-t>
        @if (t) {
          <div class="trend" [class]="'trend ' + t.tone" [attr.title]="t.title">
            <span aria-hidden="true">{{ t.arrow }}</span> {{ t.text }}
          </div>
        } @else { <div class="trend muted">—</div> }
      </ng-template>

      <div class="card">
        <div class="card-head"><h2>Commandes heure par heure</h2><span class="hint">Aujourd'hui, heure de Paris</span></div>
        <app-hour-chart [data]="hours()" />
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-head stock-head">
            <h2>Stock à surveiller</h2>
            <div class="seg" role="tablist" aria-label="Type de rupture">
              <button type="button" role="tab" [attr.aria-selected]="stockTab() === 'out'" [class.on]="stockTab() === 'out'" (click)="stockTab.set('out')">
                En rupture <span class="n num">{{ outOfStock().length }}</span>
              </button>
              <button type="button" role="tab" [attr.aria-selected]="stockTab() === 'low'" [class.on]="stockTab() === 'low'" (click)="stockTab.set('low')">
                Bientôt en rupture <span class="n num">{{ nearlyOut().length }}</span>
              </button>
            </div>
          </div>
          <p class="hint tab-hint">
            @if (stockTab() === 'out') { Plus aucune pièce disponible dans l'entrepôt. } @else { Encore disponible, mais au seuil d'alerte ou en dessous. }
            Dernier mouvement en premier.
          </p>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Produit</th><th>Entrepôt</th><th class="right">Disponible</th><th class="right">Seuil</th><th class="right">Depuis</th></tr></thead>
              <tbody>
                @for (l of shownStock().slice(0, 12); track l.product_id + '-' + l.warehouse_id) {
                  <tr>
                    <td>{{ l.product_name ?? 'Produit ' + l.product_id }}</td>
                    <td>{{ l.warehouse_name }}</td>
                    <td class="right num">
                      <span class="pill" [class.critical]="l.available <= 0" [class.warning]="l.available > 0">{{ l.available <= 0 ? 0 : l.available }}</span>
                    </td>
                    <td class="right num muted">{{ l.low_threshold }}</td>
                    <td class="right num muted" [attr.title]="l.updated_at | date: 'dd/MM/yyyy HH:mm:ss'">{{ since(l.updated_at) }}</td>
                  </tr>
                } @empty {
                  <tr><td colspan="5" class="empty">{{ stockTab() === 'out' ? 'Aucun produit en rupture' : 'Aucun produit bientôt en rupture' }}</td></tr>
                }
              </tbody>
            </table>
            @if (shownStock().length > 12) { <p class="hint more">+ {{ shownStock().length - 12 }} autre(s) ligne(s)</p> }
          </div>
        </div>
        <div class="card">
          <div class="card-head"><h2>Alertes en direct</h2>
            <span class="hint">
              @for (k of alertCounts(); track k[0]) { {{ k[1] }} {{ k[0] }} · }
            </span>
          </div>
          <app-alert-list [alerts]="alerts()" [canAck]="auth.hasAny('admin', 'logistics')" (ack)="acknowledge($event)" />
        </div>
      </div>
    </section>
  `,
  styles: `
    .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 180px), 1fr)); gap: 12px; }
    .tile { display: grid; gap: 2px; }
    .label { font-size: 12px; color: var(--text-secondary); }
    .value { font-size: 26px; font-weight: 650; letter-spacing: -0.01em; }
    .sub { font-size: 12px; }
    .live { font-size: 12px; }
    .stock-head { flex-wrap: wrap; gap: 10px; }
    .seg { display: inline-flex; border: 1px solid var(--border); }
    .seg button { display: inline-flex; align-items: center; gap: 6px; padding: 6px 12px; min-height: 34px; background: none; border: 0;
      font: inherit; font-size: 13px; color: var(--text-secondary); cursor: pointer; }
    .seg button + button { border-left: 1px solid var(--border); }
    .seg button:hover { color: var(--text-primary); }
    .seg button.on { background: var(--ink-deep, #1d2a3a); color: #fff; }
    .seg button:focus-visible { outline: 2px solid var(--gold); outline-offset: 2px; }
    .seg .n { font-size: 11.5px; font-weight: 700; padding: 1px 6px; border-radius: 9px; background: color-mix(in srgb, currentColor 15%, transparent); }
    .tab-hint { margin: 0 0 8px; }
    .more { margin: 8px 0 0; }
    .trend { font-size: 12px; font-weight: 600; }
    .trend.good { color: var(--good-text); }
    .trend.bad { color: var(--critical-text); }
    .trend.flat { color: var(--text-secondary); }
    .head-right { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; }
    .obs { display: inline-flex; flex-wrap: wrap; gap: 2px 12px; padding: 3px 10px; font-size: 11.5px;
      border: 1px solid var(--border); border-radius: var(--radius); color: var(--text-secondary); cursor: default; }
    .obs .pill { padding: 0 3px 0 0; font-size: 0; gap: 0; }
    .obs b { font-weight: 650; color: var(--text-primary); }
  `,
})
export class OverviewPage {
  private readonly api = inject(ApiService);
  protected readonly auth = inject(AuthService);
  readonly summary = signal<Summary | null>(null);
  readonly hours = signal<HourPoint[]>([]);
  readonly lowStock = signal<StockLine[]>([]);
  /** 0 disponible = en rupture ; au seuil ou dessous mais > 0 = bientôt en rupture. */
  readonly outOfStock = computed(() => this.lowStock().filter((l) => l.available <= 0));
  readonly nearlyOut = computed(() => this.lowStock().filter((l) => l.available > 0));
  readonly stockTab = signal<'out' | 'low'>('out');
  readonly shownStock = computed(() => (this.stockTab() === 'out' ? this.outOfStock() : this.nearlyOut()));
  readonly alerts = signal<Alert[]>([]);
  readonly alertCounts = signal<[string, number][]>([]);
  readonly error = signal<string | null>(null);
  readonly kpis = signal<PlatformKpis | null>(null);

  readonly trends = computed(() => {
    const s = this.summary();
    const c = s?.compare;
    if (!s || !c) return { orders: null, revenue: null, basket: null, failures: null };
    return {
      orders: this.trend(s.orders, c.orders, c, true),
      revenue: this.trend(s.revenue_cents, c.revenue_cents, c, true),
      basket: this.trend(s.average_basket_cents, c.average_basket_cents, c, true),
      failures: this.trend(s.payment_failure_rate, c.payment_failure_rate, c, false, true),
    };
  });

  constructor() {
    this.load();
    const timer = setInterval(() => this.load(), REFRESH_MS);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
  }

  load(): void {
    forkJoin({ s: this.api.summary(), h: this.api.ordersPerHour(), l: this.api.lowStock(), a: this.api.alerts(25) }).subscribe({
      next: ({ s, h, l, a }) => {
        this.summary.set(s);
        this.hours.set(h);
        this.lowStock.set(l);
        this.alerts.set(a.items);
        const labels: Record<string, string> = { low_stock: 'stock', payment_failure: 'paiement', abandoned_cart: 'panier', order_spike: 'pic', payment_failure_spike: 'paiements en série', fraud_suspected: 'fraude', warehouse_saturation: 'saturation' };
        this.alertCounts.set(Object.entries(a.today_by_type).map(([k, v]) => [labels[k] ?? k, v ?? 0]));
        this.error.set(null);
      },
      error: (e) => this.error.set(errorMessage(e)),
    });
    // À part : Prometheus arrêté ne doit pas empêcher l'affichage des chiffres du jour.
    this.api.platformKpis().subscribe({ next: (k) => this.kpis.set(k), error: () => this.kpis.set(null) });
  }

  /**
   * Hausse, baisse ou stable par rapport au jour de référence.
   * Montants et volumes : écart en %, stable sous 5 %. Taux : écart en points, stable sous 0,5 point.
   * upIsGood = false pour les échecs de paiement (une hausse est une mauvaise nouvelle).
   */
  private trend(now: number, before: number, c: SummaryBaseline, upIsGood: boolean, isRate = false) {
    const ref = c.is_yesterday ? 'hier' : 'le ' + c.date.split('-').reverse().slice(0, 2).join('/');
    const title = `${ref} à ${c.until} : ${isRate ? before.toLocaleString('fr-FR') + ' %' : before.toLocaleString('fr-FR')}`;
    let delta: number;
    let text: string;
    if (isRate) {
      delta = now - before;
      text = `${delta >= 0 ? '+' : '−'}${Math.abs(delta).toLocaleString('fr-FR', { maximumFractionDigits: 1 })} pt`;
      if (Math.abs(delta) < 0.5) return { arrow: '→', text: 'stable vs ' + ref, tone: 'flat', title };
    } else if (before === 0) {
      if (now === 0) return { arrow: '→', text: 'stable vs ' + ref, tone: 'flat', title };
      return { arrow: '▲', text: 'vs 0 ' + ref, tone: upIsGood ? 'good' : 'bad', title };
    } else {
      delta = ((now - before) / before) * 100;
      if (Math.abs(delta) < 5) return { arrow: '→', text: 'stable vs ' + ref, tone: 'flat', title };
      text = `${delta >= 0 ? '+' : '−'}${Math.abs(delta).toLocaleString('fr-FR', { maximumFractionDigits: 0 })} %`;
    }
    const up = delta > 0;
    return { arrow: up ? '▲' : '▼', text: `${text} vs ${ref}`, tone: up === upIsGood ? 'good' : 'bad', title };
  }

  /** Vert sous l'objectif, orange au-delà de 80 % de l'objectif, rouge au-delà. */
  level(value: number | null, objective: number): string {
    if (value == null) return 'neutral';
    return value >= objective ? 'critical' : value >= objective * 0.8 ? 'warning' : 'good';
  }

  /** Détail Kafka en info-bulle : débit par topic et retard de lecture de Spark. */
  kafkaTitle(k: PlatformKpis): string {
    const labels: Record<string, string> = { 'order-events': 'commandes', 'clickstream-events': 'clics', 'stock-events': 'stock' };
    const topics = Object.entries(k.kafka_by_topic).map(([name, rate]) => `${labels[name] ?? name} ${rate.toLocaleString('fr-FR')}`).join(' · ');
    const lag = k.kafka_lag == null ? 'job Spark arrêté' : `retard ${k.kafka_lag} msg (objectif < ${k.objectives.kafka_lag})`;
    return `${topics} msg/s · ${lag} · 1 min`;
  }

  /** Heure si c'est aujourd'hui, date sinon. */
  since(iso: string): string {
    const d = new Date(iso);
    const today = new Date().toDateString() === d.toDateString();
    return today
      ? d.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' })
      : d.toLocaleDateString('fr-FR', { day: '2-digit', month: '2-digit' });
  }

  acknowledge(a: Alert): void {
    this.api.acknowledge(a.alert_id).subscribe({ next: () => this.load(), error: (e) => this.error.set(errorMessage(e)) });
  }
}
