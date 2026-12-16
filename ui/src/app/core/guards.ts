import { inject } from '@angular/core';
import { CanActivateFn, RedirectFunction, Router } from '@angular/router';
import { AuthService } from './auth.service';
import { Role } from './models';

function toLogin(returnUrl: string) {
  return inject(Router).createUrlTree(['/login'], { queryParams: { returnUrl } });
}

export const authGuard: CanActivateFn = (_route, state) => (inject(AuthService).isLoggedIn() ? true : toLogin(state.url));

/**
 * Masque un écran aux rôles qui n'y ont pas droit (le vrai contrôle reste côté API : 401 / 403).
 * Visiteur non connecté → page de connexion ; connecté sans le rôle → page d'accueil de son profil.
 */
export const roleGuard =
  (...roles: Role[]): CanActivateFn =>
  (_route, state) => {
    const auth = inject(AuthService);
    if (!auth.isLoggedIn()) return toLogin(state.url);
    return auth.hasAny(...roles) ? true : inject(Router).parseUrl('/');
  };

/** Accueil : tableau de bord pour l'équipe interne, boutique (catalogue public) pour tous les autres. */
export const homeRedirect: RedirectFunction = () => (inject(AuthService).isStaff() ? 'overview' : 'catalog');
