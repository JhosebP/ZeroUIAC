import { Injectable, inject, signal } from '@angular/core';
import { HttpClient, HttpInterceptorFn } from '@angular/common/http';
import { Subject, takeUntil, tap, throwError } from 'rxjs';

interface Challenge { code: string; proof: string }

@Injectable({providedIn: 'root'})
export class ControlService {
  private http = inject(HttpClient);
  private challenge?: Challenge;
  private token = '';
  private ended = new Subject<void>();
  readonly authorized = signal(false);
  readonly code = signal('');
  readonly message = signal('Abra la vinculación en el panel nativo.');
  readonly busy = signal(false);

  request(): void {
    if (this.busy() || this.authorized()) return;
    this.clear();
    this.busy.set(true);
    this.http.post<Challenge>('/api/link', {}).subscribe({
      next: body => {
        this.challenge = body;
        this.code.set(body.code);
        this.message.set('Compare el código y apruebe en la ventana nativa antes de continuar.');
        this.busy.set(false);
      },
      error: () => this.clear()
    });
  }

  exchange(): void {
    if (this.busy() || !this.challenge) return;
    this.busy.set(true);
    this.http.post<{token?: string}>('/api/exchange', this.challenge).subscribe({
      next: body => {
        this.busy.set(false);
        if (!body.token) {
          this.message.set('Aprobación pendiente.');
          return;
        }
        this.token = body.token;
        this.code.set('');
        this.challenge = undefined;
        this.authorized.set(true);
        this.message.set('Panel autorizado');
      },
      error: () => this.clear()
    });
  }

  revoke(): void {
    if (!this.authorized() || this.busy()) return;
    this.busy.set(true);
    this.http.post('/api/revoke', {}).subscribe({
      next: () => this.clear(),
      error: () => {
        this.clear();
        this.message.set('Revocación sin confirmar. Revoque en el panel nativo.');
      }
    });
  }

  clear(): void {
    this.token = '';
    this.challenge = undefined;
    this.authorized.set(false);
    this.code.set('');
    this.busy.set(false);
    this.message.set('Sin autorización. Abra la vinculación en el panel nativo.');
    this.ended.next();
  }

  dispatch(...[request, next]: Parameters<HttpInterceptorFn>) {
    if (!this.token) return throwError(() => new Error('Sin autorización'));
    return next(request.clone({setHeaders: {Authorization: 'Bearer ' + this.token}})).pipe(
      tap({error: error => { if (error.status === 401) this.clear(); }}),
      takeUntil(this.ended)
    );
  }
}

export const localControl: HttpInterceptorFn = (request, next) => {
  if (!/^\/api\/(status|adaptation|commands|session|commands\/(show|hide)|system\/(activate|suspend)|revoke)$/.test(request.urlWithParams)) {
    return next(request);
  }
  if (new URL(request.url, document.baseURI).origin !== location.origin) {
    return throwError(() => new Error('Origen inválido'));
  }
  return inject(ControlService).dispatch(request, next);
};
