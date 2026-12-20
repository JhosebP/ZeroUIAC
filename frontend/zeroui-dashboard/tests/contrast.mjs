// Run with node --test tests/contrast.mjs. Check the actual compiled palette.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { compile } from 'sass';

function luminance(hex) {
  const channels = hex.slice(1).match(/../g).map(pair => {
    const value = parseInt(pair, 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  });
  return channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722;
}

const css = compile('src/global.scss').css;
const palettes = [...css.matchAll(/\.viewport\s*\{([^{}]*--surface:[^{}]*)\}/g)]
  .map(match => Object.fromEntries([...match[1].matchAll(/--([\w-]+):\s*(#[\da-f]{6})/gi)]
    .map(([, name, color]) => [name, color])));
assert.equal(palettes.length, 2);

for (const [theme, colors] of [['claro', palettes[0]], ['oscuro', {...palettes[0], ...palettes[1]}]]) {
  test('Contraste del tema ' + theme, () => {
    function check(a, b, minimum) {
      const pair = [luminance(colors[a]), luminance(colors[b])];
      const ratio = (Math.max(...pair) + .05) / (Math.min(...pair) + .05);
      console.log(theme, a, b, ratio.toFixed(2));
      assert.ok(ratio >= minimum, a + '/' + b);
    }
    for (const background of ['surface', 'panel']) {
      for (const text of ['ink', 'muted', 'positive', 'caution', 'problem', 'accent']) {
        check(text, background, 4.5);
      }
      check('edge', background, 3);
    }
    check('accent', 'on-accent', 4.5);
    check('ring', 'highlight', 3);
  });
}
