import { Component, DestroyRef, inject, input, signal } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { catchError, exhaustMap, forkJoin, of, timer } from 'rxjs';
import { Device, Fatigue, Safety } from '../core/models/indicators.model';
import { FatigueComponent } from '../core/fatigue.component';

@Component({
  selector: 'app-indicators',
  imports: [FatigueComponent],
  template: `
    <section class="sheet">
      <h2>Dispositivos</h2>
      @for (d of devices(); track d.device) {
        <h3>{{ d.device === 'microphone' ? 'Micrófono' : 'Cámara' }}</h3>
        @if (d.required) {
          <p>Requerido · {{ d.withdrawn ? 'Permiso retirado' : d.authorized ? 'Autorizado' : 'Sin autorización' }}
            · {{ d.available === null ? 'Disponibilidad desconocida' : d.available ? 'Disponible' : 'No disponible' }}</p>
          <p>{{ d.release_unknown ? 'Liberación sin confirmar' : d.state }}
            {{ d.interaction_suspended ? ' · Interacción suspendida' : '' }}</p>
        } @else { <p>No requerido</p> }
      } @empty { <p>{{ loaded() ? 'Estado sin confirmar' : 'Consultando…' }}</p> }
      <p>Suspender mantiene la escucha. Para retirar los permisos y salir, usa la ventana nativa.
         Desvincular solo revoca el acceso web.</p>
    </section>
    <section class="sheet">
      <h2>Aprendizaje adaptativo</h2>
      @if (safety(); as s) {
        <p>{{ states[s.state] }} · Sensibilidad base X {{ s.base_x }} / Y {{ s.base_y }}</p>
        @if (s.confirmed; as c) {
          <p>Factores confirmados · Cabeza {{ c.factors.head_sensitivity_factor }} · Extremidad {{ c.factors.limb_sensitivity_factor }}</p>
          <p>Pesos confirmados · Voz {{ c.weights.voice }} · Cabeza {{ c.weights.head }} · Extremidad {{ c.weights.limb }} · Gestos {{ c.weights.gesture }}</p>
        }
        @if (s.provisional_action && s.applied; as a) {
          <p>Ajuste en evaluación · {{ s.provisional_action }}</p>
          <p>Factores provisionales · Cabeza {{ a.factors.head_sensitivity_factor }} · Extremidad {{ a.factors.limb_sensitivity_factor }}</p>
          <p>Pesos provisionales · Voz {{ a.weights.voice }} · Cabeza {{ a.weights.head }} · Extremidad {{ a.weights.limb }} · Gestos {{ a.weights.gesture }}</p>
        }
        <button aria-describedby="adaptive-help" [disabled]="saving() || s.blocked || !s.policy_configured || (!s.enabled && !active())"
                (click)="change(!s.enabled)">{{ s.enabled ? 'Desactivar adaptación' : 'Activar adaptación' }}</button>
        <p id="adaptive-help">
          @if (s.blocked) { Adaptación bloqueada. Revisa el estado de restauración. }
          @else if (!s.policy_configured) { Falta configurar la política de seguridad. }
          @else if (!s.enabled && !active()) { Reactiva el sistema antes de activar la adaptación. }
          Desactivarla cancela el ajuste pendiente y conserva el aprendizaje confirmado. La preferencia dura esta ejecución.
        </p>
      } @else { <p>{{ loaded() ? 'Estado adaptativo sin confirmar' : 'Consultando…' }}</p> }
      <p role="status">{{ message() }}</p>
      @if (fatigue(); as f) { <app-fatigue [data]="f" /> }
      @else if (loaded()) { <p>Fatiga operativa sin confirmar.</p> }
    </section>
  `
})
export class IndicatorsComponent {
  active = input.required<boolean>();
  private http = inject(HttpClient);
  private destroy = inject(DestroyRef);
  private generation = 0;
  devices = signal<Device[]>([]);
  fatigue = signal<Fatigue | null>(null);
  safety = signal<Safety | null>(null);
  loaded = signal(false);
  saving = signal(false);
  message = signal('');
  readonly states = {waiting:'Esperando evidencia', disabled:'Deshabilitada', policy_pending:'Política pendiente',
    provisional:'Ajuste provisional', restore_error:'Restauración sin confirmar', unavailable:'No disponible'};

  constructor() {
    timer(0, 5000).pipe(exhaustMap(() => forkJoin({
      generation: of(this.generation),
      devices: this.http.get<{devices:Device[]}>('/api/devices').pipe(catchError(() => of(null))),
      fatigue: this.http.get<Fatigue>('/api/fatigue').pipe(catchError(() => of(null))),
      safety: this.http.get<Safety>('/api/adaptation/safety').pipe(catchError(() => of(null))),
    })), takeUntilDestroyed()).subscribe(view => {
      this.devices.set(view.devices?.devices ?? []);
      this.fatigue.set(view.fatigue);
      if (view.generation === this.generation && !this.saving()) this.safety.set(view.safety);
      this.loaded.set(true);
    });
  }

  change(enabled: boolean) {
    if (this.saving()) return;
    this.saving.set(true);
    this.http.post<Safety>('/api/adaptation/enabled', {enabled})
      .pipe(takeUntilDestroyed(this.destroy)).subscribe({
        next: s => { ++this.generation; this.safety.set(s); this.saving.set(false); this.message.set(this.states[s.state]); },
        error: () => { ++this.generation; this.saving.set(false); this.safety.set(null); this.message.set('Cambio sin confirmar. Comprueba el estado del motor.'); }
      });
  }
}
