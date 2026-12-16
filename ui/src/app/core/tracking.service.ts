import { HttpClient } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { AuthService } from './auth.service';

export type ClickType = 'page_view' | 'product_view' | 'search' | 'add_to_cart' | 'remove_from_cart' | 'checkout_started' | 'purchase';

const SESSION_KEY = 'mit.visit';
const IDLE_MS = 30 * 60 * 1000; // une visite se termine après 30 min sans activité (convention de mesure d'audience)

/**
 * Suivi de navigation de la boutique → POST /api/v1/events/clicks → Kafka clickstream-events (ADR-011).
 * - Visiteurs et clients seulement : l'équipe interne (catalogue, logistique...) n'est pas suivie.
 * - Aucune identité : pas de jeton (route publique de l'intercepteur), un identifiant de visite aléatoire
 *   gardé dans le navigateur, renouvelé après 30 min d'inactivité et après un achat.
 * - Au mieux : un échec (Kafka, réseau, 429) est ignoré, la boutique n'en dépend jamais.
 */
@Injectable({ providedIn: 'root' })
export class TrackingService {
  private readonly http = inject(HttpClient);
  private readonly auth = inject(AuthService);

  track(event_type: ClickType, details: { product_id?: number; quantity?: number; search_query?: string } = {}): void {
    if (this.auth.isStaff()) return;
    const body = { session_id: this.sessionId(), event_type, device: this.device(), ...details };
    this.http.post('/api/v1/events/clicks', body).subscribe({ error: () => undefined });
  }

  /** Après un achat : la visite suivante repart avec un nouvel identifiant (un nouveau panier, une nouvelle session). */
  endVisit(): void {
    try {
      localStorage.removeItem(SESSION_KEY);
    } catch {
      /* stockage indisponible */
    }
  }

  private sessionId(): string {
    const now = Date.now();
    let visit: { id: string; last: number } | null = null;
    try {
      visit = JSON.parse(localStorage.getItem(SESSION_KEY) ?? 'null');
    } catch {
      visit = null;
    }
    if (!visit || now - visit.last > IDLE_MS) visit = { id: crypto.randomUUID(), last: now };
    visit.last = now;
    try {
      localStorage.setItem(SESSION_KEY, JSON.stringify(visit));
    } catch {
      /* stockage indisponible : un identifiant par événement, sans conséquence grave */
    }
    return visit.id;
  }

  private device(): 'mobile' | 'tablet' | 'desktop' {
    const w = window.innerWidth;
    return w < 768 ? 'mobile' : w < 1024 ? 'tablet' : 'desktop';
  }
}
