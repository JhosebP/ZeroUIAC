import { Component, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { ZeroUiApiService } from '../core/services/zero-ui-api.service';
import { ControlService } from '../core/services/control.service';
import { CommandCatalog } from '../core/models/command-catalog.model';

@Component({
  template: `
    <h1>Ayuda</h1>
    <section class="sheet">
      <h2>Control local</h2>
      <p>Solicita la vinculación, compara el código y aprueba en la ventana nativa.
        Desvincular corta el control web. Para retirar permisos cierra la ventana nativa.</p>
      @if (engine) {
        <p>Di «Zero UI suspender» para detener las acciones o «Zero UI activar» para reanudar.
          Suspender conserva la escucha. Para cambiar de perfil, cierra el motor y abre Administrar perfiles.</p>
        @if (head) { <p>En la vista visual mira al frente unos segundos y pulsa C para la posición neutral. R registra el rango.</p> }
        <p class="notice">Para retirar permisos y salir, usa el botón «Retirar permisos y salir» del panel nativo.
          Con Q en la vista visual vuelves al menú si el cierre se confirma. Ctrl+C en la terminal finaliza la ejecución.</p>
      } @else {
        <p>Crea o elige un perfil, guarda la configuración y selecciona un perfil listo.
          Cierra la ventana administrativa y elige Iniciar ZeroUI-AC. Tendrás que volver a autorizar.</p>
      }
    </section>
    @if (catalog(); as commands) {
      <h2>Catálogo de comandos</h2>
      <p>Esta consulta no modifica la ayuda superpuesta en el escritorio.</p>
      <div class="fields">
        @for (key of groups; track key) {
          <section class="sheet"><h3>{{ labels[key] }}</h3>
            @for (line of commands[key]; track $index) { @if (line.trim()) { <p>{{ line }}</p> } }
          </section>
        }
      </div>
    } @else if (engine) { <p role="status">{{ error() ? 'Catálogo no disponible' : 'Consultando…' }}</p> }
  `
})
export class HelpPage {
  private context = inject(ControlService).context();
  engine = this.context?.scope === 'engine';
  head = this.context?.channels.includes('head');
  catalog = signal<CommandCatalog | null>(null);
  error = signal(false);
  groups = ['system', 'modes', 'execution', 'gestures'] as const;
  labels = {system:'Sistema', modes:'Modos', execution:'Acciones', gestures:'Movimientos y gestos'};
  constructor() {
    const api = inject(ZeroUiApiService);
    if (this.engine) api.getCommands().pipe(takeUntilDestroyed()).subscribe({
      next: value => this.catalog.set(value), error: () => this.error.set(true)
    });
  }
}
