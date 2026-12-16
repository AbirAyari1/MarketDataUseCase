import { Component, ElementRef, OnDestroy, afterNextRender, computed, input, signal } from '@angular/core';
import { HourPoint } from '../core/models';

interface Bar {
  hour: number;
  x: number;
  w: number;
  paidY: number;
  paidH: number;
  failedY: number;
  failedH: number;
  point: HourPoint;
}

/**
 * Commandes par heure : barres empilées (payées / paiement en échec), une seule échelle.
 * Marques fines, extrémité arrondie 4 px, écart de 2 px entre segments, grille discrète,
 * légende toujours visible (2 séries), infobulle au survol, vue tableau accessible.
 */
@Component({
  selector: 'app-hour-chart',
  template: `
    <div class="legend" aria-hidden="true">
      <span><i class="sw s1"></i>Payées</span>
      <span><i class="sw s2"></i>Paiement en échec</span>
      <button class="btn link" type="button" (click)="showTable.set(!showTable())">{{ showTable() ? 'Voir le graphique' : 'Voir le tableau' }}</button>
    </div>
    @if (!showTable()) {
      <div class="plot" (mouseleave)="hover.set(null)">
        <svg [attr.width]="width()" [attr.height]="height" role="img" [attr.aria-label]="ariaLabel()">
          @for (t of ticks(); track t.value) {
            <line class="grid" [attr.x1]="padL" [attr.x2]="width() - padR" [attr.y1]="t.y" [attr.y2]="t.y" />
            <text class="tick" [attr.x]="padL - 6" [attr.y]="t.y + 4" text-anchor="end">{{ t.value }}</text>
          }
          <line class="base" [attr.x1]="padL" [attr.x2]="width() - padR" [attr.y1]="baseY" [attr.y2]="baseY" />
          @for (b of bars(); track b.hour) {
            @if (b.paidH > 0) { <path class="s1" [attr.d]="segment(b.x, b.paidY, b.w, b.paidH, b.failedH === 0)" /> }
            @if (b.failedH > 0) { <path class="s2" [attr.d]="segment(b.x, b.failedY, b.w, b.failedH, true)" /> }
            <rect class="hit" [attr.x]="b.x - step() * 0.15" [attr.y]="padT" [attr.width]="step()" [attr.height]="baseY - padT"
                  (mouseenter)="hover.set(b)" (focus)="hover.set(b)" tabindex="-1" />
            @if (b.hour % 3 === 0) {
              <text class="tick" [attr.x]="b.x + b.w / 2" [attr.y]="baseY + 16" text-anchor="middle">{{ b.hour }}h</text>
            }
          }
          @if (hover(); as h) {
            <rect class="hl" [attr.x]="h.x - 2" [attr.y]="padT" [attr.width]="h.w + 4" [attr.height]="baseY - padT" />
          }
        </svg>
        @if (hover(); as h) {
          <div class="tip" [style.left.px]="tipLeft(h)">
            <strong>{{ h.hour }}h – {{ h.hour + 1 }}h</strong>
            <div><i class="sw s1"></i>Payées <b class="num">{{ h.point.paid }}</b></div>
            <div><i class="sw s2"></i>Échec <b class="num">{{ h.point.failed }}</b></div>
            <div class="muted">Créées : <span class="num">{{ h.point.orders }}</span></div>
          </div>
        }
      </div>
    } @else {
      <div class="table-wrap">
        <table>
          <thead><tr><th>Heure</th><th class="right">Créées</th><th class="right">Payées</th><th class="right">Échec</th></tr></thead>
          <tbody>
            @for (p of nonEmpty(); track p.hour) {
              <tr><td>{{ p.hour }}h</td><td class="right num">{{ p.orders }}</td><td class="right num">{{ p.paid }}</td><td class="right num">{{ p.failed }}</td></tr>
            } @empty { <tr><td colspan="4" class="empty">Aucune commande aujourd'hui</td></tr> }
          </tbody>
        </table>
      </div>
    }
  `,
  styles: `
    :host { display: block; }
    .legend { display: flex; gap: 16px; align-items: center; flex-wrap: wrap; font-size: 12px; color: var(--text-secondary); margin-bottom: 8px; }
    .legend span { display: inline-flex; align-items: center; gap: 6px; }
    .sw { display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 4px; vertical-align: -1px; }
    .sw.s1, path.s1 { background: var(--series-1); fill: var(--series-1); }
    .sw.s2, path.s2 { background: var(--series-2); fill: var(--series-2); }
    .btn.link { margin-left: auto; border: 0; background: none; color: var(--accent); padding: 0; font-size: 12px; }
    .plot { position: relative; }
    svg { display: block; overflow: visible; }
    .grid { stroke: var(--grid); stroke-width: 1; }
    .base { stroke: var(--axis); stroke-width: 1; }
    .tick { fill: var(--text-muted); font-size: 11px; font-variant-numeric: tabular-nums; }
    .hit { fill: transparent; }
    .hl { fill: var(--text-primary); opacity: 0.05; pointer-events: none; }
    .tip { position: absolute; top: 0; pointer-events: none; background: var(--surface-1); border: 1px solid var(--border); border-radius: 8px;
           padding: 8px 10px; font-size: 12px; box-shadow: 0 4px 12px rgba(0,0,0,.12); min-width: 140px; display: grid; gap: 2px; }
    .tip b { float: right; margin-left: 12px; }
  `,
})
export class HourChart implements OnDestroy {
  readonly data = input.required<HourPoint[]>();
  readonly height = 220;
  readonly padL = 36;
  readonly padR = 8;
  readonly padT = 8;
  readonly baseY = this.height - 24;
  readonly width = signal(640);
  readonly hover = signal<Bar | null>(null);
  readonly showTable = signal(false);
  private observer?: ResizeObserver;

