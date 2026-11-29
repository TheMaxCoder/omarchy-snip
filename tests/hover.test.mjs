import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

// Snip.qml only runs inside the Omarchy shell, so these tests read its source.
// They guard the wiring that pointer.test.mjs cannot see: the picker must select
// rows through Pointer.js, never straight from a hover signal.
const qml = readFileSync(new URL('../Snip.qml', import.meta.url), 'utf8')
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/^\s*\/\/.*$/gm, '');

// Return the handler or block that starts at `start`: everything up to the first
// line break outside brackets, so `if (x) { ... }` spanning lines is read whole.
function bodyAt(start) {
  let depth = 0;
  for (let j = start; j < qml.length; j++) {
    const c = qml[j];
    if (c === '{' || c === '(' || c === '[') depth++;
    else if (c === '}' || c === ')' || c === ']') {
      if (--depth === 0 && c === '}' && qml.slice(start, j).trim().startsWith('{')) return qml.slice(start, j + 1);
    } else if (c === '\n' && depth === 0) return qml.slice(start, j);
  }
  throw new Error(`unbalanced brackets after offset ${start}`);
}

function block(pattern) {
  const match = pattern.exec(qml);
  assert.ok(match, `Snip.qml should contain ${pattern}`);
  return bodyAt(match.index + match[0].length - 1);
}

const selects = /updateSelection|selectedIndex\s*=|selectedItem\s*=|cursorActive\s*=/;

test('Snip.qml imports the pointer gate', () => {
  assert.match(qml, /^import\s+"Pointer\.js"\s+as\s+Pointer\s*$/m);
});

test('the window-level HoverHandler routes pointer moves through selectFromPointer', () => {
  const handler = block(/HoverHandler\s*\{/);
  assert.match(handler, /onPointChanged\s*:[^\n]*selectFromPointer\(/);
  assert.doesNotMatch(handler, selects, 'HoverHandler must not select rows itself');
});

test('selectFromPointer asks Pointer.advance and ignores the first sample after opening', () => {
  const body = block(/function\s+selectFromPointer\s*\([^)]*\)\s*\{/);
  const advance = body.search(/Pointer\.advance\(/);
  const gate = body.search(/if\s*\(\s*!previous\b/);
  const select = body.search(/updateSelection\(/);
  assert.ok(advance >= 0, 'selectFromPointer should call Pointer.advance');
  assert.ok(gate > advance, 'the !previous gate should follow Pointer.advance');
  assert.ok(select > gate, 'rows should be selected only after the !previous gate');
});

test('no hover signal selects a row directly', () => {
  const hoverSignal = /\bon(?:ContainsMouseChanged|Entered|Exited|PositionChanged|HoveredChanged|PointChanged)\s*:/g;
  for (const match of qml.matchAll(hoverSignal)) {
    const body = bodyAt(match.index + match[0].length);
    const line = qml.slice(0, match.index).split('\n').length;
    assert.doesNotMatch(body, selects,
      `Snip.qml:${line} selects from a hover signal; route it through selectFromPointer`);
  }
});

test('open() forgets the last pointer position', () => {
  const body = block(/function\s+open\s*\([^)]*\)\s*\{/);
  assert.match(body, /pointerPosition\s*=\s*null/);
});
