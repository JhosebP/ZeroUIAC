import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { Injectable, DestroyRef, inject, signal } from '@angular/core';
import { HttpClient, HttpInterceptorFn } from '@angular/common/http';
import { Subject, takeUntil, tap, throwError, timer, exhaustMap, timeout } from 'rxjs';

import { Context } from '../models/context.model';

interface Challenge { code: string; proof: string }

@Injectable({providedIn: 'root'})
export class ControlService {
  private http = inject(HttpClient);
  private destroy = inject(DestroyRef);
  private challenge?: Challenge;
  private token = '';
  private ended = new Subject<void>();
  readonly context = signal<Context | null>(null);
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
        this.busy.set(true);
        this.http.get<Context>('/api/context').subscribe({
          next: context => {
            this.context.set(context);
            this.authorized.set(true);
            this.busy.set(false);
            this.message.set('Panel autorizado');
            // Views with no polling (profiles, history, help) must also notice native revocation.
            timer(5000, 5000).pipe(
              exhaustMap(() => this.http.get<Context>('/api/context').pipe(timeout(8000))),
              takeUntil(this.ended), takeUntilDestroyed(this.destroy)
            ).subscribe({
              next: live => {
                if (live.scope !== context.scope || live.mode !== context.mode) this.clear();
              },
              error: () => this.clear()
            });
          },
          error: () => this.clear()
        });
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
    this.context.set(null);
    this.authorized.set(false);
    this.code.set('');
    this.busy.set(false);
    this.message.set('Sin autorización. Abra la vinculación en el panel nativo.');
    this.ended.next();
  }

  dispatch(...[request, next]: Parameters<HttpInterceptorFn>) {
    if (!this.token) return throwError(() => new Error('Sin autorización'));
    return next(request.clone({setHeaders: {Authorization: 'Bearer ' + this.token}})).pipe(
      tap({error: error => {
        if (error.status === 401 || error.status === 0) {
          this.clear();
          if (error.status === 0) this.message.set('Conexión perdida. Comprueba la ventana nativa y vuelve a vincular.');
        }
        if (error.status === 403) this.message.set('Operación prohibida en este contexto.'); }}),
      takeUntil(this.ended)
    );
  }
}

const profile = /^\/api\/profiles\/[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}(.*)$/;

export function protectedRoute(method: string, path: string): boolean {
  const suffix = profile.exec(path)?.[1];
  if (method === 'GET') {
    return /^\/api\/(context|status|adaptation|adaptation\/safety|commands|session|devices|fatigue|profiles)$/.test(path)
      || suffix === '' || suffix === '/capture';
  }
  return method === 'POST' && (
    /^\/api\/(commands\/(show|hide)|system\/(activate|suspend)|revoke|profiles|profiles\/selection|history\/(page|detail)|adaptation\/enabled)$/.test(path)
    || (suffix !== undefined && /^\/(rename|enabled|channels|manual|capture|assisted\/(begin|channels|voice|limb|pose|verify|confirm|cancel))$/.test(suffix))
  );
}

export const localControl: HttpInterceptorFn = (request, next) => {
  if (!protectedRoute(request.method, request.urlWithParams)) {
    return next(request);
  }
  if (new URL(request.url, document.baseURI).origin !== location.origin) {
    return throwError(() => new Error('Origen inválido'));
  }
  return inject(ControlService).dispatch(request, next);
};