  constructor(host: ElementRef<HTMLElement>) {
    afterNextRender(() => {
      this.observer = new ResizeObserver((entries) => this.width.set(Math.max(280, Math.floor(entries[0].contentRect.width))));
      this.observer.observe(host.nativeElement);
    });
  }

  ngOnDestroy(): void {
    this.observer?.disconnect();
  }

  readonly max = computed(() => {
    const m = Math.max(0, ...this.data().map((d) => d.paid + d.failed));
    if (m <= 5) return 5;
    const mag = 10 ** Math.floor(Math.log10(m));
    return Math.ceil(m / mag) * mag;
  });
  readonly step = computed(() => (this.width() - this.padL - this.padR) / 24);
  readonly ticks = computed(() => {
    const max = this.max();
    return [0, 0.5, 1].map((f) => ({ value: Math.round(max * f), y: this.baseY - f * (this.baseY - this.padT) }));
  });
  readonly bars = computed<Bar[]>(() => {
    const scale = (this.baseY - this.padT) / this.max();
    const step = this.step();
    const w = Math.max(3, Math.min(18, step * 0.7));
    return this.data().map((p) => {
      const x = this.padL + p.hour * step + (step - w) / 2;
      const paidH = p.paid * scale;
      const failedH = p.failed * scale;
      const gap = paidH > 0 && failedH > 0 ? 2 : 0; // écart de 2 px entre segments empilés
      return { hour: p.hour, x, w, paidH, paidY: this.baseY - paidH, failedH: Math.max(0, failedH - gap), failedY: this.baseY - paidH - failedH, point: p };
    });
  });
  readonly nonEmpty = computed(() => this.data().filter((d) => d.orders + d.paid + d.failed > 0));
  readonly ariaLabel = computed(() => {
    const total = this.data().reduce((s, d) => s + d.paid, 0);
    const failed = this.data().reduce((s, d) => s + d.failed, 0);
    return `Commandes par heure aujourd'hui : ${total} payées, ${failed} en échec de paiement.`;
  });

  /** Barre ancrée à la base, coin arrondi de 4 px seulement à l'extrémité haute (top=true). */
  segment(x: number, y: number, w: number, h: number, top: boolean): string {
    const r = top ? Math.min(4, w / 2, h) : 0;
    return `M${x},${y + h} L${x},${y + r} Q${x},${y} ${x + r},${y} L${x + w - r},${y} Q${x + w},${y} ${x + w},${y + r} L${x + w},${y + h} Z`;
  }

  tipLeft(b: Bar): number {
    return Math.min(Math.max(0, b.x + b.w + 8), this.width() - 160);
  }
}
