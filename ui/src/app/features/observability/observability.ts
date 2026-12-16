import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { ApiService } from '../../core/api.service';
import { AuthService } from '../../core/auth.service';
import { BatchEngineState, BatchJob, BatchRun, ServiceHealth } from '../../core/models';
import { errorMessage } from '../../shared/format';

const LABELS: Record<string, string> = {
  'api-gateway': 'API gateway (NGINX)',
  'auth-service': 'Authentification',
  'orders-service': 'Commandes',
  'inventory-service': 'Stock',
  'payment-service': 'Paiement',
  'catalog-service': 'Catalogue',
  'recommendation-service': 'Recommandations (Neo4j)',
  'batch-engine': 'Moteur batch',
  'kafka-pipeline': 'Pipeline Kafka / Spark',
};

const RUN_LABELS: Record<string, [string, string]> = {
  running: ['En cours', 'neutral'],
  succeeded: ['Réussi', 'good'],
  failed: ['Échec', 'critical'],
  timeout: ['Délai dépassé', 'critical'],
  skipped: ['Ignoré', 'warning'],
};

const STATE_LABELS: Record<string, string> = {
  idle: 'En attente',
  queued: 'En file',
  running: 'En cours',
  retry_scheduled: 'Nouvel essai planifié',
};

@Component({
  selector: 'app-observability',
  imports: [DecimalPipe, DatePipe],
  template: `
    <section class="page">
      <div class="page-head">
        <div><h1>Observabilité plateforme</h1><p>Santé des services — historique des métriques et alertes dans Grafana</p></div>
        <a class="btn" href="http://127.0.0.1:3000/d/qallaline-plateforme" target="_blank" rel="noopener">Ouvrir Grafana ↗</a>
      </div>
      @if (error()) { <div class="error-box" role="alert">{{ error() }}</div> }
      <div class="card">
        <div class="table-wrap">
          <table>
            <thead><tr><th>Service</th><th>Statut</th><th class="right">Temps de réponse</th><th class="right">Fraîcheur des données</th><th class="right">Lag Kafka</th></tr></thead>
            <tbody>
              @for (s of services(); track s.service) {
                <tr>
                  <td>{{ label(s.service) }}</td>
                  <td><span class="pill" [class.good]="s.status === 'ok'" [class.critical]="s.status !== 'ok'">{{ s.status === 'ok' ? 'OK' : 'Dégradé' }}</span></td>
                  <td class="right num">{{ s.latency_ms != null ? (s.latency_ms | number: '1.0-1') + ' ms' : '—' }}</td>
                  <td class="right num">{{ s.freshness_s != null ? (s.freshness_s | number: '1.0-0') + ' s' : '—' }}</td>
                  <td class="right num">{{ s.kafka_lag != null ? (s.kafka_lag | number) + ' msg' : '—' }}</td>
                </tr>
              }
            </tbody>
          </table>
        </div>
      </div>
      <p class="muted small">Contrôle toutes les 5 s. Un service est « dégradé » s'il ne répond pas ou répond en plus de 500 ms ;
        le pipeline l'est si le job Spark ne répond pas, si son retard sur Kafka atteint 1000 messages ou si des messages
        attendent sans micro-batch depuis 2 minutes. Prometheus applique les mêmes règles et déclenche l'alerte « service dégradé ».</p>

      @if (canSeeBatch) {
        <div class="card batch">
          <div class="card-head">
            <h2>Traitements par lots</h2>
            <span class="hint">
              @if (batch(); as b) {
                {{ b.running ? 'en cours : ' + b.running : 'aucun job en cours' }}
                @if (b.queued.length) { · en file : {{ b.queued.join(', ') }} }
                · RAM libre {{ b.free_memory_mb | number }} Mo
              }
            </span>
          </div>
          @if (batchError()) { <div class="error-box" role="alert">{{ batchError() }}</div> }
          @if (notice()) { <p class="notice" role="status">{{ notice() }}</p> }
          <div class="table-wrap">
            <table>
              <thead><tr><th>Job</th><th>Planification</th><th>État</th><th>Dernière exécution</th><th>Prochaine</th>@if (isAdmin) { <th></th> }</tr></thead>
              <tbody>
                @for (j of batch()?.jobs ?? []; track j.id) {
                  <tr>
                    <td><strong>{{ j.id }}</strong>@if (j.spark) { <span class="tag">Spark</span> }<div class="muted small">{{ j.description }}</div></td>
                    <td class="num">{{ j.schedule }}</td>
                    <td>{{ stateLabel(j.state) }}</td>
                    <td>
                      @if (j.last_run; as r) {
                        <span [class]="'pill ' + runClass(r)">{{ runLabel(r) }}</span>
                        <div class="muted small num">{{ r.started_at | date: 'dd/MM HH:mm' }} · {{ r.duration_s != null ? (r.duration_s | number: '1.0-1') + ' s' : '…' }}</div>
                      } @else { <span class="muted">jamais</span> }
                    </td>
                    <td class="num">{{ j.next_run_at ? (j.next_run_at | date: 'dd/MM HH:mm') : (j.after ? 'après ' + j.after : '—') }}</td>
                    @if (isAdmin) {
                      <td class="right"><button class="btn" type="button" (click)="run(j)" [disabled]="j.state === 'running' || j.state === 'queued'">Lancer</button></td>
                    }
                  </tr>
                }
              </tbody>
            </table>
          </div>

          <h3>Dernières exécutions</h3>
          <div class="table-wrap">
            <table>
              <thead><tr><th>#</th><th>Job</th><th>Déclencheur</th><th>Statut</th><th>Début</th><th class="right">Durée</th><th>Résumé</th>@if (isAdmin) { <th></th> }</tr></thead>
              <tbody>
                @for (r of runs(); track r.id) {
                  <tr>
                    <td class="num">{{ r.id }}</td>
                    <td>{{ r.job_id }}</td>
                    <td class="muted">{{ triggerLabel(r) }}</td>
                    <td><span [class]="'pill ' + runClass(r)">{{ runLabel(r) }}</span></td>
                    <td class="num">{{ r.started_at | date: 'dd/MM HH:mm:ss' }}</td>
                    <td class="right num">{{ r.duration_s != null ? (r.duration_s | number: '1.0-1') + ' s' : '…' }}</td>
                    <td class="summary" [title]="r.message ?? ''">{{ r.message ?? '' }}</td>
                    @if (isAdmin) { <td class="right"><button class="btn" type="button" (click)="openLog(r)">Journal</button></td> }
                  </tr>
                } @empty {
                  <tr><td colspan="8" class="empty">Aucune exécution enregistrée</td></tr>
                }
              </tbody>
            </table>
          </div>

          @if (log(); as l) {
            <div class="log">
              <div class="card-head"><h3>Journal de l'exécution {{ l.run_id }} — {{ l.job_id }}</h3><button class="btn" type="button" (click)="log.set(null)">Fermer</button></div>
              <pre>{{ l.lines.join('\n') }}</pre>
            </div>
          }
          <p class="muted small">Le moteur lance un job à la fois, rattrape les exécutions manquées quand la machine était éteinte et réessaie
            après 1, 5 puis 15 minutes. Un job Spark met le streaming en pause (il reprend sur son checkpoint, sans perte) et ne démarre
            que si la RAM libre suffit. Un échec déclenche l'alerte Prometheus « BatchJobFailed ».</p>
        </div>
      }
    </section>
  `,
  styles: `
    .small { font-size: 12px; }
    .batch { margin-top: 28px; }
    .batch h3 { font-size: 14px; margin: 22px 0 8px; }
    .tag { margin-left: 8px; font-size: 11px; padding: 1px 6px; border: 1px solid var(--border); border-radius: 2px; color: var(--text-secondary); }
    .summary { max-width: 380px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; }
    .notice { color: var(--text-secondary); margin: 8px 0; }
    .log pre { max-height: 320px; overflow: auto; background: var(--surface-2); padding: 12px; font-size: 12px; white-space: pre-wrap; border-radius: 2px; }
  `,
})
export class ObservabilityPage {
  private readonly api = inject(ApiService);
  private readonly auth = inject(AuthService);
  readonly services = signal<ServiceHealth[]>([]);
  readonly error = signal<string | null>(null);

