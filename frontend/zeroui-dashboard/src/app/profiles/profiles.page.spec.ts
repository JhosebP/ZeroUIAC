import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting, HttpTestingController } from '@angular/common/http/testing';
import { ProfilesPage } from './profiles.page';
import { ControlService } from '../core/services/control.service';

it('conserva revisión y retoma el paso de voz del borrador', () => {
  TestBed.configureTestingModule({providers:[provideHttpClient(),provideHttpClientTesting()]});
  const http = TestBed.inject(HttpTestingController);
  TestBed.inject(ControlService).context.set({scope:'administration',mode:null,channels:[],profile_name:null,capabilities:[]});
  const fixture = TestBed.createComponent(ProfilesPage);
  const page = fixture.componentInstance;
  const catalog = {revision:'a',profiles:[]};
  http.expectOne('/api/profiles').flush(catalog);
  page.load('abc');
  http.expectOne('/api/profiles').flush(catalog);
  http.expectOne('/api/profiles/abc').flush({revision:'a',profile:{id:'abc',name:'x'},channels:['voice'],
    draft:{pending:['voice'],channels:['voice'],settings:{microphone_gain:1,microphone_sample_rate:16000}}});
  fixture.detectChanges();
  expect(fixture.nativeElement.textContent).toContain('Guardar voz');
  page.step(page.detail()!, 'voice', {gain:1,sample_rate:16000});
  const write = http.expectOne('/api/profiles/abc/assisted/voice');
  expect(write.request.body).toEqual({gain:1,sample_rate:16000,revision:'a'});
  write.flush({}, {status:409,statusText:'Conflict'});
  expect(page.error()).toContain('Conflicto');
  expect(page.detail()?.draft?.pending).toEqual(['voice']);
  http.verify();
});

const adminContext = {scope: 'administration' as const, mode: null, channels: [], profile_name: null, capabilities: []};
const readyCatalog = {
  revision: 'rev-1', selected_id: null, selection_uncertain: false,
  profiles: [{id: 'p1', name: 'Perfil sintético', enabled: true, mode: 'manual' as const, status: 'ready' as const, has_draft: false}]
};
const emptyCatalog = {revision: 'rev-1', selected_id: null, selection_uncertain: false, profiles: []};

function openProfiles() {
  TestBed.configureTestingModule({providers:[provideHttpClient(),provideHttpClientTesting()]});
  const http = TestBed.inject(HttpTestingController);
  TestBed.inject(ControlService).context.set(adminContext);
  const fixture = TestBed.createComponent(ProfilesPage);
  fixture.detectChanges();
  const request = http.expectOne('/api/profiles');
  return {http, fixture, page: fixture.componentInstance, request};
}

it('anuncia la carga inicial y no simula un catálogo vacío mientras espera', () => {
  const {http, fixture, page, request} = openProfiles();
  const text = fixture.nativeElement.textContent;
  expect(text).toContain('Cargando catálogo de perfiles…');
  expect(text).not.toContain('No hay perfiles todavía.');
  const loading = fixture.nativeElement.querySelector('#catalog-loading');
  expect(loading?.getAttribute('role')).toBe('status');
  expect(loading?.textContent).toContain('Cargando catálogo de perfiles…');
  expect(fixture.nativeElement.querySelector('button.secondary')?.disabled).toBe(true);

  request.flush(readyCatalog);
  fixture.detectChanges();
  expect(fixture.nativeElement.textContent).toContain('Perfil sintético');
  expect(fixture.nativeElement.textContent).not.toContain('Cargando catálogo de perfiles…');
  expect(page.catalog()?.revision).toBe('rev-1');
  http.verify();
});

it('distingue un catálogo vacío legítimo de la carga y del error', () => {
  const {http, fixture, request} = openProfiles();
  request.flush(emptyCatalog);
  fixture.detectChanges();
  const text = fixture.nativeElement.textContent;
  expect(text).not.toContain('Cargando catálogo de perfiles…');
  expect(text).toContain('No hay perfiles todavía.');
  expect(fixture.nativeElement.querySelector('#profile-error')).toBeNull();
  expect(fixture.nativeElement.querySelector('button.secondary')?.disabled).toBe(false);
  http.verify();
});

it('muestra el error 503, conserva el reintento y no presenta un vacío legítimo', () => {
  const {http, fixture, request} = openProfiles();
  request.flush({}, {status: 503, statusText: 'Service Unavailable'});
  fixture.detectChanges();
  const text = fixture.nativeElement.textContent;
  const alert = fixture.nativeElement.querySelector('#profile-error');
  expect(alert?.getAttribute('role')).toBe('alert');
  expect(alert?.textContent).toContain('Resultado sin confirmar');
  expect(text).not.toContain('Cargando catálogo de perfiles…');
  expect(text).not.toContain('No hay perfiles todavía.');
  const retry = fixture.nativeElement.querySelector('button.secondary') as HTMLButtonElement;
  expect(retry.disabled).toBe(false);

  retry.click();
  fixture.detectChanges();
  expect(fixture.nativeElement.textContent).toContain('Cargando catálogo de perfiles…');
  http.expectOne('/api/profiles').flush(readyCatalog);
  fixture.detectChanges();
  expect(fixture.nativeElement.textContent).toContain('Perfil sintético');
  expect(fixture.nativeElement.querySelector('#profile-error')).toBeNull();
  http.verify();
});

it('oculta el catálogo anterior al actualizar y si la actualización falla', () => {
  const {http, fixture, page, request} = openProfiles();
  request.flush(readyCatalog);
  fixture.detectChanges();
  expect(fixture.nativeElement.textContent).toContain('Perfil sintético');

  page.load();
  fixture.detectChanges();
  expect(fixture.nativeElement.textContent).toContain('Cargando catálogo de perfiles…');
  expect(fixture.nativeElement.textContent).not.toContain('Perfil sintético');
  http.expectOne('/api/profiles').flush({}, {status: 503, statusText: 'Service Unavailable'});
  fixture.detectChanges();
  expect(fixture.nativeElement.textContent).toContain('Resultado sin confirmar');
  expect(fixture.nativeElement.textContent).not.toContain('Perfil sintético');
  expect(fixture.nativeElement.textContent).not.toContain('No hay perfiles todavía.');
  expect(page.catalog()).toBeNull();
  http.verify();
});
