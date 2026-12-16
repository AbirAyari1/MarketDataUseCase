import { Component, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { ApiService } from '../../core/api.service';
import { Product } from '../../core/models';
import { errorMessage } from '../../shared/format';

/**
 * Crédits photos. Les photos viennent de Wikimedia Commons sous licence libre : CC BY et CC BY-SA imposent de
 * citer l'auteur et la licence. Ils sont regroupés ici (lien en pied de page) plutôt que sous chaque photo.
 */
@Component({
  selector: 'app-credits',
  imports: [RouterLink],
  template: `
    <section class="page">
      <div class="page-head"><div><span class="eyebrow">Mentions</span><h1>Crédits photos</h1>
        <p>Photos sous licence libre (Wikimedia Commons). Merci à leurs auteurs.</p></div></div>
      @if (error()) { <div class="error-box" role="alert">{{ error() }}</div> }
      <ul class="card list">
        @for (p of items(); track p.productId) {
          <li>
            <a [routerLink]="['/catalog', p.productId]">{{ p.name }}</a>
            <span>{{ p.imageCredit!.author }}</span>
            <span class="muted">{{ p.imageCredit!.license }}</span>
            <a class="src" [href]="p.imageCredit!.source" target="_blank" rel="noopener">Source</a>
          </li>
        }
      </ul>
    </section>
  `,
  styles: `
    .list { list-style: none; margin: 0; padding: 4px 20px; }
    .list li { display: grid; grid-template-columns: minmax(0, 1.2fr) minmax(0, 1.2fr) 120px 60px; gap: 16px; padding: 10px 0; border-bottom: 1px solid var(--grid); font-size: 13px; }
    .list li:last-child { border-bottom: 0; }
    .list a { color: var(--text-primary); }
    .src { text-align: right; }
    @media (max-width: 700px) { .list li { grid-template-columns: 1fr; gap: 2px; } .src { text-align: left; } }
  `,
})
export class CreditsPage {
  readonly items = signal<Product[]>([]);
  readonly error = signal<string | null>(null);

  constructor() {
    inject(ApiService).photoCredits().subscribe({ next: (p) => this.items.set(p), error: (e) => this.error.set(errorMessage(e)) });
  }
}
