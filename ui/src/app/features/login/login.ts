import { Component, inject, input, signal } from '@angular/core';
import { ApiService } from '../../core/api.service';
import { Product } from '../../core/models';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { AuthService } from '../../core/auth.service';
import { errorMessage } from '../../shared/format';
import { Logo } from '../../shared/logo';

@Component({
  selector: 'app-login',
  imports: [FormsModule, RouterLink, Logo],
  template: `
    <main class="wrap">
      <section class="side">
        <app-logo [size]="72" [stacked]="true" [inverse]="true" />
        <figure class="arch">
          @if (cover(); as c) {
            <img [src]="c.imageUrl" [alt]="c.name" />
            <figcaption>{{ c.name }}<span>{{ c.region }}</span></figcaption>
          }
        </figure>
        @if (cover()?.imageCredit; as cr) {
          <a class="credit" [href]="cr.source" target="_blank" rel="noopener">Photo · {{ cr.author }} · {{ cr.license }}</a>
        }
        <p class="motto">Des pièces façonnées à la main, des ateliers de la médina jusqu'à votre porte.</p>
      </section>

      <form class="panel" (ngSubmit)="submit()" #f="ngForm">
        <span class="eyebrow">{{ mode() === 'login' ? 'Espace client & équipe' : 'Nouveau client' }}</span>
        <h1>{{ mode() === 'login' ? 'Connexion' : 'Créer un compte' }}</h1>
        <p class="secondary lead">
          {{ mode() === 'login' ? 'Retrouvez vos commandes, ou accédez au tableau de bord de la maison.' : 'Un compte suffit pour commander et suivre vos commandes.' }}
        </p>
        <label class="field">Email
          <input name="email" type="email" autocomplete="username" required [(ngModel)]="email" />
        </label>
        <label class="field">Mot de passe
          <input name="password" type="password" required [(ngModel)]="password"
            [attr.autocomplete]="mode() === 'login' ? 'current-password' : 'new-password'"
            [attr.minlength]="mode() === 'register' ? 10 : null" />
        </label>
        @if (mode() === 'register') { <span class="muted small">10 caractères minimum</span> }
        @if (error()) { <div class="error-box" role="alert">{{ error() }}</div> }
        <button class="btn primary big" type="submit" [disabled]="busy() || !f.valid">
          {{ busy() ? 'Patientez…' : mode() === 'login' ? 'Se connecter' : 'Créer mon compte' }}
        </button>
        <div class="or"><span>ou</span></div>
        @if (mode() === 'login') {
          <button class="btn big" type="button" (click)="setMode('register')">Créer un compte client</button>
        } @else {
          <button class="btn big" type="button" (click)="setMode('login')">J'ai déjà un compte</button>
        }
        <a class="back" routerLink="/catalog">Parcourir le catalogue sans compte</a>
      </form>
    </main>
  `,
  styles: `
    .wrap { min-height: 100vh; display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
    .side { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 32px; padding: 48px 32px;
      background: var(--ink-deep) var(--lattice); background-size: 64px 64px; color: #f3ead6; }
    .arch { position: relative; margin: 0; width: min(320px, 80%); aspect-ratio: 3 / 4; border-radius: 999px 999px 0 0; overflow: hidden;
      outline: 1px solid var(--gold-soft); outline-offset: 8px; background: rgba(216, 193, 147, 0.08); }
    .arch img { width: 100%; height: 100%; object-fit: cover; display: block; }
    .arch figcaption { position: absolute; inset: auto 0 0 0; padding: 40px 18px 16px; background: linear-gradient(transparent, rgba(11, 15, 24, 0.85));
      font-family: var(--font-display); font-size: 17px; display: grid; gap: 2px; text-align: center; }
    .arch figcaption span { font-family: var(--font-body); font-size: 10.5px; letter-spacing: 0.22em; text-transform: uppercase; color: var(--gold-soft); }
    .credit { margin-top: -18px; font-size: 10px; color: #a99f8b; text-decoration: none; max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .motto { margin: 0; max-width: 34ch; text-align: center; font-family: var(--font-display); font-style: italic; font-size: 17px; color: #d9cfbb; }
    .panel { align-self: center; justify-self: center; width: min(400px, 100%); display: grid; gap: 16px; padding: 48px 24px; }
    .panel h1 { font-size: 40px; }
    .lead { margin: -6px 0 6px; }
    input { width: 100%; }
    .big { padding: 12px 16px; }
    .small { font-size: 12px; margin-top: -8px; }
    .or { display: flex; align-items: center; gap: 12px; color: var(--text-muted); font-size: 12px; font-style: italic; font-family: var(--font-display); }
    .or::before, .or::after { content: ''; flex: 1; height: 1px; background: var(--grid); }
    .back { font-size: 13px; text-align: center; }
    @media (max-width: 860px) {
      .wrap { grid-template-columns: 1fr; }
      .side { padding: 28px 20px; }
      .arch, .motto { display: none; }
    }
  `,
})
export class LoginPage {
  private readonly auth = inject(AuthService);
  private readonly router = inject(Router);
  /** Photo de couverture : un produit réel du catalogue (lecture publique de l'API GraphQL). */
  readonly cover = signal<Product | null>(null);
  /** Page à rouvrir après connexion (ex. /catalog pour finir une commande) — lu dans ?returnUrl= */
  readonly returnUrl = input<string>();
  email = '';
  password = '';
  readonly mode = signal<'login' | 'register'>('login');
  readonly busy = signal(false);
  readonly error = signal<string | null>(null);

  constructor() {
    inject(ApiService)
      .products({ status: 'ACTIVE' }, false)
      .subscribe({ next: (page) => this.cover.set(page.items.find((p) => p.imageUrl) ?? null), error: () => this.cover.set(null) });
  }

  setMode(mode: 'login' | 'register'): void {
    this.mode.set(mode);
    this.error.set(null);
  }

  async submit(): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    try {
      if (this.mode() === 'login') await this.auth.login(this.email.trim(), this.password);
      else await this.auth.register(this.email.trim(), this.password);
      const target = this.returnUrl();
      // seulement un chemin interne : pas de redirection ouverte vers un autre site
      await this.router.navigateByUrl(target && target.startsWith('/') && !target.startsWith('//') ? target : '/');
    } catch (e) {
      const status = (e as { status?: number }).status;
      this.error.set(
        status === 401 ? 'Email ou mot de passe incorrect.'
        : status === 409 ? 'Un compte existe déjà avec cet email : connectez-vous.'
        : status === 422 ? 'Email invalide ou mot de passe trop court (10 caractères minimum).'
        : status === 429 ? 'Trop de tentatives, patientez une minute.'
        : errorMessage(e),
      );
    } finally {
      this.busy.set(false);
    }
  }
}
