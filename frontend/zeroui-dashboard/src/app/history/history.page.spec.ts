import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting, HttpTestingController } from '@angular/common/http/testing';
import { HistoryPage } from './history.page';
import { ControlService } from '../core/services/control.service';

const fatigue = {level: 'unavailable' as const, score: null, coverage: 'unavailable' as const, components: {}};

it('consulta historial sin enviar un identificador de perfil', () => {
  TestBed.configureTestingModule({providers:[provideHttpClient(),provideHttpClientTesting()]});
  const http = TestBed.inject(HttpTestingController);
  TestBed.inject(ControlService).context.set({scope:'engine',mode:'personalized',channels:['voice'],profile_name:'test',capabilities:[]});
  const fixture = TestBed.createComponent(HistoryPage);
  const first = http.expectOne('/api/history/page');
  expect(first.request.body).toEqual({cursor:null,limit:10});
  first.flush({items:[],next_cursor:'page2',excluded_count:1});
  fixture.detectChanges();
  expect(fixture.nativeElement.textContent).toContain('registros excluidos');
  fixture.componentInstance.show('session');
  const detail = http.expectOne('/api/history/detail');
  expect(detail.request.body).toEqual({session_id:'session'});
  detail.flush({}, {status:404,statusText:'Not found'});
  expect(fixture.componentInstance.detail()).toBeNull();
  http.verify();
});

it('presenta duraciones con máximo dos decimales y conserva los datos no disponibles', () => {
  TestBed.configureTestingModule({providers:[provideHttpClient(),provideHttpClientTesting()]});
  const http = TestBed.inject(HttpTestingController);
  TestBed.inject(ControlService).context.set({scope:'engine',mode:'personalized',channels:['voice'],profile_name:'test',capabilities:[]});
  const fixture = TestBed.createComponent(HistoryPage);
  const first = http.expectOne('/api/history/page');
  const base = {started_at:'2026-01-01T00:00:00Z',ended_at:'2026-01-01T00:12:11Z',total_events:1,error_events:0,fatigue};
  first.flush({items:[
    {session_id:'a',...base,duration_seconds:731.7660000000033},
    {session_id:'b',...base,duration_seconds:60},
    {session_id:'c',...base,duration_seconds:0},
    {session_id:'d',...base,duration_seconds:null}
  ],next_cursor:null,excluded_count:0});
  fixture.detectChanges();
  const list = fixture.nativeElement.textContent;
  expect(list).toContain('731.77 s');
  expect(list).toContain('60 s');
  expect(list).toContain('— s');
  expect(list).not.toContain('731.766');
  const sessions = Array.from(
    fixture.nativeElement.querySelectorAll('button.secondary') as NodeListOf<HTMLButtonElement>
  ).map(button => button.textContent?.trim() ?? '');
  expect(sessions.some(text => text.endsWith('· 0 s'))).toBe(true);
  const firstSession = fixture.nativeElement.querySelector('button.secondary');
  expect(firstSession.getAttribute('aria-label')).toContain('Ver sesión 1');
  firstSession.focus();

  fixture.componentInstance.show('a');
  const detail = http.expectOne('/api/history/detail');
  detail.flush({session_id:'a',...base,duration_seconds:731.7660000000033,metrics:{}});
  fixture.detectChanges();
  expect(fixture.nativeElement.textContent).toContain('Duración total 731.77 s');
  expect(document.activeElement?.id).toBe('history-title');
  expect(firstSession.getAttribute('aria-expanded')).toBe('true');
  expect(fixture.nativeElement.textContent).toContain('Tiempo activo sin suspensión — s');
  expect(fixture.nativeElement.textContent).toContain('Sin muestras suficientes');
  fixture.componentInstance.show('b');
  http.expectOne('/api/history/detail').flush({session_id:'b',...base,duration_seconds:60,
    active_seconds:45,suspended_seconds:15,idle_seconds:3,metrics:{},
    fatigue:{level:'low',score:0,coverage:'partial',components:{duration:0}}});
  fixture.detectChanges();
  const text = fixture.nativeElement.textContent;
  expect(text).toContain('Tiempo activo sin suspensión 45 s');
  expect(text).toContain('Tiempo suspendido 15 s');
  expect(text).toContain('al cierre 3 s');
  expect(text).toContain('Cobertura parcial');
  expect(text).toContain('0.00 de 1');
  http.verify();
});
