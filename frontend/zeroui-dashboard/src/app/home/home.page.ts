import { IndicatorsComponent } from './indicators.component';
import { RouterLink } from '@angular/router';
import { DestroyRef, inject } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { Subject, takeUntil } from 'rxjs';
import { ControlService } from '../core/services/control.service';
import {
  Component,
  effect,
  signal
} from '@angular/core';

import {
  IonButton,
  IonCard,
  IonCardHeader,
  IonCardTitle,
  IonCardContent,
  IonSpinner
} from '@ionic/angular';

import {
  ZeroUiApiService
} from '../core/services/zero-ui-api.service';

import {
  SystemStatus
} from '../core/models/system-status.model';

import {
  AdaptationState
} from '../core/models/adaptation-state.model';

import {
  SessionMetrics
} from '../core/models/session-metrics.model';

import {
  CommandCatalog
} from '../core/models/command-catalog.model';

@Component({
  selector: 'app-home',
  templateUrl: 'home.page.html',
  styleUrls: ['home.page.scss'],
  standalone: true,

  imports: [
    IndicatorsComponent,
    RouterLink,
    IonButton,
    IonCard,
    IonCardHeader,
    IonCardTitle,
    IonCardContent,
    IonSpinner
  ]
})
export class HomePage {
  private destroyRef = inject(DestroyRef);
  private refresh = new Subject<void>();

  // ==============================
  // ESTADO GENERAL
  // ==============================

  status = signal<SystemStatus | null>(null);

  adaptation = signal<AdaptationState | null>(null);

  session = signal<SessionMetrics | null>(null);

  commands = signal<CommandCatalog | null>(null);


  // ==============================
  // ESTADO DE INTERFAZ
  // ==============================

  loading = signal(false);

  error = signal(false);

  connected = signal(false);

  actionLoading = signal(false);

  actionMessage = signal('');


  // ==============================
  // ACTUALIZACIÓN AUTOMÁTICA
  // ==============================

  constructor(private zeroUiApi: ZeroUiApiService, public control: ControlService) {
    effect(cleanup => {
      if (this.control.context()?.scope === 'engine') {
        this.refreshDashboard();
        const timer = setInterval(() => this.refreshDashboard(false), 5000);
        cleanup(() => clearInterval(timer));
      } else {
        this.status.set(null);
        this.adaptation.set(null);
        this.session.set(null);
        this.commands.set(null);
        this.connected.set(false);
        this.loading.set(false);
        this.error.set(false);
        this.actionLoading.set(false);
        this.actionMessage.set('');
      }
    });
  }



  refreshDashboard(
    showLoading: boolean = true
  ): void {

    if (this.control.context()?.scope !== 'engine') return;
    this.refresh.next();
    this.loadStatus(showLoading);

    this.loadAdaptation();

    this.loadSession();

    this.loadCommands();

  }


  // ==============================
  // ESTADO DEL SISTEMA
  // ==============================

  loadStatus(
    showLoading: boolean = true
  ): void {

    if (showLoading) {

      this.loading.set(true);

    }

    this.zeroUiApi
      .getSystemStatus()
      .pipe(takeUntil(this.refresh), takeUntilDestroyed(this.destroyRef))
      .subscribe({

        next: (status) => {

          this.status.set(status);

          this.connected.set(true);

          this.error.set(false);

          this.loading.set(false);

        },

        error: () => {

          this.status.set(null);

          this.connected.set(false);

          this.error.set(true);

          this.loading.set(false);

        }

      });

  }


  // ==============================
  // ADAPTACIÓN INTELIGENTE
  // ==============================

  loadAdaptation(): void {

    this.zeroUiApi
      .getAdaptationState()
      .pipe(takeUntil(this.refresh), takeUntilDestroyed(this.destroyRef))
      .subscribe({

        next: (adaptation) => {

          this.adaptation.set(
            adaptation
          );

        },

        error: () => {

          this.adaptation.set(null);

        }

      });

  }


  // ==============================
  // MÉTRICAS DE SESIÓN
  // ==============================

  loadSession(): void {

    this.zeroUiApi
      .getSessionMetrics()
      .pipe(takeUntil(this.refresh), takeUntilDestroyed(this.destroyRef))
      .subscribe({

        next: (session) => {

          this.session.set(session);

        },

        error: () => {

          this.session.set(null);

        }

      });

  }


