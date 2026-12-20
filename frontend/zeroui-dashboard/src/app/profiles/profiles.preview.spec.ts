import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting, HttpTestingController } from '@angular/common/http/testing';
import { vi } from 'vitest';
import { ControlService } from '../core/services/control.service';
import { ProfilesPage } from './profiles.page';

const base = '/api/profiles';
const capture = base + '/abc/capture';

function startCapture() {
  TestBed.configureTestingModule({providers: [provideHttpClient(), provideHttpClientTesting()]});
  const http = TestBed.inject(HttpTestingController);
  TestBed.inject(ControlService).context.set({
    scope: 'administration', mode: null, profile_name: null, channels: [], capabilities: []
  });
  const fixture = TestBed.createComponent(ProfilesPage);
  const page = fixture.componentInstance;
  const catalog = {revision:'abc', profiles:[]};
  http.expectOne(base).flush(catalog);
  page.load('abc');
  http.expectOne(base).flush(catalog);
  http.expectOne(base+'/abc').flush({
    revision:'abc', profile:{id:'abc', name:'Prueba'}, channels:['head','voice'], draft:null,
    settings:{microphone_gain:1.25, microphone_sample_rate:16000, sensitivity_x:2, sensitivity_y:3,
              dead_zone:1, selected_limb:'derecha'}
  });
  fixture.detectChanges();
  page.measure(page.detail()!);
  const request = http.expectOne(capture);
  expect(request.request.body).toEqual({revision:'abc',kind:'neutral'});
  request.flush({pending:true});
  return {http,fixture,page};
}

afterEach(() => vi.useRealTimers());

it('anuncia las fases y distingue una medición de la configuración guardada', async () => {
  vi.useFakeTimers();
  const {http,fixture,page} = startCapture();
  for (const [phase, label] of [
    ['permission','Alt+Tab'], ['preparing','Preparando'], ['searching','Buscando'],
    ['positioning','postura'], ['measuring','Medición en curso'], ['releasing','Cerrando']
  ]) {
    await vi.advanceTimersByTimeAsync(phase === 'permission' ? 0 : 1000);
    http.expectOne(capture).flush({state:'pending',phase});
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector('[role=status]').textContent).toContain(label);
    expect(page.neutralRef).toBeNull();
  }
  await vi.advanceTimersByTimeAsync(1000);
  http.expectOne(capture).flush({state:'ready',reference:'local',remaining_ms:60000});
  fixture.detectChanges();
  expect(page.message()).toContain('Medición completada');
  expect(page.message()).toContain('Guárdala');
  expect(fixture.nativeElement.querySelector('#measurement-help').textContent).toContain('pendiente de guardar');
  expect(fixture.nativeElement.querySelector('#save-measurement').getAttribute('aria-describedby')).toBe('measurement-help');
  expect(page.message()).not.toContain('Cambios guardados');
  http.verify();
  fixture.destroy();
});

it.each([
  ['cancelled', 'cancelada'], ['denied','no autorizada'], ['failed','incompleta'],
  ['expired','venció'], ['unavailable','no disponible']
])('conserva el formulario y permite repetir al recibir %s', async (state, label) => {
  vi.useFakeTimers();
  const {http, fixture, page} = startCapture();
  await vi.advanceTimersByTimeAsync(0);
  http.expectOne(capture).flush({state});
  fixture.detectChanges();
  expect(page.error()).toContain(label);
  expect(fixture.nativeElement.querySelector('#profile-error[role=alert]').textContent).toContain(label);
  const help = fixture.nativeElement.querySelector('#measurement-help').textContent;
  expect(help).toContain(state === 'expired' ? 'venció' : 'Esc');
  expect(page.neutralRef).toBeNull();
  expect(document.activeElement?.id).toBe('measure');
  expect(page.detail()?.settings.microphone_gain).toBe(1.25);
  await vi.advanceTimersByTimeAsync(2000);
  http.expectNone(capture);
  page.measure(page.detail()!);
  http.expectOne(capture).flush({pending:true});
  fixture.destroy();
  http.verify();
});

it('bloquea una nueva apertura cuando la liberación no se confirma', async () => {
  vi.useFakeTimers();
  const {http, fixture, page} = startCapture();
  await vi.advanceTimersByTimeAsync(0);
  http.expectOne(capture).flush({state:'failed', release_unknown:true});
  fixture.detectChanges();
  expect(page.error()).toContain('sin confirmar');
  expect(fixture.nativeElement.querySelector('#measurement-help').textContent).toContain('sin confirmar');
  expect(fixture.nativeElement.querySelector('#measure').disabled).toBe(true);
  page.measure(page.detail()!);
  http.verify();
});

it('al salir cancela la consulta pendiente sin actualizar una vista posterior', async () => {
  vi.useFakeTimers();
  const {http,fixture,page} = startCapture();
  await vi.advanceTimersByTimeAsync(0);
  const pending = http.expectOne(capture);
  fixture.destroy();
  expect(pending.cancelled).toBe(true);
  expect(page.neutralRef).toBeNull();
  await vi.advanceTimersByTimeAsync(4000);
  http.verify();
});

it('ante el marcador de liberación anterior no ofrece abrir de nuevo', async () => {
  vi.useFakeTimers();
  const {http,fixture,page} = startCapture();
  await vi.advanceTimersByTimeAsync(0);
  http.expectOne(capture).flush({detail:'release_pending'}, {status:503,statusText:'Unavailable'});
  fixture.detectChanges();
  expect(page.error()).toContain('sin confirmar');
  expect(fixture.nativeElement.querySelector('#measure').disabled).toBe(true);
  http.verify();
});