  // La gateway et le service refusent de toute façon les autres rôles : l'UI évite juste d'afficher un 403.
  readonly canSeeBatch = this.auth.hasAny('admin', 'analyst');
  readonly isAdmin = this.auth.hasAny('admin');
  readonly batch = signal<BatchEngineState | null>(null);
  readonly runs = signal<BatchRun[]>([]);
  readonly batchError = signal<string | null>(null);
  readonly notice = signal<string | null>(null);
  readonly log = signal<{ run_id: number; job_id: string; lines: string[] } | null>(null);
  readonly anyActive = computed(() => !!this.batch()?.running || (this.batch()?.queued.length ?? 0) > 0);

  constructor() {
    this.load();
    this.loadBatch();
    let tick = 0;
    const timer = setInterval(() => {
      this.load();
      // le batch change peu : toutes les 15 s, ou à chaque tick quand un job tourne
      if (this.anyActive() || ++tick % 3 === 0) this.loadBatch();
    }, 5000);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
  }

  label(s: string): string {
    return LABELS[s] ?? s;
  }

  stateLabel(s: string): string {
    return STATE_LABELS[s] ?? s;
  }

  runLabel(r: BatchRun): string {
    return RUN_LABELS[r.status]?.[0] ?? r.status;
  }

  runClass(r: BatchRun): string {
    return RUN_LABELS[r.status]?.[1] ?? 'neutral';
  }

  triggerLabel(r: BatchRun): string {
    if (r.trigger.startsWith('manual')) return 'manuel';
    if (r.trigger.startsWith('after:')) return 'après ' + r.trigger.slice(6);
    return { schedule: 'planifié', catchup: 'rattrapage', retry: `nouvel essai (${r.attempt})` }[r.trigger] ?? r.trigger;
  }

  load(): void {
    this.api.platformHealth().subscribe({ next: (s) => { this.services.set(s); this.error.set(null); }, error: (e) => this.error.set(errorMessage(e)) });
  }

  loadBatch(): void {
    if (!this.canSeeBatch) return;
    this.api.batchJobs().subscribe({ next: (b) => { this.batch.set(b); this.batchError.set(null); }, error: (e) => this.batchError.set(errorMessage(e)) });
    this.api.batchRuns(15).subscribe({ next: (r) => this.runs.set(r), error: () => {} });
  }

  run(j: BatchJob): void {
    const warn = j.spark ? '\n\nCe job utilise Spark : le streaming sera mis en pause pendant son exécution.' : '';
    if (!confirm(`Lancer « ${j.id} » maintenant ?${warn}`)) return;
    this.api.runBatchJob(j.id).subscribe({
      next: () => { this.notice.set(`${j.id} ajouté à la file.`); this.loadBatch(); },
      error: (e) => this.batchError.set(errorMessage(e)),
    });
  }

  openLog(r: BatchRun): void {
    this.api.batchRunLog(r.id).subscribe({ next: (l) => this.log.set(l), error: (e) => this.batchError.set(errorMessage(e)) });
  }
}
