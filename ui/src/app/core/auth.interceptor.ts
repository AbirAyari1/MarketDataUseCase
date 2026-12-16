import { HttpErrorResponse, HttpInterceptorFn } from '@angular/common/http';
import { inject } from '@angular/core';
import { catchError, switchMap, throwError } from 'rxjs';
import { AuthService } from './auth.service';

// Suivi des clics sans jeton : aucune identité dans le clickstream (ADR-011).
const PUBLIC = ['/api/v1/auth/login', '/api/v1/auth/refresh', '/api/v1/auth/register', '/api/v1/events/clicks'];

/** Ajoute le JWT à chaque appel ; sur 401, tente un renouvellement puis rejoue une seule fois. */
export const authInterceptor: HttpInterceptorFn = (req, next) => {
  const auth = inject(AuthService);
  if (PUBLIC.some((p) => req.url.startsWith(p))) return next(req);

  const withToken = (token: string | null) => (token ? req.clone({ setHeaders: { Authorization: `Bearer ${token}` } }) : req);

  return next(withToken(auth.token())).pipe(
    catchError((err: HttpErrorResponse) => {
      if (err.status !== 401) return throwError(() => err);
      if (!auth.canRefresh()) {
        auth.logout();
        return throwError(() => err);
      }
      return auth.refresh().pipe(
        switchMap((token) => next(withToken(token))),
        catchError((e) => {
          auth.logout();
          return throwError(() => e);
        }),
      );
    }),
  );
};
