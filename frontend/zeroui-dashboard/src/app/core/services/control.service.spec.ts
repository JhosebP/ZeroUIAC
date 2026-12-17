import { protectedRoute } from './control.service';

describe('Destinos de la credencial', () => {
  it('limita cada método al origen y destino previstos', () => {
    const id = '7c06a048-384a-4b7e-8007-336ad4e127c3';
    expect(protectedRoute('GET', '/api/context')).toBe(true);
    expect(protectedRoute('POST', '/api/profiles/' + id + '/manual')).toBe(true);
    for (const url of ['https://external.invalid/api/status', '/api/link', '/api/status?x=1',
      '/api/profiles/../../manual', '//localhost/api/session', '/api/profiles/' + id + '/manual']) {
      expect(protectedRoute('GET', url)).toBe(false);
    }
  });
});
