import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { provideHttpClientTesting, HttpTestingController } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';

import { AppComponent } from './app.component';
import { routes } from './app.routes';
import { ControlService, localControl } from './core/services/control.service';

const adminContext = {scope: 'administration' as const, mode: null, channels: [], profile_name: null, capabilities: []};
const catalog = {
  revision: 'rev-1', selected_id: null, selection_uncertain: false,
  profiles: [{id: 'p1', name: 'Perfil sintético', enabled: true, mode: 'manual' as const, status: 'ready' as const, has_draft: false}]
};
const scrollToDescriptor = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTo');

beforeAll(() => {
  if (typeof Element.prototype.scrollTo !== 'function') {
    Object.defineProperty(Element.prototype, 'scrollTo', {configurable: true, value: () => undefined});
  }
});

afterAll(() => {
  if (scrollToDescriptor) Object.defineProperty(Element.prototype, 'scrollTo', scrollToDescriptor);
  else delete (Element.prototype as {scrollTo?: unknown}).scrollTo;
});

async function openApp() {
  await TestBed.configureTestingModule({
    imports: [AppComponent],
    providers: [provideRouter(routes), provideHttpClient(), provideHttpClientTesting()],
  }).compileComponents();
  const http = TestBed.inject(HttpTestingController);
  const control = TestBed.inject(ControlService);
  const router = TestBed.inject(Router);
  control.context.set(adminContext);
  control.authorized.set(true);
  const fixture = TestBed.createComponent(AppComponent);
  fixture.detectChanges();
  return {http, control, router, fixture};
}

describe('AppComponent', () => {
  it('should create the app', async () => {
    await TestBed.configureTestingModule({
      imports: [AppComponent],
      providers: [provideRouter([]), provideHttpClient()],
    }).compileComponents();

    const fixture = TestBed.createComponent(AppComponent);
    const app = fixture.componentInstance;
    expect(app).toBeTruthy();
  });

  it('navega Inicio -> Perfiles -> Inicio -> Perfiles con carga explícita y sin conservar el catálogo anterior', async () => {
    const {http, router, fixture} = await openApp();
    await router.navigateByUrl('/home');
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Administrar perfiles');

    await router.navigateByUrl('/profiles');
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Cargando catálogo de perfiles…');
    http.expectOne('/api/profiles').flush(catalog);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Perfil sintético');

    await router.navigateByUrl('/home');
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Administrar perfiles');
    expect(fixture.nativeElement.textContent).not.toContain('Perfil sintético');

    await router.navigateByUrl('/profiles');
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Cargando catálogo de perfiles…');
    expect(fixture.nativeElement.textContent).not.toContain('Perfil sintético');
    http.expectOne('/api/profiles').flush(catalog);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Perfil sintético');
    http.verify();
  });

  it('respeta la pantalla de vinculación y retira el catálogo al recibir un 401', async () => {
    await TestBed.configureTestingModule({
      imports: [AppComponent],
      providers: [provideRouter(routes), provideHttpClient(withInterceptors([localControl])), provideHttpClientTesting()],
    }).compileComponents();
    const http = TestBed.inject(HttpTestingController);
    const control = TestBed.inject(ControlService);
    const router = TestBed.inject(Router);
    const fixture = TestBed.createComponent(AppComponent);
    fixture.detectChanges();

    control.request();
    http.expectOne('/api/link').flush({code: '123456', proof: 'synthetic'});
    control.exchange();
    http.expectOne('/api/exchange').flush({token: 'synthetic-token'});
    http.expectOne('/api/context').flush(adminContext);
    fixture.detectChanges();
    expect(control.authorized()).toBe(true);

    await router.navigateByUrl('/profiles');
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Cargando catálogo de perfiles…');
    const request = http.expectOne('/api/profiles');
    expect(request.request.headers.get('Authorization')).toBe('Bearer synthetic-token');
    request.flush({detail: 'unauthorized'}, {status: 401, statusText: 'Unauthorized'});
    fixture.detectChanges();

    const text = fixture.nativeElement.textContent;
    expect(control.authorized()).toBe(false);
    expect(text).toContain('Vincular este navegador');
    expect(text).not.toContain('Perfil sintético');
    expect(text).not.toContain('Cargando catálogo de perfiles…');
    http.verify();
  });

  it('respeta la pantalla de vinculación y retira el catálogo al revocar', async () => {
    const {http, control, router, fixture} = await openApp();
    await router.navigateByUrl('/profiles');
    fixture.detectChanges();
    http.expectOne('/api/profiles').flush(catalog);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Perfil sintético');

    control.revoke();
    http.expectOne('/api/revoke').flush({});
    fixture.detectChanges();
    const text = fixture.nativeElement.textContent;
    expect(text).toContain('Vincular este navegador');
    expect(text).not.toContain('Perfil sintético');
    expect(text).not.toContain('Cargando catálogo de perfiles…');
    http.verify();
  });
});
