import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { provideHttpClientTesting, HttpTestingController } from '@angular/common/http/testing';
import { localControl } from '../core/services/control.service';
import type { ComponentFixture } from '@angular/core/testing';
import { TestBed } from '@angular/core/testing';

import { HomePage } from './home.page';

describe('HomePage', () => {
  let component: HomePage;
  let fixture: ComponentFixture<HomePage>;

  beforeEach(async () => {
    TestBed.configureTestingModule({providers: [provideHttpClient(withInterceptors([localControl])), provideHttpClientTesting()]});
    fixture = TestBed.createComponent(HomePage);
    component = fixture.componentInstance;
    fixture.detectChanges();
  });

  it('requires pairing and stops on revocation without repeating a control', () => {
    const http = TestBed.inject(HttpTestingController);
    http.expectNone('/api/status');
    component.control.request();
    http.expectOne('/api/link').flush({code: 'example', proof: 'synthetic'});
    component.control.exchange();
    http.expectOne('/api/exchange').flush({token: 'temporary'});
    fixture.detectChanges();
    http.expectOne('/api/context').flush({scope: 'engine', mode: 'unassigned', channels: [], capabilities: []});
    fixture.detectChanges();
    const reads = http.match(r => r.method === 'GET');
    expect(reads.length).toBe(4);
    reads.forEach(req => expect(req.request.headers.get('Authorization')).toBe('Bearer temporary'));
    component.activateZeroUi();
    http.expectOne('/api/system/activate').flush({}, {status: 401, statusText: 'Denied'});
    fixture.detectChanges();
    expect(component.control.authorized()).toBe(false);
    expect(reads.every(req => req.cancelled)).toBe(true);
    component.refreshDashboard();
    http.verify();
  });

  it('should create', () => {
    expect(component).toBeTruthy();
  });

  it('identifica la acción de seguridad, la escucha y el estado sin depender del color', () => {
    component.control.authorized.set(true);
    const status = {active:true, suspended:false, voice_mode:'comandos', zoom_enabled:false, commands_visible:false};
    component.status.set(status);
    fixture.detectChanges();
    const root = fixture.nativeElement;
    const action = root.querySelector('button.safety-control');
    expect(action.textContent.trim()).toBe('Suspender ZeroUI');
    expect(action.getAttribute('aria-describedby')).toBe('safety-help');
    expect(root.querySelector('#safety-help').textContent).toContain('mantiene la escucha');
    expect(root.querySelector('#safety-help').textContent).toContain('Retirar permisos y salir');
    action.focus();
    expect(document.activeElement).toBe(action);
    component.status.set({...status, active:false, suspended:true});
    component.actionLoading.set(true);
    fixture.detectChanges();
    expect(action.disabled).toBe(true);
    expect(action.textContent.trim()).toBe('Activar ZeroUI');
    expect(root.querySelector('.suspended').textContent).toContain('SUSPENDIDO');
  });

  it('distingue la consulta inicial del error y los recuentos desconocidos de cero', () => {
    component.control.authorized.set(true);
    component.session.set({session_active:true,total_events:10,error_events:3,error_rate:0.3});
    fixture.detectChanges();
    const root = fixture.nativeElement;
    expect(root.querySelector('.connection-status').textContent).toContain('Comprobando');
    expect(root.querySelector('.metric-warning small').textContent).toContain('Atención');
    expect(root.textContent).toContain('—');
    component.error.set(true);
    fixture.detectChanges();
    expect(root.querySelector('[role=alert]').textContent).toContain('Reintentar');
    expect(root.querySelector('.connection-status').textContent).toContain('desconectado');
  });

  it('no presenta la tasa de error como evaluable sin eventos', () => {
    expect(component.errorRateText({session_active: true, total_events: 0, error_events: 0, error_rate: 0}))
      .toBe('No evaluable');
    expect(component.errorRateText({session_active: true, error_rate: 0})).toBe('No evaluable');
    expect(component.errorRateText({session_active: true, total_events: 10, error_events: 0, error_rate: 0}))
      .toBe('0.00 %');
    expect(component.errorRateWarning({session_active: true, total_events: 10, error_events: 0, error_rate: 0}))
      .toBe(false);
  });

  it('presenta 0 %, éxito parcial y 100 % con denominador positivo', () => {
    expect(component.errorRateText({session_active: true, total_events: 10, error_events: 0, error_rate: 0}))
      .toBe('0.00 %');
    expect(component.errorRateText({session_active: true, total_events: 100, error_events: 25, error_rate: 0.25}))
      .toBe('25.00 %');
    expect(component.errorRateText({session_active: true, total_events: 10, error_events: 10, error_rate: 1}))
      .toBe('100.00 %');
    expect(component.errorRateWarning({session_active: true, total_events: 100, error_events: 25, error_rate: 0.25}))
      .toBe(true);
    expect(component.errorRateWarning({session_active: true, total_events: 10, error_events: 10, error_rate: 1}))
      .toBe(true);
  });

  it('muestra la tasa de error de la tarjeta como no evaluable sin eventos', () => {
    component.control.authorized.set(true);
    component.session.set({session_active: true, total_events: 0, error_events: 0, error_rate: 0});
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('No evaluable');
    expect(fixture.nativeElement.textContent).not.toContain('0.00 %');
    expect(fixture.nativeElement.textContent).toContain('No disponible');
    component.session.set({session_active:true,duration_seconds:120,active_seconds:75,
      suspended_seconds:45,idle_seconds:0});
    fixture.detectChanges();
    for (const value of ['02:00','01:15','00:45','00:00']) {
      expect(fixture.nativeElement.textContent).toContain(value);
    }

    component.session.set({session_active: true, total_events: 10, error_events: 0, error_rate: 0});
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('0.00 %');
  });
});
