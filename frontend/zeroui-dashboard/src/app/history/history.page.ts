import { afterNextRender, Component, DestroyRef, ElementRef, inject, Injector, signal } from '@angular/core';
import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { DatePipe } from '@angular/common';
import { ControlService } from '../core/services/control.service';
import { Fatigue } from '../core/models/indicators.model';
import { FatigueComponent } from '../core/fatigue.component';

interface Summary {
  active_seconds?: number | null; suspended_seconds?: number | null; idle_seconds?: number | null;
  session_id: string; started_at: string; ended_at: string; duration_seconds: number | null;
  total_events: number | null; error_events: number | null; fatigue: Fatigue;
}
interface Page { items: Summary[]; next_cursor: string | null; excluded_count: number }
interface Detail extends Summary { metrics: Record<string, number> }

@Component({
  imports: [DatePipe, FatigueComponent],
  template: `
    <h1>Historial de sesiones cerradas</h1>
    @if (!engine) { <p>Inicia el motor y vincula el navegador para consultar tu historial.</p> }
    @else {
      <p>Se muestran las sesiones del contexto actual, ordenadas por identificador. Fechas en hora local.</p>
      <p role="status">{{ busy() ? 'Consultando…' : message() }}</p>
      <div class="actions">
        <button [disabled]="busy()" (click)="load(null)">Primera página</button>
        @if (page()?.next_cursor; as cursor) {
          <button [disabled]="busy()" (click)="load(cursor)">Siguiente página</button>
        }
      </div>
      @if (page(); as p) {
        @if (p.excluded_count) { <p>{{ p.excluded_count }} registros excluidos de esta página.</p> }
        <div class="actions">
          @for (s of p.items; track s.session_id) {
            <button class="secondary" [disabled]="busy()" (click)="show(s.session_id)"
                    [attr.aria-expanded]="detail()?.session_id === s.session_id"
                    [attr.aria-label]="'Ver sesión ' + ($index + 1) + ' del ' + (s.started_at | date:'dd/MM/yyyy HH:mm:ss') + ' · ' + formatDuration(s.duration_seconds) + ' s'">
              {{ s.started_at | date:'dd/MM/yyyy HH:mm:ss' }} · {{ formatDuration(s.duration_seconds) }} s
            </button>
          } @empty { <p>No hay sesiones disponibles en esta página.</p> }
        </div>
      }
      @if (detail(); as d) {
        <section class="sheet" aria-labelledby="history-title">
          <h2 id="history-title" tabindex="-1">Sesión del {{ d.started_at | date:'dd/MM/yyyy HH:mm:ss' }}</h2>
          <p>Fin {{ d.ended_at | date:'dd/MM/yyyy HH:mm:ss' }} · Duración total {{ formatDuration(d.duration_seconds) }} s</p>
          <p>Tiempo activo sin suspensión {{ formatDuration(d.active_seconds) }} s · Tiempo suspendido {{ formatDuration(d.suspended_seconds) }} s</p>
          <p>El tiempo activo incluye periodos sin interacción.</p>
          <p>Inactividad del último segmento activo al cierre {{ formatDuration(d.idle_seconds) }} s
            (desde el último evento o el inicio del segmento, sin acumular).</p>
          <p>Eventos {{ d.total_events ?? '—' }} · Acciones {{ d.metrics['action_events'] ?? '—' }} · Errores {{ d.error_events ?? '—' }}</p>
          <p>Cambios de canal {{ d.metrics['channel_switches'] ?? '—' }} · Correcciones {{ d.metrics['correction_events'] ?? '—' }}
            · Arrastres completados {{ d.metrics['drag_successes'] ?? '—' }} · Fallidos {{ d.metrics['drag_failures'] ?? '—' }}</p>
          <p>Los cambios y las correcciones pueden ser voluntarios. El guion indica que falta el dato.</p>
          <app-fatigue [data]="d.fatigue" />
        </section>
      }
    }
  `
})
export class HistoryPage {
  private host = inject<ElementRef<HTMLElement>>(ElementRef);
  private injector = inject(Injector);
  private http = inject(HttpClient);
  private destroy = inject(DestroyRef);
  engine = inject(ControlService).context()?.scope === 'engine';
  busy = signal(false);
  message = signal('');
  page = signal<Page | null>(null);
  detail = signal<Detail | null>(null);

  constructor() {
    if (this.engine) this.load(null);
  }

  formatDuration(seconds: number | null | undefined): string {
    if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '—';
    return Number(seconds.toFixed(2)).toString();
  }

  private read<T>(path: string, body: object, display: (value: T) => void) {
    if (!this.engine || this.busy()) return;
    this.busy.set(true);
    this.message.set('');
    this.detail.set(null);
    this.http.post<T>('/api/history/' + path, body).pipe(takeUntilDestroyed(this.destroy)).subscribe({
      next: data => { display(data); this.busy.set(false); },
      error: (e: HttpErrorResponse) => {
        this.busy.set(false);
        this.message.set(e.status === 409 ? 'Lista modificada. Vuelve a la primera página.' :
          'No se pudo consultar el historial.');
      }
    });
  }

  load(cursor: string | null) {
    this.read<Page>('page', {limit: 10, cursor}, p => this.page.set(p));
  }

  show(session_id: string) {
    const origin = document.activeElement;
    this.read<Detail>('detail', {session_id}, d => {
      this.detail.set(d);
      afterNextRender(() => {
        if (document.activeElement === origin || document.activeElement === document.body) {
          this.host.nativeElement.querySelector<HTMLElement>('#history-title')?.focus();
        }
      }, {injector: this.injector});
    });
  }
}
