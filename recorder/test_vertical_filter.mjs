import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

// Load only the named function from the Node heredoc. Starting the recorder would open Chromium and NVENC.
const script = readFileSync(new URL('./record.sh', import.meta.url), 'utf8');
function load(name, globals = {}) {
  const source = script.match(new RegExp(`^function ${name}\\([^]*?^}`, 'm'));
  assert.ok(source, `missing ${name} in record.sh`);
  return new Function(...Object.keys(globals), `return (${source[0]});`)(...Object.values(globals));
}
const verticalFilter = load('verticalFilter');
const bg = 'rgb(16, 24, 32)';
const columns = { top: [0, 0, 810, 720], bottom: [832, 0, 432, 564], bg };
const cards = [columns.top, [832, 0, 432, 270], [832, 294, 432, 270]];
const render = boxes => verticalFilter({ boxes, bg }, 1280, 720);

test('two legacy columns reproduce the original filter byte for byte', () => {
  const original = '[0:v]scale=1280:720:flags=fast_bilinear,split=3[wide][v0][v1];[wide]format=yuv420p[h];' +
    '[v0]crop=810:720:0:0,scale=720:640:flags=bicubic,pad=720:640:(ow-iw)/2:(oh-ih)/2:color=0x101820[half0];' +
    '[v1]crop=432:564:832:0,scale=384:502:flags=bicubic,pad=720:640:(ow-iw)/2:(oh-ih)/2:color=0x101820[half1];' +
    '[half0][half1]vstack,format=yuv420p[vert]';
  assert.equal(verticalFilter(columns, 1280, 720), original);
});

test('measurement sorts tags numerically and uses the columns only when there are no tags', () => {
  function element([left, top, width, height], portrait) {
    return { dataset: { portrait }, getBoundingClientRect: () => ({ left, top, width, height }) };
  }
  const tags = [element(cards[2], '10'), element(cards[0], '1'), element(cards[1], '2')];
  const document = {
    body: {},
    querySelectorAll: selector => selector === '[data-portrait]' ? tags : [],
    querySelector: selector => ({ '.left-col': element(columns.top), '.right-col': element(columns.bottom) })[selector]
  };
  const measure = load('measureVerticalLayout', { document, getComputedStyle: () => ({ backgroundColor: bg }) });
  assert.deepEqual(measure(), { boxes: cards, bg });
  tags.length = 0;
  assert.deepEqual(measure(), columns);
});

function dimensions(chain, filter) {
  return chain.match(new RegExp(`\\b${filter}=([0-9:]+)`))[1].replace(/:$/, '').split(':').map(Number);
}

test('three cards share the width reduction and fit in order with 12 px gaps and margins', () => {
  const graph = render(cards);
  const [split, horizontal, ...chains] = graph.split(';');
  assert.deepEqual(dimensions(split, 'scale'), [1280, 720]);
  assert.ok(split.endsWith('split=4[wide][v0][v1][v2]'));
  assert.equal(horizontal, '[wide]format=yuv420p[h]');
  const stack = chains.pop();
  assert.equal(stack, '[card0][card1][card2]vstack=inputs=3,pad=720:1280:0:(oh-ih)/2:color=0x101820,setsar=1,format=yuv420p[vert]');
  assert.equal(chains.length, cards.length);
  let stackHeight = 0;
  chains.forEach((chain, i) => {
    const [x, y, w, h] = cards[i];
    const crop = dimensions(chain, 'crop');
    const scale = dimensions(chain, 'scale');
    const pad = dimensions(chain, 'pad');
    assert.deepEqual(crop, [w, h, x, y]);
    assert.deepEqual(scale, [576, 576 * h / w]);
    assert.deepEqual(pad, [720, scale[1] + (i < cards.length - 1 ? 12 : 0)]);
    assert.ok([...crop, ...scale, ...pad].every(n => n % 2 === 0));
    assert.ok(chain.startsWith(`[v${i}]`) && chain.endsWith(`:(ow-iw)/2:0:color=0x101820[card${i}]`));
    stackHeight += pad[1];
  });
  assert.equal(stackHeight + 2 * 12, 1280);
});

test('one or two tagged cards keep full width when they fit and center vertically', () => {
  const box = [-1.5, 619.5, 1500, 200];
  const row = 'crop=1280:100:0:620,scale=720:56:flags=bicubic,';
  const one = render([box]);
  assert.ok(one.includes(row + 'pad=720:56:'));
  assert.ok(one.includes('[card0]pad=720:1280:0:(oh-ih)/2'));
  const two = render([box, box]);
  assert.ok(two.includes(row + 'pad=720:68:'));
  assert.ok(two.includes('[card0][card1]vstack=inputs=2,pad=720:1280:0:(oh-ih)/2'));
});

test('rounding many cards to even heights preserves the margin budget', () => {
  const graph = render(Array(74).fill([0, 0, 640, 320]));
  const rows = graph.split(';').filter(chain => chain.includes('crop='));
  assert.equal(rows.length, 74);
  const height = rows.reduce((sum, row) => sum + dimensions(row, 'pad')[1], 0);
  assert.ok(height + 24 <= 1280);
  assert.equal(render(Array(91).fill(cards[0])), null);
});

test('an unusable card or missing fallback column disables the vertical graph', () => {
  for (const invalid of [null, [], [0, 0, 0, 100], [1280, 0, 200, 200]]) {
    assert.equal(render([cards[0], invalid]), null);
  }
  assert.equal(render([]), null);
  assert.equal(verticalFilter({ top: cards[0], bg }, 1280, 720), null);
});