  // ==============================
  // CATÁLOGO DE COMANDOS
  // ==============================

  loadCommands(): void {

    this.zeroUiApi
      .getCommands()
      .pipe(takeUntil(this.refresh), takeUntilDestroyed(this.destroyRef))
      .subscribe({

        next: (commands) => {

          this.commands.set(commands);

        },

        error: () => {

          this.commands.set(null);

        }

      });

  }


  // ==============================
  // SUSPENDER ZEROUI
  // ==============================

  suspendZeroUi(): void {

    this.actionLoading.set(true);

    this.actionMessage.set('');

    this.zeroUiApi
      .suspendSystem()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({

        next: () => {

          this.actionMessage.set(
            'ZeroUI suspendido correctamente.'
          );

          this.actionLoading.set(false);

          this.refreshDashboard(false);

        },

        error: () => {

          this.actionMessage.set(
            'No se pudo suspender ZeroUI.'
          );

          this.actionLoading.set(false);

        }

      });

  }


  // ==============================
  // ACTIVAR ZEROUI
  // ==============================

  activateZeroUi(): void {

    this.actionLoading.set(true);

    this.actionMessage.set('');

    this.zeroUiApi
      .activateSystem()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({

        next: () => {

          this.actionMessage.set(
            'ZeroUI activado correctamente.'
          );

          this.actionLoading.set(false);

          this.refreshDashboard(false);

        },

        error: () => {

          this.actionMessage.set(
            'No se pudo activar ZeroUI.'
          );

          this.actionLoading.set(false);

        }

      });

  }


  // ==============================
  // MOSTRAR COMANDOS
  // ==============================

  showCommands(): void {

    this.actionLoading.set(true);

    this.actionMessage.set('');

    this.zeroUiApi
      .showCommands()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({

        next: () => {

          this.actionMessage.set(
            'Panel de comandos mostrado.'
          );

          this.actionLoading.set(false);

          this.refreshDashboard(false);

        },

        error: () => {

          this.actionMessage.set(
            'No se pudo mostrar el panel.'
          );

          this.actionLoading.set(false);

        }

      });

  }


  // ==============================
  // OCULTAR COMANDOS
  // ==============================

  hideCommands(): void {

    this.actionLoading.set(true);

    this.actionMessage.set('');

    this.zeroUiApi
      .hideCommands()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({

        next: () => {

          this.actionMessage.set(
            'Panel de comandos ocultado.'
          );

          this.actionLoading.set(false);

          this.refreshDashboard(false);

        },

        error: () => {

          this.actionMessage.set(
            'No se pudo ocultar el panel.'
          );

          this.actionLoading.set(false);

        }

      });

  }


  // ==============================
  // FORMATO DE DURACIÓN
  // ==============================

  private errorRateValue(sessionData: SessionMetrics): number | null {
    const total = sessionData.total_events;
    if (typeof total !== 'number' || !Number.isFinite(total) || total <= 0) return null;
    const errors = sessionData.error_events;
    if (typeof errors === 'number' && Number.isFinite(errors) && errors >= 0) {
      return (errors / total) * 100;
    }
    const rate = sessionData.error_rate;
    if (typeof rate === 'number' && Number.isFinite(rate) && rate >= 0) {
      return rate * 100;
    }
    return null;
  }

  errorRateText(sessionData: SessionMetrics): string {
    const percent = this.errorRateValue(sessionData);
    return percent === null ? 'No evaluable' : `${percent.toFixed(2)} %`;
  }

  errorRateWarning(sessionData: SessionMetrics): boolean {
    const percent = this.errorRateValue(sessionData);
    return percent !== null && percent > 0;
  }

  formatDuration(
    seconds: number | null | undefined
  ): string {
    if (seconds == null || !Number.isFinite(seconds)) return 'No disponible';

    const totalSeconds =
      Math.floor(seconds);

    const minutes =
      Math.floor(
        totalSeconds / 60
      );

    const remainingSeconds =
      totalSeconds % 60;

    return (
      String(minutes).padStart(2, '0')
      + ':'
      + String(remainingSeconds).padStart(2, '0')
    );

  }

}
