import { Component, input } from '@angular/core';
import { Fatigue } from './models/indicators.model';

@Component({
  selector: 'app-fatigue',
  template: `
    <h3>Fatiga operativa</h3>
    @if (data(); as f) {
      @if (f.score === null) {
        <p>{{ f.coverage === 'unavailable' ? 'Sin muestras suficientes.' : 'No evaluable · Cobertura desconocida.' }}</p>
      }
      @else {
        <p>{{ levels[f.level] }} · {{ f.score.toFixed(2) }} de 1 · {{ coverage[f.coverage] }}</p>
        @for (key of keys; track key) {
          <div>{{ names[key] }} · {{ f.components[key]?.toFixed(2) ?? 'Sin dato' }}</div>
        }
      }
      <p>Indicador de interacción sin valor clínico. Un resultado parcial bajo no descarta fatiga.</p>
    }
  `
})
export class FatigueComponent {
  data = input.required<Fatigue>();
  readonly levels = { low: 'Baja', medium: 'Media', high: 'Alta', unavailable: 'Sin dato' };
  readonly coverage = { partial: 'Cobertura parcial', full: 'Cobertura completa (cinco componentes)', unknown: 'Cobertura histórica desconocida', unavailable: 'Sin dato' };
  readonly keys = ['duration','movement','voice_error','action_interval','switching'] as const;
  readonly names = { duration:'Duración', movement:'Movimiento', voice_error:'Errores de voz',
    action_interval:'Intervalo entre acciones', switching:'Cambios de canal' };
}
