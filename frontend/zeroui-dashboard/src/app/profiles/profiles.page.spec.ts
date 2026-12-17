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
