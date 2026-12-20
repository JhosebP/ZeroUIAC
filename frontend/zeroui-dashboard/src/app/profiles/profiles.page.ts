import { afterNextRender, Component, DestroyRef, ElementRef, inject, Injector, signal } from '@angular/core';
import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { exhaustMap, takeWhile, timer } from 'rxjs';
import { FormsModule } from '@angular/forms';
import { ControlService } from '../core/services/control.service';
import { Channel } from '../core/models/context.model';
import { Ack, Catalog, Detail, Measurement, Mode, ReviewField } from '../core/models/profile.model';

@Component({
  imports: [FormsModule],
  templateUrl: './profiles.page.html',
})
export class ProfilesPage {
  private http = inject(HttpClient);
  private destroyRef = inject(DestroyRef);
  readonly admin = inject(ControlService).context()?.scope === 'administration';
  catalog = signal<Catalog | null>(null);
  catalogLoading = signal(false);
  detail = signal<Detail | null>(null);
  busy = signal(false);
  error = signal('');
  message = signal('');
  name = '';
  mode: Mode = 'manual';
  rename = '';
  private host = inject<ElementRef<HTMLElement>>(ElementRef);
  private injector = inject(Injector);
  private expiry?: ReturnType<typeof setTimeout>;
  private validUntil = 0;
  neutralRef: string | null = null;
  measurementExpired = false;
  releaseUnknown = false;
  invalid = signal('');
  resolutions: Partial<Record<ReviewField, 'current' | 'draft'>> = {};
  readonly labels = {neutral:'Posición neutral', range:'Rango de cabeza', gain:'Ganancia',
    sample_rate:'Frecuencia (Hz)', limb:'Extremidad'};
  private readonly phases = {
    permission:'Autoriza la cámara en la ventana ZeroUI-AC · Administración de perfiles. Usa Alt+Tab si no la ves.',
    preparing:'Preparando la cámara…',
    searching:'Buscando el rostro. Mira al frente y mantén la cabeza quieta.',
    positioning:'Ajusta tu postura en la vista previa. Puedes ocultar la imagen o cancelar allí.',
    measuring:'Rostro detectado. Medición en curso. Mantén la posición.',
    releasing:'Cerrando la cámara…'
  };
  head = false;
  limb = false;
  private base = '/api/profiles';

  constructor() {
    this.destroyRef.onDestroy(() => this.clearMeasurement());
    if (this.admin) this.load(undefined, false);
  }

  private focus(selector: string) {
    afterNextRender(() => {
      const root = this.host.nativeElement;
      const target = root.querySelector<HTMLElement>(selector) ?? root.querySelector<HTMLElement>('#profile-title');
      target?.focus();
    }, {injector: this.injector});
  }

  resetError(field: string) {
    if (this.invalid() === field) {
      this.invalid.set('');
      this.error.set('');
    }
  }

  private problem(message: string, field = '') {
    this.message.set('');
    this.error.set(message);
    this.invalid.set(field);
    this.focus(field ? '#' + field : '#profile-error');
  }

  private clearMeasurement() {
    this.measurementExpired = false;
    clearTimeout(this.expiry);
    this.neutralRef = null;
    this.validUntil = 0;
  }

  private expired() {
    this.clearMeasurement();
    this.measurementExpired = true;
    this.message.set('');
    this.error.set('La medición venció. Vuelve a medir la posición neutral. Se conservan los demás campos.');
    this.invalid.set('');
    // Automatic expiry must not pull focus away from someone typing.
  }

  private checkReference(): boolean {
    if (!this.neutralRef || performance.now() >= this.validUntil) {
      this.expired();
      this.focus('#measure');
      return false;
    }
    return true;
  }

  display(d: Detail, field: ReviewField, current: boolean) {
    const s = current ? d.settings : d.draft!.settings;
    switch (field) {
      case 'gain': return s.microphone_gain;
      case 'sample_rate': return s.microphone_sample_rate;
      case 'limb': return s.selected_limb;
      default: return current ? 'medición vigente' : 'medición del borrador';
    }
  }

