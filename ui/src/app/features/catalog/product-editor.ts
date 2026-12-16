import { Component, ElementRef, HostListener, OnInit, afterNextRender, computed, inject, input, output, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Observable, catchError, concatMap, from, map, of } from 'rxjs';
import { ApiService } from '../../core/api.service';
import { Category, Product, StockLine } from '../../core/models';
import { attributeLabel, errorMessage } from '../../shared/format';

/** Une caractéristique éditée sous forme de ligne « nom / valeur » plutôt qu'en JSON brut. */
interface AttrRow { key: string; value: string; list: boolean }

interface Draft {
  name: string;
  category: string;
  newCategory: string;
  price: number | null;
  region: string;
  description: string;
  imageUrl: string;
  attrs: AttrRow[];
  initialStock: number;
  warehouseId: number | null;
}

type StockRow = StockLine & { next: number };

const NEW_CATEGORY = '__new__';

/**
 * Panneau latéral « Gérer le produit » : onglet Fiche (service Catalogue, MongoDB) et onglet Stock (service Stock,
 * PostgreSQL). Chaque onglet n'appelle que l'API du service propriétaire de la donnée ; les rôles sont vérifiés par
 * chaque service, l'interface ne fait que masquer ce qui serait refusé.
 */
@Component({
  selector: 'app-product-editor',
  imports: [FormsModule],
  template: `
    <div class="backdrop" (click)="close()"></div>
    <aside class="drawer" role="dialog" aria-modal="true" [attr.aria-label]="title()">
      <header class="head">
        <div>
          <span class="eyebrow">{{ product() ? 'Produit #' + product()!.productId : 'Catalogue' }}</span>
          <h2>{{ title() }}</h2>
          @if (product(); as p) {
            <span class="pill" [class.good]="p.status === 'ACTIVE'" [class.neutral]="p.status !== 'ACTIVE'">
              {{ p.status === 'ACTIVE' ? 'En vente' : 'Archivé (hors vente)' }}</span>
          }
        </div>
        <button class="x" type="button" (click)="close()" aria-label="Fermer">×</button>
      </header>

      @if (product() && canEdit() && canStock()) {
        <nav class="tabs" role="tablist">
          <button type="button" role="tab" [class.on]="tab() === 'fiche'" [attr.aria-selected]="tab() === 'fiche'" (click)="tab.set('fiche')">Fiche produit</button>
          <button type="button" role="tab" [class.on]="tab() === 'stock'" [attr.aria-selected]="tab() === 'stock'" (click)="openStockTab()">Stock par entrepôt</button>
        </nav>
      }

      <div class="body">
        @if (error()) { <div class="error-box" role="alert">{{ error() }}</div> }

        @if (tab() === 'fiche') {
          <form id="product-form" (ngSubmit)="save()" novalidate>
            <section>
              <h3>Informations</h3>
              <label class="field">Nom du produit *
                <input #first name="name" [(ngModel)]="d.name" maxlength="120" placeholder="ex. Plat en poterie de Nabeul" [class.bad]="tried() && !d.name.trim()" /></label>
              @if (tried() && !d.name.trim()) { <p class="err">Le nom est obligatoire.</p> }

              <div class="two">
                <label class="field">Catégorie *
                  <select name="category" [(ngModel)]="d.category" [class.bad]="tried() && !category()">
                    <option value="" disabled>Choisir…</option>
                    @for (c of categories(); track c.name) { <option [value]="c.name">{{ c.name }}</option> }
                    <option [value]="NEW">+ Nouvelle catégorie…</option>
                  </select></label>
                <label class="field">Région d'origine
                  <input name="region" [(ngModel)]="d.region" list="regions" placeholder="ex. Nabeul" /></label>
                <datalist id="regions">@for (r of regions(); track r) { <option [value]="r"></option> }</datalist>
              </div>
              @if (d.category === NEW) {
                <label class="field">Nom de la nouvelle catégorie *
                  <input name="newCategory" [(ngModel)]="d.newCategory" maxlength="60" /></label>
              }
              @if (tried() && !category()) { <p class="err">Choisissez une catégorie.</p> }

              <label class="field">Description
                <textarea name="description" rows="3" [(ngModel)]="d.description" maxlength="1000" placeholder="Matière, savoir-faire, atelier…"></textarea></label>
              <p class="hint right">{{ d.description.length }} / 1000</p>
            </section>

            <section>
              <h3>Prix</h3>
              <label class="field">Prix de vente *
                <span class="suffix"><input name="price" type="number" min="0.01" step="0.01" [(ngModel)]="d.price" placeholder="0,00" [class.bad]="tried() && !priceOk()" /><span>€</span></span></label>
              @if (tried() && !priceOk()) { <p class="err">Indiquez un prix supérieur à 0.</p> }
            </section>

            <section>
              <h3>Photo</h3>
              <div class="photo">
                <div class="preview">
                  @if (photoPreview()) {
                    <img [src]="photoPreview()" alt="Aperçu de la photo choisie" />
                  } @else if (d.imageUrl.trim() && imageOk() && !broken()) {
                    <img [src]="d.imageUrl.trim()" alt="Aperçu" (error)="broken.set(true)" />
                  } @else { <span>{{ broken() ? 'Image introuvable' : 'Aucune photo' }}</span> }
                </div>
                <div class="grow pick">
                  <input #file type="file" accept="image/jpeg,image/png,image/webp" hidden (change)="pickPhoto(file)" />
                  <div class="row-btns">
                    <button class="btn" type="button" (click)="file.click()">{{ photo() ? 'Changer de photo' : 'Choisir sur l’ordinateur' }}</button>
                    @if (photo() || d.imageUrl.trim()) { <button class="btn small" type="button" (click)="clearPhoto(file)">Retirer</button> }
                  </div>
                  @if (photo(); as ph) {
                    <p class="hint">{{ ph.name }} — {{ ph.kb }} Ko, envoyée à l'enregistrement</p>
                  } @else {
                    <label class="field">ou l'adresse d'une image en ligne
                      <input name="imageUrl" [(ngModel)]="d.imageUrl" (ngModelChange)="broken.set(false)" placeholder="https://…" [class.bad]="!imageOk()" /></label>
                  }
                  <p class="hint">JPEG, PNG ou WebP. Réduite automatiquement à 1600 px.</p>
                </div>
              </div>
              @if (!imageOk() && !photo()) { <p class="err">L'adresse doit commencer par https://, http:// ou /.</p> }
            </section>

            <section>
              <h3>Caractéristiques <span class="hint">propres à chaque pièce : diamètre, matière, motif…</span></h3>
              @for (a of d.attrs; track $index) {
                <div class="attr">
                  <input [name]="'k' + $index" [(ngModel)]="a.key" placeholder="ex. diametre_cm" aria-label="Nom de la caractéristique" />
                  <input [name]="'v' + $index" [(ngModel)]="a.value" [placeholder]="a.list ? 'valeurs séparées par des virgules' : 'ex. 32'" aria-label="Valeur" />
                  <button class="icon" type="button" (click)="d.attrs.splice($index, 1)" [attr.aria-label]="'Retirer ' + (a.key || 'la ligne')">×</button>
                </div>
              }
              @if (dupKey()) { <p class="err">Deux caractéristiques portent le nom « {{ dupKey() }} ».</p> }
              <div class="chips">
                <button class="btn small" type="button" (click)="addAttr('')">+ Ajouter</button>
                @for (k of suggestedKeys(); track k) {
                  <button class="chip" type="button" (click)="addAttr(k)" [title]="'Utilisé par d’autres produits ' + category()">+ {{ label(k) }}</button>
                }
              </div>
              <p class="hint">Nombres (32), oui/non et texte sont reconnus automatiquement.</p>
            </section>

            @if (!product()) {
              <section>
                <h3>Stock de départ <span class="hint">créé dans le service Stock avec le même product_id</span></h3>
                <div class="two">
                  <label class="field">Entrepôt
                    <select name="warehouse" [(ngModel)]="d.warehouseId">
                      @for (w of warehouses(); track w.id) { <option [ngValue]="w.id">{{ w.name }}</option> }
                    </select></label>
                  <label class="field">Quantité
                    <input name="initialStock" type="number" min="0" step="1" [(ngModel)]="d.initialStock" /></label>
                </div>
              </section>
            }

            @if (product(); as p) {
              <section class="danger">
                <h3>Mise en vente et suppression</h3>
                @if (p.status === 'ACTIVE') {
                  <div class="row"><p>Retirer de la vente : le produit disparaît de la boutique, son stock et ses commandes sont conservés.</p>
                    <button class="btn" type="button" [disabled]="busy()" (click)="archive()">Retirer de la vente</button></div>
                } @else {
                  <div class="row"><p>Le produit est archivé : il n'apparaît plus dans la boutique.</p>
                    <button class="btn primary" type="button" [disabled]="busy()" (click)="restore()">Remettre en vente</button></div>
                }
                @if (!confirmDelete()) {
                  <div class="row"><p>Supprimer définitivement. Un produit déjà commandé n'est jamais supprimé : il est archivé.</p>
                    <button class="btn danger" type="button" (click)="confirmDelete.set(true)">Supprimer…</button></div>
                } @else {
                  <div class="confirm" role="alertdialog" aria-label="Confirmer la suppression">
                    <p><strong>Supprimer « {{ p.name }} » ?</strong><br />
                      Jamais commandé : le produit, son stock et sa photo sont effacés. Déjà commandé : il est seulement archivé,
                      pour que les commandes passées gardent leur produit.</p>
                    <div class="row end">
                      <button class="btn" type="button" (click)="confirmDelete.set(false)">Annuler</button>
                      <button class="btn danger solid" type="button" [disabled]="busy()" (click)="remove()">Oui, supprimer</button>
                    </div>
                  </div>
                }
              </section>
            }
          </form>
        } @else {
          @if (stock(); as rows) {
            <p class="hint">Corrigez la quantité de chaque entrepôt puis enregistrez. Elle ne peut pas descendre sous le stock réservé
              par des commandes en cours, et la capacité de l'entrepôt est vérifiée.</p>
            <table class="stock">
              <thead><tr><th>Entrepôt</th><th class="right">Réservé</th><th class="right">Quantité</th></tr></thead>
              <tbody>
                @for (l of rows; track l.warehouse_id) {
                  <tr>
                    <td>{{ l.warehouse_name }}<br /><span class="hint">actuel : {{ l.quantity }}</span></td>
                    <td class="right num">{{ l.reserved }}</td>
                    <td class="right">
                      <span class="stepper">
                        <button type="button" (click)="l.next = max(l.reserved, l.next - 1)" [disabled]="l.next <= l.reserved" aria-label="Retirer une unité">−</button>
                        <input type="number" [min]="l.reserved" step="1" [(ngModel)]="l.next" [attr.aria-label]="'Quantité à ' + l.warehouse_name" />
                        <button type="button" (click)="l.next = l.next + 1" aria-label="Ajouter une unité">+</button>
                      </span>
                      @if (l.next !== l.quantity) { <span class="delta" [class.up]="l.next > l.quantity">{{ l.next > l.quantity ? '+' : '' }}{{ l.next - l.quantity }}</span> }
                    </td>
                  </tr>
                } @empty { <tr><td colspan="3" class="empty">Aucun stock pour ce produit</td></tr> }
              </tbody>
            </table>
            @if (isAdmin() && missing().length) {
              <div class="add">
                <label class="field">Placer aussi dans
                  <select [(ngModel)]="newWarehouse">@for (w of missing(); track w.id) { <option [ngValue]="w.id">{{ w.name }}</option> }</select></label>
                <label class="field">Quantité <input type="number" min="0" step="1" [(ngModel)]="newQuantity" /></label>
                <button class="btn" type="button" [disabled]="busy() || newWarehouse === null" (click)="addWarehouse()">Ajouter l'entrepôt</button>
              </div>
            }
          } @else { <p class="empty">Chargement du stock…</p> }
        }
      </div>

      <footer class="foot">
        <button class="btn" type="button" (click)="close()">{{ tab() === 'stock' ? 'Fermer' : 'Annuler' }}</button>
        @if (tab() === 'fiche') {
          <button class="btn primary" type="submit" form="product-form" [disabled]="busy()">
            {{ busy() ? 'Enregistrement…' : product() ? 'Enregistrer les modifications' : 'Créer le produit' }}</button>
        } @else {
          <button class="btn primary" type="button" [disabled]="busy() || !changedRows().length" (click)="saveStock()">
            {{ busy() ? 'Enregistrement…' : changedRows().length ? 'Enregistrer (' + changedRows().length + ')' : 'Enregistrer' }}</button>
        }
      </footer>
    </aside>
  `,
  styles: `
    :host { position: fixed; inset: 0; z-index: 30; }
    .backdrop { position: absolute; inset: 0; background: rgba(18, 26, 48, 0.45); }
    .drawer { position: absolute; top: 0; right: 0; bottom: 0; width: min(620px, 100vw); display: flex; flex-direction: column;
      background: var(--page); box-shadow: -20px 0 50px -30px rgba(0, 0, 0, 0.6); border-left: 2px solid var(--gold); }
    .head { display: flex; justify-content: space-between; gap: 12px; padding: 20px 24px 12px; }
    .head h2 { font-size: 24px; font-weight: 500; margin: 4px 0 8px; }
    .x { background: none; border: 0; font-size: 28px; line-height: 1; color: var(--text-secondary); cursor: pointer; align-self: start; }
    .tabs { display: flex; gap: 22px; padding: 0 24px; border-bottom: 1px solid var(--border); }
    .tabs button { background: none; border: 0; border-bottom: 2px solid transparent; padding: 10px 0; font: inherit; font-size: 13px; font-weight: 600; color: var(--text-secondary); cursor: pointer; }
    .tabs button.on { color: var(--text-primary); border-bottom-color: var(--gold); }
    .body { flex: 1; overflow-y: auto; padding: 16px 24px 24px; display: grid; gap: 14px; align-content: start; }
    form { display: grid; gap: 22px; }
    section { display: grid; gap: 10px; }
    h3 { font-size: 15px; font-weight: 600; margin: 0; padding-bottom: 6px; border-bottom: 1px solid var(--border); }
    h3 .hint { font-weight: 400; margin-left: 6px; }
    .two { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 220px), 1fr)); gap: 12px; }
    input, select, textarea { width: 100%; }
    .bad { border-color: var(--status-critical); }
    .err { margin: -4px 0 0; color: var(--critical-text); font-size: 13px; }
    .hint { color: var(--text-muted); font-size: 12px; margin: 0; font-weight: 400; letter-spacing: 0; text-transform: none; }
    .right { text-align: right; }
    .suffix { display: flex; align-items: center; gap: 8px; max-width: 220px; }
    .suffix span { font-size: 16px; color: var(--text-secondary); }
    .photo { display: flex; gap: 14px; align-items: start; }
    .preview { flex: none; width: 96px; height: 120px; display: grid; place-items: center; background: var(--surface-2); overflow: hidden;
      font-size: 11px; color: var(--text-muted); text-align: center; }
    .preview img { width: 100%; height: 100%; object-fit: cover; }
    .grow { flex: 1; }
    .pick { display: grid; gap: 8px; }
    .row-btns { display: flex; gap: 8px; flex-wrap: wrap; }
    .attr { display: grid; grid-template-columns: 1fr 1.4fr auto; gap: 8px; }
    .icon { background: none; border: 1px solid var(--axis); width: 38px; cursor: pointer; color: var(--text-secondary); font-size: 18px; }
    .chips { display: flex; flex-wrap: wrap; gap: 6px; }
    .chip { background: var(--surface-2); border: 1px dashed var(--axis); padding: 5px 10px; font: inherit; font-size: 12px; cursor: pointer; color: var(--text-secondary); }
    .btn.small { padding: 5px 10px; }
    .danger { border: 1px solid var(--border); padding: 14px; background: var(--surface-1); }
    .row { display: flex; gap: 14px; align-items: center; justify-content: space-between; }
    .row p { margin: 0; font-size: 13px; color: var(--text-secondary); }
    .row.end { justify-content: flex-end; }
    .confirm { border-left: 3px solid var(--status-critical); padding: 10px 12px; display: grid; gap: 10px; }
    .confirm p { margin: 0; font-size: 13px; }
    .btn.danger.solid { background: var(--status-critical); border-color: var(--status-critical); color: #fff; }
    .stock td { vertical-align: middle; }
    .stepper { display: inline-flex; }
    .stepper button { width: 34px; border: 1px solid var(--axis); background: var(--surface-1); cursor: pointer; font-size: 16px; color: var(--text-primary); }
    .stepper input { width: 76px; text-align: center; border-left: 0; border-right: 0; }
    .delta { display: block; font-size: 12px; color: var(--critical-text); margin-top: 3px; }
    .delta.up { color: var(--good-text); }
    .add { display: grid; grid-template-columns: 1fr 120px auto; gap: 10px; align-items: end; }
    .foot { display: flex; justify-content: flex-end; gap: 10px; padding: 14px 24px; border-top: 1px solid var(--border); background: var(--surface-1); }
  `,
})
export class ProductEditor implements OnInit {
  private readonly api = inject(ApiService);

