import { expect, Page, test } from '@playwright/test';

async function pair(page: Page, scope: 'engine' | 'administration') {
  const hits: string[] = [];
  const id = '7c06a048-384a-4b7e-8007-336ad4e127c3';
  const profiles: object[] = [];
  const settings = {sensitivity_x:2, sensitivity_y:2, dead_zone:2, microphone_gain:1,
    microphone_sample_rate:16000, selected_limb:'derecha'};
  let active = true;
  let measurements = 0;
  await page.route('**/api/**', async route => {
    const req = route.request();
    const name = new URL(req.url()).pathname.slice(5);
    hits.push(name);
    const reply = (json: unknown) => route.fulfill({json});
    if (name === 'link') return reply({code:'ejemplo', proof:'synthetic'});
    if (name === 'exchange') return reply({token:'test-only'});
    expect(req.headers()['authorization']).toBe('Bearer test-only');
    if (name === 'context') return reply({scope, channels:['voice'], profile_name:'Prueba'});
    if (name === 'profiles' && req.method() === 'POST') {
      const body = req.postDataJSON();
      expect(body.revision).toBeNull();
      profiles.push({id,name:body.name,mode:body.mode,status:'pending',enabled:true,has_draft:false});
      return reply({profile_id:id,saved:true});
    }
    if (name === 'profiles') return reply({profiles, revision:profiles.length ? 'a'.repeat(64) : null});
    if (name === 'profiles/' + id) return reply({profile:profiles[0],channels:['voice'],revision:'a'.repeat(64), settings});
    if (name === 'profiles/' + id + '/capture') {
      if (req.method() === 'POST') {
        expect(req.postDataJSON().kind).toBe('neutral');
        measurements++;
        return reply({pending:true});
      }
      if (measurements === 1) return reply({state:'cancelled'});
      return reply({state:'ready', reference:'synthetic-only', remaining_ms:60000});
    }
    if (name === 'profiles/' + id + '/manual') {
      expect(req.postDataJSON().settings.microphone_gain).toBe(1.25);
      return reply({saved:true, profile_id:id});
    }
    if (name === 'system/suspend' || name === 'system/activate') {
      active = name === 'system/activate';
      return reply({success:true,active,suspended:!active});
    }
    if (name === 'status') return reply({active,suspended:!active,commands_visible:false,voice_mode:'commands'});
    if (name === 'session') return reply({session_active:false});
    if (name === 'adaptation') return reply({weights:{head:1,limb:1,voice:1,gesture:1},
      epsilon:.1,q_states:0,head_sensitivity_factor:1,limb_sensitivity_factor:1,last_reward:null});
    if (name === 'devices') return reply({devices:[]});
    if (name === 'fatigue') return reply({level:'unavailable',score:null,components:{},coverage:'unavailable'});
    if (name === 'adaptation/safety') return reply({enabled:true,policy_configured:true,state:'waiting'});
    if (name === 'history/page') return reply({items:[],next_cursor:null,excluded_count:0});
    if (name === 'commands') return reply({system:['Zero UI suspender'],gestures:[],execution:[],modes:[]});
    if (name === 'revoke') return reply({});
    return route.fulfill({status:404});
  });
  await page.goto('/');
  const start = page.getByRole('button', {name:'Solicitar vinculación'});
  await expect(start).toBeVisible();
  expect(hits).toEqual([]);
  const box = await start.boundingBox();
  expect(box?.height).toBeGreaterThanOrEqual(48);
  await start.focus();
  await page.keyboard.press('Enter');
  await page.getByRole('button', {name:'Completar vinculación'}).click();
  await expect(page.getByRole('navigation')).toBeVisible();
  return hits;
}

test('control, navegación y revocación', async ({page}) => {
  const hits = await pair(page,'engine');
  await page.getByText('Suspender ZeroUI', {exact:true}).click();
  await page.getByText('Activar ZeroUI', {exact:true}).click();
  await page.getByRole('link',{name:'Historial'}).click();
  await expect(page.getByText('No hay sesiones disponibles', {exact:false})).toBeVisible();
  await page.getByRole('link',{name:'Ayuda'}).click();
  await expect(page.getByRole('heading',{name:'Catálogo de comandos'})).toBeVisible();
  await page.getByRole('button',{name:'Desvincular'}).click();
  await expect(page.getByText('Solicitar vinculación')).toBeVisible();
  expect(hits.filter(s=>s==='system/activate')).toHaveLength(1);
  expect(hits.filter(s=>s==='link')).toHaveLength(1);
});

test('el control de seguridad es visible y operable con teclado a 320 px', async ({page}) => {
  await page.setViewportSize({width:320, height:720});
  await pair(page, 'engine');
  const control = page.getByRole('button', {name:'Suspender ZeroUI'});
  await expect(control).toBeVisible();
  await expect(control).toHaveAccessibleDescription(/mantiene la escucha/);
  await page.getByRole('button', {name:'Desvincular'}).focus();
  await page.keyboard.press('Tab');
  await expect(control).toBeFocused();
  await expect(control).toHaveCSS('outline-style', 'solid');
  expect((await control.boundingBox())?.height).toBeGreaterThanOrEqual(48);
  await page.keyboard.press('Enter');
  await expect(page.getByRole('button', {name:'Activar ZeroUI'})).toBeVisible();
  expect(await page.locator('.viewport').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
});

test('catálogo y formulario manual sin control del motor', async ({page}) => {
  const hits = await pair(page,'administration');
  await page.getByRole('link',{name:'Perfiles',exact:true}).click();
  await page.getByLabel('Nombre nuevo').fill('Perfil de prueba');
  await page.getByRole('button',{name:'Crear perfil'}).click();
  await page.getByLabel('Ganancia de micrófono').fill('1.25');
  await page.getByRole('button',{name:'Guardar configuración manual'}).click();
  await expect.poll(()=>hits.some(s=>s.endsWith('/manual'))).toBeTruthy();
  expect(hits).not.toContain('status');
  expect(hits).not.toContain('session');
});

test('cancelar y repetir una medición conserva el formulario y exige guardar', async ({page}) => {
  const hits = await pair(page, 'administration');
  await page.getByRole('link', {name:'Perfiles', exact:true}).click();
  await page.getByLabel('Nombre nuevo').fill('Perfil sintético');
  await page.getByRole('button', {name:'Crear perfil'}).click();
  await page.getByLabel('Ganancia de micrófono').fill('1.25');
  await page.getByRole('checkbox', {name:'Cabeza'}).check();
  const measure = page.getByRole('button', {name:'Medir posición neutral'});
  await measure.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('alert')).toContainText('Medición cancelada');
  await expect(measure).toBeFocused();
  await expect(page.getByLabel('Ganancia de micrófono')).toHaveValue('1.25');
  await page.keyboard.press('Enter');
  await expect(page.getByText(/Medición completada/)).toBeVisible();
  const save = page.getByRole('button', {name:'Guardar configuración manual'});
  await expect(save).toBeFocused();
  expect(hits.some(s => s.endsWith('/manual'))).toBe(false);
  await page.keyboard.press('Enter');
  await expect.poll(() => hits.filter(s => s.endsWith('/manual')).length).toBe(1);
});