  load(id?: string | null, moveFocus = true, saved = '') {
    if (!this.admin || this.busy()) return;
    this.busy.set(true);
    this.catalogLoading.set(true);
    this.catalog.set(null);
    this.error.set('');
    this.clearMeasurement();
    this.resolutions = {};
    this.invalid.set('');
    this.message.set(saved);
    this.detail.set(null);
    this.http.get<Catalog>(this.base).pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: catalog => {
        this.catalogLoading.set(false);
        this.catalog.set(catalog);
        if (!id) {
          this.busy.set(false);
          if (moveFocus) this.focus('#list-title');
          return;
        }
        this.http.get<Detail>(this.base + '/' + id).pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
          next: d => {
            this.busy.set(false);
            if (d.revision !== catalog.revision) {
              this.problem('El catálogo cambió. Actualiza la lista.');
              return;
            }
            this.rename = d.profile.name;
            const channels = d.draft?.channels.length ? d.draft.channels : d.channels;
            this.head = channels.includes('head');
            this.limb = channels.includes('limb');
            this.detail.set(d);
            this.focus(d.draft ? '[data-step]' : '#profile-title');
          },
          error: e => this.failed(e)
        });
      },
      error: e => this.failed(e)
    });
  }

  failed(e: HttpErrorResponse) {
    this.busy.set(false);
    this.catalogLoading.set(false);
    if (e.status === 503 && e.error?.detail === 'release_pending') {
      this.releaseUnknown = true;
      this.clearMeasurement();
      this.problem('Liberación de recursos sin confirmar. Cierra el panel y revisa el dispositivo antes de continuar.');
      return;
    }
    if (e.status === 409 && e.error?.detail === 'measurement_expired') {
      this.expired();
      this.focus('#measure');
      return;
    }
    if (e.status === 409 && e.error?.detail === 'measurement_invalid') {
      this.clearMeasurement();
      this.problem('La medición ya no es válida. Vuelve a medir sin cambiar los demás campos.', 'measure');
      return;
    }
    this.problem(e.status === 409 ? 'Conflicto de revisión o estado. Comprueba el motor y actualiza antes de repetir.' :
      e.status === 422 ? 'Revisa los valores y los pasos pendientes.' :
      e.status === 403 ? 'Acción no permitida.' : 'Resultado sin confirmar. Comprueba la conexión y actualiza.');
  }

  save(path: string, fields: object) {
    const catalog = this.catalog();
    if (!this.admin || !catalog || this.busy()) return;
    if (!path || path.endsWith('/rename')) {
      const value = (!path ? this.name : this.rename).trim();
      if (!value || Array.from(value).length > 120 || /[\p{C}\p{Zl}\p{Zp}]/u.test(value)) {
        this.problem('Escribe un nombre de 1 a 120 caracteres visibles.', path ? 'rename' : 'new-name');
        return;
      }
    }
    this.busy.set(true);
    this.invalid.set('');
    this.error.set('');
    this.message.set('');
    this.http.post<Ack>(this.base + path, { ...fields, revision: catalog.revision })
      .pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
        next: result => {
          this.busy.set(false);
          if (!path) this.name = '';
          const saved = path.endsWith('/assisted/pose') ? 'Medición guardada en el borrador.' :
            path.endsWith('/assisted/confirm') ? 'Configuración confirmada.' : 'Cambios guardados.';
          this.load(result.profile_id, true, saved);
        },
        error: e => this.failed(e)
      });
  }

  get channels(): Channel[] {
    const channels: Channel[] = ['voice'];
    if (this.head) channels.push('head');
    if (this.limb) channels.push('limb');
    return channels;
  }

  select(id: string | null) {
    const name = this.catalog()?.profiles.find(p => p.id === id)?.name;
    if (confirm(id ? '¿Usar «' + name + '» en el próximo inicio?' :
        '¿Usar el histórico sin perfil en el próximo inicio?')) {
      this.save('/selection', { profile_id: id, confirmed: true });
    }
  }

  toggle(d: Detail) {
    if (d.profile.enabled && !confirm('¿Deshabilitar este perfil? Si está seleccionado, se quitará la selección.')) return;
    this.save('/' + d.profile.id + '/enabled', {enabled: !d.profile.enabled});
  }

  step(d: Detail, action: string, payload: object = {}) {
    if (action === 'cancel' && !confirm('¿Descartar el borrador y conservar la configuración anterior?')) return;
    if (action === 'voice' && !this.validVoice(d.draft!.settings)) return;
    if (this.busy()) return;
    if (action === 'pose') {
      if (!this.checkReference()) return;
      payload = {reference: this.neutralRef};
      this.clearMeasurement();
    }
    if (action === 'confirm') {
      for (const field of d.draft?.review_fields ?? []) {
        if (!this.resolutions[field]) {
          this.problem('Elige qué valor conservar para ' + this.labels[field] + '.', 'review-' + field);
          return;
        }
      }
      if (!confirm('¿Aplicar esta configuración al perfil?')) return;
      payload = {resolutions: this.resolutions};
    }
    this.save('/' + d.profile.id + '/assisted/' + action, payload);
  }

  measure(d: Detail) {
    if (this.busy() || this.releaseUnknown) return;
    this.clearMeasurement();
    this.invalid.set('');
    this.message.set(this.phases.permission);
    this.busy.set(true);
    this.error.set('');
    const path = this.base + '/' + d.profile.id + '/capture';
    this.http.post(path, {revision: d.revision, kind: 'neutral'}).pipe(
      exhaustMap(() => timer(0, 1000).pipe(
        exhaustMap(() => this.http.get<Measurement>(path)),
        takeWhile(result => result.state === 'pending', true)
      )),
      takeUntilDestroyed(this.destroyRef)
    ).subscribe({
      next: result => {
        if (result.state === 'pending') {
          this.message.set(this.phases[result.phase ?? 'permission']);
          return;
        }
        this.busy.set(false);
        if (result.release_unknown) {
          this.releaseUnknown = true;
          this.problem('Liberación de cámara sin confirmar. Cierra el panel y revisa el dispositivo antes de continuar.');
        } else if (result.state === 'ready' && result.reference && result.remaining_ms) {
          this.neutralRef = result.reference;
          this.validUntil = performance.now() + result.remaining_ms;
          this.expiry = setTimeout(() => {
            const losingFocus = d.draft && this.host.nativeElement.querySelector('#save-measurement:focus');
            this.expired();
            if (losingFocus) this.focus('#measure');
          }, result.remaining_ms);
          this.message.set('Medición completada. Disponible por hasta ' + Math.ceil(result.remaining_ms / 1000) +
            ' segundos. Guárdala para aplicarla.');
          this.focus('#save-measurement');
        } else if (result.state === 'expired' || result.state === 'ready') {
          this.expired();
          this.focus('#measure');
        } else {
          this.problem(result.state === 'denied' ? 'Cámara no autorizada. Puedes volver a medir.' :
            result.state === 'cancelled' ? 'Medición cancelada. Se conservan los campos. Puedes volver a medir.' :
            result.state === 'unavailable' ? 'Cámara no disponible. Comprueba que esté libre y vuelve a medir.' :
            'Medición incompleta. Comprueba la cámara y vuelve a medir.', 'measure');
        }
      },
      error: e => this.failed(e)
    });
  }

  private validVoice(settings: Detail['settings']) {
    if (!(settings.microphone_gain > 0 && Number.isFinite(settings.microphone_gain))) {
      this.problem('La ganancia de micrófono debe ser mayor que cero.', 'gain');
      return false;
    }
    if (!Number.isSafeInteger(settings.microphone_sample_rate) || settings.microphone_sample_rate < 1) {
      this.problem('La frecuencia debe ser un número entero positivo en Hz.', 'rate');
      return false;
    }
    return true;
  }

  manual(d: Detail) {
    if (this.busy()) return;
    if (this.head) {
      for (const key of ['sensitivity_x', 'sensitivity_y', 'dead_zone'] as const) {
        const value = d.settings[key];
        if (!Number.isFinite(value) || (key === 'dead_zone' ? value < 0 : value <= 0)) {
          this.problem(key === 'dead_zone' ? 'La zona muerta debe ser cero o positiva.' :
            'La sensibilidad debe ser mayor que cero.', key);
          return;
        }
      }
    }
    if (!this.validVoice(d.settings)) return;
    if (this.head && this.neutralRef && !this.checkReference()) return;
    if (this.head && !this.neutralRef && !d.neutral_recorded && !confirm('Sin posición neutral el perfil quedará pendiente y se quitará su selección. ¿Continuar?')) return;
    const neutral = this.head ? this.neutralRef : null;
    this.clearMeasurement();
    const {microphone_gain, microphone_sample_rate, sensitivity_x, sensitivity_y, dead_zone, selected_limb} = d.settings;
    const settings = {microphone_gain, microphone_sample_rate,
      ...(this.head ? {sensitivity_x, sensitivity_y, dead_zone} : {}),
      ...(this.limb ? {selected_limb} : {})};
    this.save('/' + d.profile.id + '/manual', {channels: this.channels, settings, neutral_ref: neutral});
  }
}
