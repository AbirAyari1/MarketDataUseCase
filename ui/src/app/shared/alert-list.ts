import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, input, output } from '@angular/core';
import { Alert } from '../core/models';
import { ALERT_LABELS } from './format';

@Component({
  selector: 'app-alert-list',
  imports: [DatePipe, DecimalPipe],
  template: `
    <ul class="alerts">
      @for (a of alerts(); track a.alert_id) {
        <li [class.ack]="a.acknowledged">
          <span class="pill" [class]="'pill ' + level(a)">{{ label(a) }}</span>
          <div class="body">
            <div class="title">{{ title(a) }}</div>
            <div class="meta muted">
              {{ a.event_time | date: 'HH:mm:ss' }} · détectée en {{ a.detection_delay_s | number: '1.0-1' }} s
            </div>
          </div>
          @if (canAck() && !a.acknowledged) {
            <button class="btn" type="button" (click)="ack.emit(a)">Traité</button>
          }
        </li>
      } @empty {
        <li class="empty">Aucune alerte pour le moment</li>
      }
    </ul>
  `,
  styles: `
    .alerts { list-style: none; margin: 0; padding: 0; display: grid; gap: 2px; max-height: 420px; overflow-y: auto; }
    li { display: grid; grid-template-columns: auto 1fr auto; gap: 10px; align-items: start; padding: 8px 4px; border-bottom: 1px solid var(--grid); }
    li.ack { opacity: 0.55; }
    li.empty { display: block; }
    .title { font-weight: 500; overflow-wrap: anywhere; }
    .meta { font-size: 12px; }
  `,
})
export class AlertList {
  readonly alerts = input.required<Alert[]>();
  readonly canAck = input(false);
  readonly ack = output<Alert>();

  /** Stock à 0 : c'est une rupture, pas une rupture proche. */
  private isOut(a: Alert): boolean {
    return a.alert_type === 'low_stock' && Number(a.details?.['available']) <= 0;
  }

  label(a: Alert): string {
    return this.isOut(a) ? 'En rupture' : ALERT_LABELS[a.alert_type] ?? a.alert_type;
  }

  /** Les alertes enregistrées avant la correction disent encore « Rupture proche » à 0 disponible. */
  title(a: Alert): string {
    return this.isOut(a) ? a.title.replace(/^Rupture proche/, 'En rupture').replace(/: -?\d+ disponible\(s\)$/, ': plus aucun disponible') : a.title;
  }

  level(a: Alert): string {
    return a.severity === 'critical' ? 'critical' : a.severity === 'warning' ? 'warning' : 'neutral';
  }
}
