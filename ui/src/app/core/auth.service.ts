import { HttpClient } from '@angular/common/http';
import { Injectable, computed, inject, signal } from '@angular/core';
import { Router } from '@angular/router';
import { Observable, firstValueFrom, map, shareReplay, tap } from 'rxjs';
import { CurrentUser, Role, STAFF_ROLES, TokenPair } from './models';

/**
 * Authentification : JWT (15 min) + jeton de renouvellement, gardés en sessionStorage
 * (effacés à la fermeture de l'onglet). Le jeton ne contient ni email ni adresse : on lit
 * seulement sub, roles et exp. Le contrôle réel est fait par la gateway et chaque service.
 */
const ACCESS = 'mit.access';
const REFRESH = 'mit.refresh';

interface Claims {
  sub: string;
  roles: Role[];
  exp: number;
}

function decode(token: string | null): Claims | null {
  if (!token) return null;
  try {
    const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    return JSON.parse(atob(payload)) as Claims;
  } catch {
    return null;
  }
}

function read(key: string): string | null {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

function write(key: string, value: string | null): void {
  try {
    if (value) sessionStorage.setItem(key, value);
    else sessionStorage.removeItem(key);
  } catch {
    /* stockage indisponible : la session ne survivra pas au rechargement */
  }
}

@Injectable({ providedIn: 'root' })
export class AuthService {
  private readonly http = inject(HttpClient);
  private readonly router = inject(Router);

  private readonly accessToken = signal<string | null>(read(ACCESS));
  readonly email = signal<string | null>(read('mit.email'));
  private refreshing$: Observable<string> | null = null;

  readonly claims = computed(() => decode(this.accessToken()));
  readonly roles = computed<Role[]>(() => this.claims()?.roles ?? []);
  readonly isLoggedIn = computed(() => {
    const c = this.claims();
    return !!c && (c.exp * 1000 > Date.now() || !!read(REFRESH));
  });
  /** Équipe interne : tableau de bord. Les autres (visiteur, client) arrivent sur la boutique. */
  readonly isStaff = computed(() => this.roles().some((r) => STAFF_ROLES.includes(r)));
  readonly isCustomer = computed(() => this.roles().includes('customer') && !this.isStaff());

  token(): string | null {
    return this.accessToken();
  }

  hasAny(...roles: Role[]): boolean {
    return this.roles().some((r) => roles.includes(r));
  }

  async login(email: string, password: string): Promise<void> {
    const tokens = await firstValueFrom(this.http.post<TokenPair>('/api/v1/auth/login', { email, password }));
    this.store(tokens);
    this.email.set(email);
    write('mit.email', email);
  }

  /** Inscription client : le serveur impose le rôle customer et renvoie directement les jetons. */
  async register(email: string, password: string): Promise<void> {
    const tokens = await firstValueFrom(this.http.post<TokenPair>('/api/v1/auth/register', { email, password }));
    this.store(tokens);
    this.email.set(email);
    write('mit.email', email);
  }

  /** Un seul renouvellement en vol, partagé par toutes les requêtes qui reçoivent un 401. */
  refresh(): Observable<string> {
    if (!this.refreshing$) {
      this.refreshing$ = this.http.post<TokenPair>('/api/v1/auth/refresh', { refresh_token: read(REFRESH) }).pipe(
        tap((t) => this.store(t)),
        map((t) => t.access_token),
        tap({ finalize: () => (this.refreshing$ = null) }),
        shareReplay(1),
      );
    }
    return this.refreshing$;
  }

  canRefresh(): boolean {
    return !!read(REFRESH);
  }

  logout(): void {
    const wasStaff = this.isStaff();
    this.accessToken.set(null);
    this.email.set(null);
    write(ACCESS, null);
    write(REFRESH, null);
    write('mit.email', null);
    this.router.navigateByUrl(wasStaff ? '/login' : '/catalog');
  }

  me(): Observable<CurrentUser> {
    return this.http.get<CurrentUser>('/api/v1/auth/me');
  }

  private store(tokens: TokenPair): void {
    this.accessToken.set(tokens.access_token);
    write(ACCESS, tokens.access_token);
    if (tokens.refresh_token) write(REFRESH, tokens.refresh_token);
  }
}
