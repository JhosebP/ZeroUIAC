import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting, HttpTestingController } from '@angular/common/http/testing';
import { vi } from 'vitest';
import { ControlService } from '../core/services/control.service';
import { ProfilesPage } from './profiles.page';

const url = '/api/profiles';

function setup(assistant = false) {
  TestBed.configureTestingModule({providers: [provideHttpClient(), provideHttpClientTesting()]});
  const http = TestBed.inject(HttpTestingController);
  TestBed.inject(ControlService).context.set({
    scope: 'administration', mode: null, profile_name: null, channels: [], capabilities: []
  });
  const fixture = TestBed.createComponent(ProfilesPage);
  const page = fixture.componentInstance;
  const catalog = {revision: 'abc', profiles: []};
  const settings = {sensitivity_x: 2, sensitivity_y: 3, dead_zone: 1, selected_limb: 'derecha',
    microphone_gain: 1.2, microphone_sample_rate: 16000};
  http.expectOne(url).flush(catalog);
  page.load('abc');
  http.expectOne(url).flush(catalog);
  http.expectOne(url + '/abc').flush({
    revision: 'abc', profile: {id: 'abc', name: 'Perfil'}, settings,
    channels: ['voice', 'head'], neutral_recorded: true,
    draft: assistant ? {pending: [], review_fields: ['neutral'], channels: ['voice','head'], settings} : null
  });
  fixture.detectChanges();
  return {http, fixture, page, d: page.detail()!};
}

it('lleva el foco al paso y exige elegir ante una neutral diferente', () => {
  const {http, fixture, page, d} = setup(true);
  expect(fixture.nativeElement.querySelector('#save-measurement').disabled).toBe(true);
  expect(fixture.nativeElement.querySelector('#measurement-help').textContent).toContain('Esc');
  expect(document.activeElement?.textContent).toContain('Revisar los valores');
  page.step(d, 'confirm');
  fixture.detectChanges();
  expect(document.activeElement?.id).toBe('review-neutral');
  http.expectNone(url + '/abc/assisted/confirm');
  const dialog = vi.spyOn(window, 'confirm').mockReturnValue(true);
  try {
    page.resolutions.neutral = 'current';
    page.step(d, 'confirm');
    const request = http.expectOne(url + '/abc/assisted/confirm');
    expect(request.request.body).toEqual({revision: 'abc', resolutions: {neutral:'current'}});
    request.flush({}, {status:409,statusText:'Conflict'});
    expect(page.error()).toContain('Conflicto');
    http.verify();
  } finally {
    dialog.mockRestore();
  }
});

it('explica la selección pendiente y conserva el botón deshabilitado hasta estar listo', () => {
  const {fixture, page, d} = setup();
  const button = fixture.nativeElement.querySelector('[aria-describedby="selection-help"]');
  page.detail.set({...d, profile:{...d.profile, enabled:true, status:'pending'}});
  fixture.detectChanges();
  expect(button.disabled).toBe(true);
  expect(fixture.nativeElement.querySelector('#selection-help').textContent).toContain('Completa y guarda');
  page.detail.set({...d, profile:{...d.profile, enabled:true, status:'ready'}});
  fixture.detectChanges();
  expect(button.disabled).toBe(false);
  expect(fixture.nativeElement.querySelector('#selection-help').textContent).toContain('listo para seleccionar');
});

it('enfoca el campo inválido y asocia el mensaje sin perder ajustes', () => {
  const {http, fixture, page, d} = setup();
  d.settings.microphone_gain = 0;
  page.manual(d);
  fixture.detectChanges();
  const field = document.activeElement;
  expect(field?.id).toBe('gain');
  expect(field?.getAttribute('aria-invalid')).toBe('true');
  expect(field?.getAttribute('aria-describedby')).toBe('profile-error');
  expect(document.getElementById('profile-error')?.textContent).toContain('ganancia');
  expect(d.settings.sensitivity_y).toBe(3);
  http.verify();
});

it('limpia una referencia rechazada por el servidor y ofrece medir de nuevo', async () => {
  const {http, fixture, page, d} = setup();
  page.measure(d);
  http.expectOne(url + '/abc/capture').flush({pending:true});
  await new Promise(resolve => setTimeout(resolve, 10));
  http.expectOne(url + '/abc/capture').flush({state:'ready',reference:'synthetic',remaining_ms:60000});
  fixture.detectChanges();
  expect(document.activeElement?.id).toBe('save-measurement');
  page.manual(d);
  http.expectOne(url + '/abc/manual').flush({detail:'measurement_expired'}, {status:409,statusText:'Conflict'});
  fixture.detectChanges();
  expect(page.neutralRef).toBeNull();
  expect(page.error()).toContain('venció');
  expect(document.activeElement?.id).toBe('measure');
  expect(page.detail()?.settings.microphone_gain).toBe(1.2);
  http.verify();
});

it('al vencer en el asistente devuelve el foco a Medir si Guardar se deshabilita', async () => {
  const {http, fixture, page, d} = setup(true);
  vi.useFakeTimers();
  try {
    page.measure(d);
    http.expectOne(url + '/abc/capture').flush({pending:true});
    await vi.advanceTimersByTimeAsync(0);
    http.expectOne(url + '/abc/capture').flush({state:'ready',reference:'test',remaining_ms:700});
    fixture.detectChanges();
    expect(document.activeElement?.id).toBe('save-measurement');
    await vi.advanceTimersByTimeAsync(700);
    fixture.detectChanges();
    expect(document.activeElement?.id).toBe('measure');
    expect(page.neutralRef).toBeNull();
    http.verify();
  } finally {
    vi.useRealTimers();
  }
});

it('caduca localmente sin guardar ni quitar el foco de edición', async () => {
  const {http, fixture, page, d} = setup();
  vi.useFakeTimers();
  try {
    page.measure(d);
    http.expectOne(url + '/abc/capture').flush({pending:true});
    await vi.advanceTimersByTimeAsync(0);
    http.expectOne(url + '/abc/capture').flush({state:'ready',reference:'test',remaining_ms:1234});
    fixture.detectChanges();
    document.getElementById('gain')!.focus();
    await vi.advanceTimersByTimeAsync(1234);
    fixture.detectChanges();
    expect(document.activeElement?.id).toBe('gain');
    expect(page.neutralRef).toBeNull();
    expect(page.error()).toContain('venció');
    http.verify();
  } finally {
    vi.useRealTimers();
  }
});
