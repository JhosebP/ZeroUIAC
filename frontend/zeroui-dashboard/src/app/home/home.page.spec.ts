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
});
