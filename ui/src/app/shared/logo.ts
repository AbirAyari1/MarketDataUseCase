import { Component, input } from '@angular/core';
import { BRAND } from '../core/brand';

/**
 * Monogramme Qallaline : étoile à huit branches en ruban (deux carrés entrelacés, motif des carreaux de la
 * médina de Tunis) dans un double cercle d'or, avec l'initiale en capitale de titrage. Tracé au trait fin.
 * Le ruban est obtenu par deux traits superposés (large en or, fin couleur du fond) : aucune image externe.
 */
@Component({
  selector: 'app-logo',
  template: `
    <span class="logo" [class.stacked]="stacked()" [class.inverse]="inverse()">
      <svg class="mark" viewBox="0 0 64 64" [style.width.px]="size()" [style.height.px]="size()" role="img" [attr.aria-label]="brand.name">
        <circle cx="32" cy="32" r="30.5" class="ring" stroke-width="1" />
        <circle cx="32" cy="32" r="27.5" class="ring" stroke-width=".6" />
        <g class="ribbon">
          <path d="M16 16H48V48H16Z" class="band" />
          <path d="M32 9.4L54.6 32 32 54.6 9.4 32Z" class="band" />
          <path d="M16 16H48V48H16Z" class="gap" />
          <path d="M32 9.4L54.6 32 32 54.6 9.4 32Z" class="gap" />
        </g>
        <circle cx="32" cy="32" r="10.5" class="disc" />
        <text x="32" y="37.6" text-anchor="middle" class="initial">{{ brand.name[0] }}</text>
      </svg>
      @if (withText()) {
        <span class="words">
          <span class="name">{{ brand.name }}</span>
          <span class="tag">{{ brand.tagline }}</span>
        </span>
      }
    </span>
  `,
  styles: `
    .logo { display: inline-flex; align-items: center; gap: 14px; color: var(--text-primary); --bg: var(--page); }
    .logo.stacked { flex-direction: column; gap: 10px; text-align: center; }
    .mark { display: block; flex: none; overflow: visible; }
    .ring { fill: none; stroke: var(--gold); }
    .band { fill: none; stroke: var(--gold); stroke-width: 3.4; stroke-linejoin: miter; }
    .gap { fill: none; stroke: var(--bg); stroke-width: 1.3; stroke-linejoin: miter; }
    .disc { fill: var(--bg); stroke: var(--gold); stroke-width: 1; }
    .initial { font-family: var(--font-display); font-size: 16px; font-weight: 600; fill: currentColor; }
    .words { display: grid; gap: 3px; line-height: 1; }
    .name { font-family: var(--font-display); font-size: 20px; font-weight: 600; letter-spacing: 0.34em; text-transform: uppercase; margin-right: -0.34em; }
    .tag { font-family: var(--font-display); font-style: italic; font-size: 12.5px; color: var(--text-muted); letter-spacing: 0.02em; }
    .inverse { color: #f3ead6; --bg: var(--ink-deep); }
    .inverse .tag { color: var(--gold-soft); }
  `,
})
export class Logo {
  protected readonly brand = BRAND;
  readonly size = input(44);
  readonly withText = input(true);
  /** Monogramme au-dessus du nom (page de connexion). */
  readonly stacked = input(false);
  /** Version pour fond indigo. */
  readonly inverse = input(false);
}