  /** null : nouveau produit. */
  readonly product = input<Product | null>(null);
  readonly categories = input<Category[]>([]);
  readonly warehouses = input<{ id: number; name: string }[]>([]);
  /** Produits déjà chargés : régions et noms de caractéristiques proposés sans nouvelle requête. */
  readonly known = input<Product[]>([]);
  readonly canEdit = input(false);
  readonly canStock = input(false);
  readonly isAdmin = input(false);

  readonly closed = output<void>();
  /** Opération réussie : message à afficher, la liste est rechargée par la page. */
  readonly done = output<string>();

  readonly NEW = NEW_CATEGORY;
  readonly label = attributeLabel;
  readonly max = Math.max;

  readonly tab = signal<'fiche' | 'stock'>('fiche');
  readonly tried = signal(false);
  readonly busy = signal(false);
  readonly broken = signal(false);
  readonly confirmDelete = signal(false);
  readonly error = signal<string | null>(null);
  readonly stock = signal<StockRow[] | null>(null);
  /** Photo choisie sur l'ordinateur, déjà convertie en JPEG ; envoyée après l'enregistrement de la fiche. */
  readonly photo = signal<{ blob: Blob; name: string; kb: number } | null>(null);
  readonly photoPreview = signal<string | null>(null);
  newWarehouse: number | null = null;
  newQuantity = 0;

