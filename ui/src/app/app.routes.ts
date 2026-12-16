import { Routes } from '@angular/router';
import { homeRedirect, roleGuard } from './core/guards';

const STAFF = ['admin', 'analyst', 'logistics', 'catalog_manager'] as const;

export const routes: Routes = [
  { path: 'login', loadComponent: () => import('./features/login/login').then((m) => m.LoginPage) },
  {
    // Le cadre est public : un visiteur consulte le catalogue sans compte ; chaque écran interne a sa garde.
    path: '',
    loadComponent: () => import('./layout/shell').then((m) => m.Shell),
    children: [
      { path: '', pathMatch: 'full', redirectTo: homeRedirect },
      {
        path: 'overview',
        title: "Vue d'ensemble",
        canActivate: [roleGuard(...STAFF)],
        loadComponent: () => import('./features/overview/overview').then((m) => m.OverviewPage),
      },
      {
        path: 'orders',
        title: 'Commandes',
        // customer : l'API ne lui renvoie que ses propres commandes
        canActivate: [roleGuard('admin', 'analyst', 'logistics', 'customer')],
        loadComponent: () => import('./features/orders/orders').then((m) => m.OrdersPage),
      },
      {
        path: 'catalog',
        title: 'Catalogue',
        loadComponent: () => import('./features/catalog/catalog').then((m) => m.CatalogPage),
      },
      {
        path: 'catalog/:id',
        title: 'Produit',
        loadComponent: () => import('./features/product/product').then((m) => m.ProductPage),
      },
      {
        path: 'panier',
        title: 'Panier',
        loadComponent: () => import('./features/cart/cart').then((m) => m.CartPage),
      },
      {
        path: 'credits',
        title: 'Crédits photos',
        loadComponent: () => import('./features/credits/credits').then((m) => m.CreditsPage),
      },
      {
        path: 'logistics',
        title: 'Logistique',
        canActivate: [roleGuard('admin', 'analyst', 'logistics')],
        loadComponent: () => import('./features/logistics/logistics').then((m) => m.LogisticsPage),
      },
      {
        path: 'observability',
        title: 'Observabilité',
        canActivate: [roleGuard(...STAFF)],
        loadComponent: () => import('./features/observability/observability').then((m) => m.ObservabilityPage),
      },
    ],
  },
  { path: '**', redirectTo: '' },
];
