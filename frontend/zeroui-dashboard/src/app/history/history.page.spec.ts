import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting, HttpTestingController } from '@angular/common/http/testing';
import { HistoryPage } from './history.page';
import { ControlService } from '../core/services/control.service';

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
