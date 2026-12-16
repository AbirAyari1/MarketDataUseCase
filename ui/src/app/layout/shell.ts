import { Component, computed, inject, signal } from '@angular/core';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { AuthService } from '../core/auth.service';
import { CartService } from '../core/cart.service';
import { Role } from '../core/models';
import { ROLE_LABELS } from '../shared/format';
import { Logo } from '../shared/logo';
import { BRAND } from '../core/brand';

interface Tab {
  path: string;
  label: string;
  /** null = visible par tous, y compris un visiteur non connecté */
  roles: Role[] | null;
}

@Component({
  selector: 'app-shell',
  imports: [RouterOutlet, RouterLink, RouterLinkActive, Logo],
  template: `
    <header class="top">
      <div class="bar">
        <a class="brand" routerLink="/" [attr.aria-label]="brand.name + ' — accueil'"><app-logo [size]="46" /></a>
        <div class="user">
          @if (!auth.isStaff()) {
            <a class="cart" routerLink="/panier" routerLinkActive="on" [attr.aria-label]="'Panier : ' + cart.count() + ' article(s)'">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5.5 8.5h13l-1.1 11h-10.8z M9 8.5V7a3 3 0 0 1 6 0v1.5" fill="none" stroke="currentColor" stroke-width="1.3" /></svg>
              <span class="cart-label">Panier</span>
              @if (cart.count()) { <span class="count num">{{ cart.count() }}</span> }
            </a>
          }
          @if (auth.isLoggedIn()) {
            <span class="who" [title]="auth.email() ?? ''">{{ roleLabel() }}</span>
          }
          <button class="icon" type="button" (click)="toggleTheme()" [attr.aria-label]="'Changer de thème (actuel : ' + (theme() === 'dark' ? 'sombre' : 'clair') + ')'">
            @if (theme() === 'dark') {
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M19 14.5A7.5 7.5 0 0 1 9.5 5a7.5 7.5 0 1 0 9.5 9.5z" fill="none" stroke="currentColor" stroke-width="1.3" /></svg>
            } @else {
              <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4" fill="none" stroke="currentColor" stroke-width="1.3" /><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M5.6 18.4L7 17M17 7l1.4-1.4" stroke="currentColor" stroke-width="1.3" /></svg>
            }
          </button>
          @if (auth.isLoggedIn()) {
            <button class="btn" type="button" (click)="auth.logout()">Déconnexion</button>
          } @else {
            <a class="btn primary" routerLink="/login">Se connecter</a>
          }
        </div>
      </div>
      <!-- Onglets sur leur propre ligne : ils ne sont jamais coupés, quelle que soit la largeur de l'écran. -->
      <nav class="tabs" aria-label="Onglets">
        <div class="tabs-in">
          @for (t of visibleTabs(); track t.label) {
            <a [routerLink]="t.path" routerLinkActive="active" ariaCurrentWhenActive="page" [routerLinkActiveOptions]="{ exact: false }">{{ t.label }}</a>
          }
        </div>
      </nav>
      <div class="frieze" aria-hidden="true"></div>
    </header>
    <router-outlet />
    <footer class="foot">
      <div class="frieze" aria-hidden="true"></div>
      <div class="foot-in">
        <app-logo [size]="34" />
        <p class="muted">Poterie de Nabeul · kilims de Kairouan · bois d'olivier de Sfax · argent de Djerba</p>
        <a class="credits" routerLink="/credits">Crédits photos</a>
      </div>
    </footer>
  `,
  styles: `
    :host { display: flex; flex-direction: column; min-height: 100vh; }
    .top { position: sticky; top: 0; z-index: 10; background: color-mix(in srgb, var(--page) 94%, transparent); backdrop-filter: blur(6px); }
    .bar { max-width: 1240px; margin: 0 auto; padding: 12px 24px 8px; display: flex; align-items: center; gap: 24px; }
    .brand { text-decoration: none; flex: none; color: inherit; }
    .tabs { border-top: 1px solid var(--grid); }
    .tabs-in { max-width: 1240px; margin: 0 auto; padding: 0 12px; display: flex; flex-wrap: wrap; gap: 4px; }
    .tabs a { position: relative; padding: 12px 14px 11px; color: var(--text-secondary); text-decoration: none; white-space: nowrap;
      font-size: 15px; font-weight: 500; }
    .tabs a:hover { color: var(--text-primary); background: color-mix(in srgb, var(--gold) 8%, transparent); }
    .tabs a:focus-visible { outline: 2px solid var(--gold); outline-offset: -2px; }
    .tabs a.active { color: var(--text-primary); font-weight: 600; }
    .tabs a.active::after { content: ''; position: absolute; left: 14px; right: 14px; bottom: 0; height: 3px; background: var(--gold); }
    .user { display: flex; align-items: center; gap: 10px; flex: none; margin-left: auto; }
    .who { font-family: var(--font-display); font-style: italic; color: var(--text-secondary); white-space: nowrap; }
    .icon, .cart { position: relative; display: grid; place-items: center; width: 36px; height: 36px; color: var(--text-primary);
      background: transparent; border: 1px solid transparent; border-radius: 50%; cursor: pointer; padding: 0; }
    .icon:hover, .cart:hover { border-color: var(--axis); }
    .icon svg, .cart svg { width: 21px; height: 21px; }
    .count { position: absolute; top: 0; right: -2px; min-width: 17px; height: 17px; padding: 0 4px; border-radius: 9px; background: var(--gold); color: #fff; font-size: 10.5px; font-weight: 700; display: grid; place-items: center; }
    .frieze { height: 14px; background: var(--frieze) repeat-x center; opacity: 0.7; border-top: 1px solid color-mix(in srgb, var(--gold) 35%, transparent); }
    .foot { margin-top: auto; }
    .foot-in { max-width: 1240px; margin: 0 auto; padding: 22px 24px 30px; display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
    .foot p { margin: 0; font-family: var(--font-display); font-style: italic; }
    .credits { font-size: 12px; color: var(--text-muted); }
    .cart { width: auto; padding: 0 12px 0 8px; gap: 6px; grid-auto-flow: column; border-radius: 18px; text-decoration: none; }
    .cart-label { font-size: 12px; font-weight: 600; letter-spacing: 0.12em; text-transform: uppercase; }
    .cart .count { position: static; }
    .cart.on { border-color: var(--gold); }
    @media (max-width: 900px) {
      .who { display: none; }
      .tabs a { padding: 10px 10px 9px; font-size: 14px; }
      .tabs a.active::after { left: 10px; right: 10px; }
    }
    @media (max-width: 520px) {
      .bar { flex-wrap: wrap; gap: 8px; padding: 10px 16px 8px; }
      .tabs-in { padding: 0 6px; }
    }
  `,
})
export class Shell {
  protected readonly auth = inject(AuthService);
  protected readonly cart = inject(CartService);
  protected readonly brand = BRAND;
  private readonly tabs: Tab[] = [
    { path: 'overview', label: "Vue d'ensemble", roles: ['admin', 'analyst', 'logistics', 'catalog_manager'] },
    { path: 'orders', label: 'Commandes', roles: ['admin', 'analyst', 'logistics'] },
    { path: 'catalog', label: 'Catalogue', roles: null },
    { path: 'orders', label: 'Mes commandes', roles: ['customer'] },
    { path: 'logistics', label: 'Logistique', roles: ['admin', 'analyst', 'logistics'] },
    { path: 'observability', label: 'Observabilité', roles: ['admin', 'analyst', 'logistics', 'catalog_manager'] },
  ];
  readonly visibleTabs = computed(() =>
    this.tabs.filter((t) => (t.roles === null ? true : t.roles.includes('customer') ? this.auth.isCustomer() : this.auth.hasAny(...t.roles))),
  );
  readonly roleLabel = computed(() => this.auth.roles().map((r) => ROLE_LABELS[r] ?? r).join(', '));
  readonly theme = signal<'light' | 'dark'>(this.initialTheme());

  private initialTheme(): 'light' | 'dark' {
    let saved: string | null = null;
    try { saved = localStorage.getItem('mit.theme'); } catch { /* indisponible */ }
    const theme = saved === 'dark' || saved === 'light' ? saved : matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    document.documentElement.dataset['theme'] = theme;
    return theme;
  }

  toggleTheme(): void {
    const next = this.theme() === 'dark' ? 'light' : 'dark';
    this.theme.set(next);
    document.documentElement.dataset['theme'] = next;
    try { localStorage.setItem('mit.theme', next); } catch { /* préférence non conservée */ }
  }
}