  d: Draft = { name: '', category: '', newCategory: '', price: null, region: '', description: '', imageUrl: '', attrs: [], initialStock: 0, warehouseId: null };
  private snapshot = '';

  private readonly first = viewChild<ElementRef<HTMLInputElement>>('first');

  readonly title = computed(() => (this.product() ? this.product()!.name : 'Nouveau produit'));
  readonly regions = computed(() => [...new Set(this.known().map((p) => p.region).filter((r): r is string => !!r))].sort());

  constructor() {
    afterNextRender(() => {
      if (this.tab() === 'fiche') this.first()?.nativeElement.focus();
    });
  }

  /** Les entrées (product, warehouses…) ne sont connues qu'ici, pas dans le constructeur. */
  ngOnInit(): void {
      const p = this.product();
      if (p) {
        this.d = {
          ...this.d,
          name: p.name,
          category: p.category,
          price: p.priceCents / 100,
          region: p.region ?? '',
          description: p.description ?? '',
          imageUrl: p.imageUrl ?? '',
          attrs: Object.entries(p.attributes ?? {}).map(([key, v]) => ({
            key,
            list: Array.isArray(v),
            value: Array.isArray(v) ? v.join(', ') : typeof v === 'boolean' ? (v ? 'oui' : 'non') : typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v ?? ''),
          })),
        };
      } else {
        this.d.warehouseId = this.warehouses()[0]?.id ?? null;
      }
      this.snapshot = JSON.stringify(this.d);
      if (p && !this.canEdit()) this.openStockTab();
  }

  @HostListener('document:keydown.escape')
  close(): void {
    if (this.tab() === 'fiche' && (JSON.stringify(this.d) !== this.snapshot || this.photo()) &&!confirm('Fermer sans enregistrer les modifications ?')) return;
    this.closed.emit();
  }

  // ------------------------------------------------------------------ fiche (service Catalogue)
  category(): string {
    return (this.d.category === NEW_CATEGORY ? this.d.newCategory : this.d.category).trim();
  }
  priceOk(): boolean {
    return this.d.price !== null && this.d.price > 0;
  }
  /** Même règle que le service Catalogue : https://, http:// ou chemin local, jamais javascript: ni data:. */
  imageOk(): boolean {
    const u = this.d.imageUrl.trim();
    return !u || /^https?:\/\//.test(u) || (u.startsWith('/') && !u.startsWith('//'));
  }
  dupKey(): string | null {
    const seen = new Set<string>();
    for (const a of this.d.attrs) {
      const k = this.keyOf(a.key);
      if (k && seen.has(k)) return k;
      seen.add(k);
    }
    return null;
  }
  /** Caractéristiques des autres produits de la même catégorie, absentes de celui-ci. */
  suggestedKeys(): string[] {
    const cat = this.category();
    const have = new Set(this.d.attrs.map((a) => this.keyOf(a.key)));
    const keys = this.known().filter((p) => p.category === cat).flatMap((p) => Object.keys(p.attributes ?? {}));
    return [...new Set(keys)].filter((k) => !have.has(k)).slice(0, 8);
  }
  /** L'image est redessinée dans un canvas : réduite à 1600 px et ré-encodée en JPEG (le service n'accepte que JPEG). */
  async pickPhoto(input: HTMLInputElement): Promise<void> {
    const file = input.files?.[0];
    if (!file) return;
    this.error.set(null);
    try {
      const bitmap = await createImageBitmap(file);
      const scale = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.round(bitmap.width * scale);
      canvas.height = Math.round(bitmap.height * scale);
      const ctx = canvas.getContext('2d')!;
      ctx.fillStyle = '#fff'; // fond blanc : un PNG transparent ne devient pas noir en JPEG
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise<Blob | null>((ok) => canvas.toBlob(ok, 'image/jpeg', 0.85));
      if (!blob) throw new Error();
      this.setPreview(URL.createObjectURL(blob));
      this.photo.set({ blob, name: file.name, kb: Math.round(blob.size / 1024) });
    } catch {
      this.error.set(`« ${file.name} » n'est pas une image lisible.`);
    }
  }
  clearPhoto(input: HTMLInputElement): void {
    input.value = '';
    this.photo.set(null);
    this.setPreview(null);
    this.d.imageUrl = '';
  }
  private setPreview(url: string | null): void {
    const old = this.photoPreview();
    if (old) URL.revokeObjectURL(old);
    this.photoPreview.set(url);
  }

  addAttr(key: string): void {
    this.d.attrs.push({ key, value: '', list: false });
  }

  private keyOf(k: string): string {
    return k.trim().toLowerCase().replace(/\s+/g, '_');
  }
  private attributes(): Record<string, unknown> {
    const out: Record<string, unknown> = {};
    for (const a of this.d.attrs) {
      const key = this.keyOf(a.key);
      const v = a.value.trim();
      if (!key || !v) continue;
      if (a.list) out[key] = v.split(',').map((s) => s.trim()).filter(Boolean);
      else if (/^(oui|true)$/i.test(v)) out[key] = true;
      else if (/^(non|false)$/i.test(v)) out[key] = false;
      else if (/^-?\d+([.,]\d+)?$/.test(v)) out[key] = Number(v.replace(',', '.'));
      else out[key] = v;
    }
    return out;
  }

  save(): void {
    this.tried.set(true);
    if (!this.d.name.trim() || !this.category() || !this.priceOk() || !this.imageOk() || this.dupKey()) {
      this.error.set('Vérifiez les champs signalés en rouge.');
      return;
    }
    const base = {
      name: this.d.name.trim(),
      category: this.category(),
      priceCents: Math.round(this.d.price! * 100),
      region: this.d.region.trim() || null,
      description: this.d.description.trim() || null,
      attributes: this.attributes(),
      // photo choisie sur l'ordinateur : le lien sera posé par le service à l'envoi de la photo
      ...(this.photo() ? {} : { imageUrl: this.d.imageUrl.trim() }),
    };
    const p = this.product();
    const photo = this.photo();
    const call = (p
      ? this.api.updateProduct(p.productId, base)
      : this.api.createProduct({ ...base, initialStock: Math.max(0, Math.floor(this.d.initialStock || 0)), warehouseId: this.d.warehouseId })
    ).pipe(
      // fiche d'abord (le produit doit exister), photo ensuite ; un échec de la photo n'annule pas la fiche
      concatMap((r) =>
        !photo
          ? of({ r, photoError: null as string | null })
          : this.api.uploadPhoto(r.productId, photo.blob).pipe(
              map(() => ({ r, photoError: null as string | null })),
              catchError((e) => of({ r, photoError: errorMessage(e) })),
            ),
      ),
    );
    this.run(call, ({ r, photoError }) =>
      (p ? `« ${r.name} » enregistré.` : `« ${r.name} » créé (#${r.productId}).`) +
      (photoError ? ` Photo non envoyée : ${photoError}` : photo ? ' Photo envoyée.' : ''),
    );
  }

  archive(): void {
    this.run(this.api.archiveProduct(this.product()!.productId), () => `« ${this.product()!.name} » retiré de la vente.`);
  }
  restore(): void {
    this.run(this.api.restoreProduct(this.product()!.productId), () => `« ${this.product()!.name} » remis en vente.`);
  }
  remove(): void {
    const name = this.product()!.name;
    this.run(this.api.deleteProduct(this.product()!.productId), (r) =>
      r.outcome === 'DELETED' ? `« ${name} » supprimé (jamais commandé).` : `« ${name} » archivé : ${r.message.toLowerCase()}.`,
    );
  }

  private run<T>(call: Observable<T>, message: (r: T) => string): void {
    this.busy.set(true);
    this.error.set(null);
    call.subscribe({
      next: (r) => {
        this.busy.set(false);
        this.done.emit(message(r));
      },
      error: (e) => {
        this.busy.set(false);
        this.confirmDelete.set(false);
        this.error.set(errorMessage(e));
      },
    });
  }

  // ------------------------------------------------------------------ stock (service Stock)
  openStockTab(): void {
    this.tab.set('stock');
    this.error.set(null);
    this.loadStock();
  }
  missing(): { id: number; name: string }[] {
    return this.warehouses().filter((w) => !(this.stock() ?? []).some((l) => l.warehouse_id === w.id));
  }
  changedRows(): StockRow[] {
    return (this.stock() ?? []).filter((l) => l.next !== l.quantity);
  }

  private loadStock(): void {
    this.api.productStock(this.product()!.productId).subscribe({
      next: (r) => {
        this.stock.set(r.lines.map((l) => ({ ...l, next: l.quantity })));
        this.newWarehouse = this.missing()[0]?.id ?? null;
      },
      error: (e) => this.error.set(errorMessage(e)),
    });
  }

  /** Un bouton pour tout l'onglet : un PUT par entrepôt modifié (une transaction chacun dans le service Stock). */
  saveStock(): void {
    const rows = this.changedRows();
    const done: string[] = [];
    const failed: string[] = [];
    this.busy.set(true);
    from(rows)
      .pipe(
        concatMap((l) =>
          this.api.setInventory(this.product()!.productId, l.warehouse_id, l.next).pipe(
            map(() => done.push(`${l.warehouse_name} ${l.quantity} → ${l.next}`)),
            catchError((e) => of(failed.push(`${l.warehouse_name} : ${errorMessage(e)}`))),
          ),
        ),
      )
      .subscribe({
        complete: () => {
          this.busy.set(false);
          if (failed.length) {
            this.error.set(`Non enregistré — ${failed.join(' ; ')}${done.length ? `. Enregistré : ${done.join(', ')}` : ''}`);
            this.loadStock();
          } else {
            this.done.emit(`Stock de « ${this.product()!.name} » enregistré : ${done.join(', ')}.`);
          }
        },
      });
  }

  addWarehouse(): void {
    if (this.newWarehouse === null) return;
    const name = this.warehouses().find((w) => w.id === this.newWarehouse)?.name ?? '';
    this.busy.set(true);
    this.api.addStock(this.product()!.productId, this.newWarehouse, Math.max(0, Math.floor(this.newQuantity || 0))).subscribe({
      next: () => {
        this.busy.set(false);
        this.error.set(null);
        this.newQuantity = 0;
        this.loadStock();
      },
      error: (e) => {
        this.busy.set(false);
        this.error.set(`${name} : ${errorMessage(e)}`);
      },
    });
  }
}
