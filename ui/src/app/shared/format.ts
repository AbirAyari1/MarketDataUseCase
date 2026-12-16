import { Pipe, PipeTransform } from '@angular/core';

/** 12345 centimes → « 123,45 € » (format monétaire français ; les anciennes commandes en TND restent en TND) */
@Pipe({ name: 'money' })
export class MoneyPipe implements PipeTransform {
  transform(cents: number | null | undefined, currency: string | null | undefined): string {
    if (cents == null || !currency) return '—';
    return new Intl.NumberFormat('fr-FR', { style: 'currency', currency, minimumFractionDigits: 2 }).format(cents / 100);
  }
}

export const STATUS_LABELS: Record<string, string> = {
  pending: 'En attente',
  paid: 'Payée',
  payment_failed: 'Paiement en échec',
  preparing: 'En préparation',
  shipped: 'Expédiée',
  delivered: 'Livrée',
  cancelled: 'Annulée',
};

/** Motif d'échec d'une commande (failure_reason) en clair. « …_UNAVAILABLE » = SERVICE injoignable, pas rupture. */
export const FAILURE_LABELS: Record<string, string> = {
  CARD_DECLINED_INSUFFICIENT_FUNDS: 'Paiement refusé : fonds insuffisants',
  CARD_REPORTED_STOLEN: 'Paiement refusé : carte signalée volée',
  CARD_UNKNOWN: 'Paiement refusé : carte inconnue',
  PAYMENT_REFUSED: 'Paiement refusé',
  INSUFFICIENT_STOCK: 'Rupture de stock : quantité demandée non disponible',
  PRODUCT_NOT_FOUND: 'Produit inconnu du service Stock',
  STOCK_UNAVAILABLE: 'Service Stock injoignable au moment de la commande (panne) : annulée, rien réservé ni payé',
  PAYMENT_UNAVAILABLE: 'Service Paiement injoignable au moment de la commande (panne) : annulée, stock rendu',
  DEADLINE_EXCEEDED: 'Délai de paiement dépassé : annulée, stock rendu',
};

export function failureLabel(reason: string | null | undefined): string {
  return reason ? (FAILURE_LABELS[reason] ?? reason) : '';
}

export const ALERT_LABELS: Record<string, string> = {
  low_stock: 'Rupture proche',
  payment_failure: 'Échec de paiement',
  payment_failure_spike: 'Échecs de paiement en série',
  fraud_suspected: 'Fraude suspectée',
  order_spike: 'Pic de commandes',
  abandoned_cart: 'Panier abandonné',
  warehouse_saturation: 'Saturation entrepôt',
};

export const ROLE_LABELS: Record<string, string> = {
  admin: 'Administrateur',
  catalog_manager: 'Équipe catalogue',
  analyst: 'Analyste BI',
  logistics: 'Logistique',
  service_account: 'Compte technique',
  customer: 'Client',
};

export function errorMessage(err: unknown): string {
  const e = err as { status?: number; error?: { message?: string; code?: string } };
  if (e?.status === 403) return 'Votre rôle ne permet pas cette action (403).';
  if (e?.status === 0) return 'Plateforme injoignable : la gateway (port 8090) est-elle lancée ?';
  return e?.error?.message ?? 'Erreur inattendue';
}

/** dimensions_cm → « dimensions (cm) » : clés MongoDB rendues lisibles, sans liste écrite à la main. */
export function attributeLabel(key: string): string {
  const m = key.match(/^(.*)_(cm|g|l|ml|w|pct|m2)$/);
  const units: Record<string, string> = { cm: 'cm', g: 'g', l: 'L', ml: 'mL', w: 'W', pct: '%', m2: 'm²' };
  const base = (m ? m[1] : key).replace(/_/g, ' ');
  return m ? `${base} (${units[m[2]]})` : base;
}

export function attributeValue(v: unknown): string {
  if (Array.isArray(v)) return v.join(', ');
  if (typeof v === 'boolean') return v ? 'oui' : 'non';
  return typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v);
}
