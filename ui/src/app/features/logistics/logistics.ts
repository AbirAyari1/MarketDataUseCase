import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, DestroyRef, inject, signal } from '@angular/core';
import { forkJoin } from 'rxjs';
import { ApiService } from '../../core/api.service';
import { AuthService } from '../../core/auth.service';
import { Alert, WarehouseFill } from '../../core/models';
import { AlertList } from '../../shared/alert-list';
import { errorMessage } from '../../shared/format';

@Component({
  selector: 'app-logistics',
  imports: [AlertList, DecimalPipe, DatePipe],
  template: `
    <section class="page">
      <div class="page-head">
        <div><h1>Logistique</h1><p>Flux stock-events (Kafka, partitionné par entrepôt) → Spark → taux de remplissage, alerte au-dessus de {{ threshold() }} %</p></div>
      </div>
      @if (error()) { <div class="error-box" role="alert">{{ error() }}</div> }

      <div class="warehouses">
        @for (w of warehouses(); track w.id) {
          <article class="card wh">
            <div class="card-head">
              <h2>{{ w.name }}</h2>
              <span class="pill" [class.warning]="w.status === 'near_saturation'" [class.good]="w.status === 'normal'">
                {{ w.status === 'near_saturation' ? 'Saturation proche' : 'Normal' }}</span>
            </div>
            <div class="rate num">{{ w.fill_rate | number: '1.0-1' }} %</div>
            <div class="meter" role="meter" [attr.aria-valuenow]="w.fill_rate" aria-valuemin="0" aria-valuemax="100" [attr.aria-label]="'Remplissage ' + w.name">
              <div class="fill" [class.over]="w.fill_rate > threshold()" [style.width.%]="min(w.fill_rate, 100)"></div>
              <div class="mark" [style.left.%]="threshold()" title="Seuil d'alerte"></div>
            </div>
            <dl>
              <dt>Unités stockées</dt><dd class="num">{{ w.used_units }} / {{ w.capacity_units }}</dd>
              <dt>Réservées</dt><dd class="num">{{ w.reserved_units }}</dd>
              <dt>Lignes sous le seuil</dt><dd class="num">{{ w.low_stock_lines }} / {{ w.stock_lines }}</dd>
              <dt>Dernier événement</dt><dd class="num">{{ w.last_event | date: 'HH:mm:ss' }}</dd>
            </dl>
          </article>
        } @empty { <div class="card empty">En attente des premiers événements de stock (lancer le job Spark)</div> }
      </div>

      <div class="card">
        <div class="card-head"><h2>Alertes logistiques</h2><span class="hint">rupture proche · saturation d'entrepôt</span></div>
        <app-alert-list [alerts]="alerts()" [canAck]="auth.hasAny('admin', 'logistics')" (ack)="ack($event)" />
      </div>
      <p class="muted small">Source : {{ source() }}</p>
    </section>
  `,
  styles: `
    .warehouses { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 260px), 1fr)); gap: 12px; }
    .wh { display: grid; gap: 10px; }
    .rate { font-size: 28px; font-weight: 650; }
    .meter { position: relative; height: 10px; border-radius: 999px; background: var(--surface-2); overflow: visible; }
    .fill { height: 100%; border-radius: 999px; background: var(--series-1); }
    .fill.over { background: var(--status-warning); }
    .mark { position: absolute; top: -3px; bottom: -3px; width: 2px; background: var(--text-secondary); }
    dl { display: grid; grid-template-columns: 1fr auto; gap: 4px 12px; margin: 0; font-size: 13px; }
    dt { color: var(--text-secondary); }
    dd { margin: 0; text-align: right; }
    .small { font-size: 12px; }
  `,
})
export class LogisticsPage {
  private readonly api = inject(ApiService);
  protected readonly auth = inject(AuthService);
  readonly warehouses = signal<WarehouseFill[]>([]);
  readonly alerts = signal<Alert[]>([]);
  readonly threshold = signal(90);
  readonly source = signal('');
  readonly error = signal<string | null>(null);

  constructor() {
    this.load();
    const timer = setInterval(() => this.load(), 5000);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
  }

  min(a: number, b: number): number {
    return Math.min(a, b);
  }

  load(): void {
    forkJoin({ w: this.api.warehouses(), low: this.api.alerts(15, 'low_stock'), sat: this.api.alerts(10, 'warehouse_saturation') }).subscribe({
      next: ({ w, low, sat }) => {
        this.warehouses.set(w.items);
        this.threshold.set(w.threshold_pct);
        this.source.set(w.source);
        this.alerts.set([...sat.items, ...low.items].sort((a, b) => b.event_time.localeCompare(a.event_time)));
        this.error.set(null);
      },
      error: (e) => this.error.set(errorMessage(e)),
    });
  }

  ack(a: Alert): void {
    this.api.acknowledge(a.alert_id).subscribe({ next: () => this.load(), error: (e) => this.error.set(errorMessage(e)) });
  }
}
