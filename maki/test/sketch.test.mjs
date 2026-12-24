import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { normalizeSketchSteps } = require('../lib/sketch.js');

const ticLines = [
  { op: 'line', x1: 0.4, y1: 0.2, x2: 0.4, y2: 0.8 },
  { op: 'line', x1: 0.6, y1: 0.2, x2: 0.6, y2: 0.8 },
  { op: 'line', x1: 0.25, y1: 0.4, x2: 0.75, y2: 0.4 },
  { op: 'line', x1: 0.25, y1: 0.6, x2: 0.75, y2: 0.6 },
];

function chessLines() {
  const steps = [];
  for (let i = 0; i < 9; i += 1) {
    const x = 0.25 + i * 0.0625;
    steps.push({ op: 'line', x1: x, y1: 0.25, x2: x, y2: 0.75 });
  }
  for (let i = 0; i < 9; i += 1) {
    const y = 0.25 + i * 0.0625;
    steps.push({ op: 'line', x1: 0.25, y1: y, x2: 0.75, y2: y });
  }
  return steps;
}

test('four raw lines forming a hash become the designed tic-tac-toe op', () => {
  const steps = normalizeSketchSteps(ticLines);
  assert.equal(steps.length, 1);
  assert.equal(steps[0].op, 'tictactoe');
  assert.ok(Math.abs(steps[0].x - 0.5) < 0.001);
  assert.ok(Math.abs(steps[0].y - 0.5) < 0.001);
});

test('eighteen raw lines forming an 8x8 grid become the chess op', () => {
  const steps = normalizeSketchSteps(chessLines());
  assert.equal(steps.length, 1);
  assert.equal(steps[0].op, 'chess');
  assert.equal(steps[0].size, 0.62);
});

test('an 8x8 grid op becomes the chess op', () => {
  const steps = normalizeSketchSteps([{ op: 'grid', x: 0.2, y: 0.2, w: 0.6, h: 0.6, rows: 8, cols: 8 }]);
  assert.deepEqual(steps, [{ op: 'chess', x: 0.5, y: 0.5, size: 0.62 }]);
});

test('non-grid drawing stays untouched and malformed steps are dropped', () => {
  const steps = normalizeSketchSteps([
    { op: 'text', text: 'hello', x: 0.5, y: 0.4 },
    { op: 'circle', x: 0.5, y: 0.5, r: 0.2 },
    null,
    { op: 4 },
  ]);
  assert.deepEqual(steps, [
    { op: 'text', text: 'hello', x: 0.5, y: 0.4 },
    { op: 'circle', x: 0.5, y: 0.5, r: 0.2 },
  ]);
  assert.deepEqual(normalizeSketchSteps([]), []);
});

test('irregular lines are not mistaken for a board', () => {
  const irregular = ticLines.map((line, index) => (
    index === 1 ? { ...line, x1: 0.9, x2: 0.9 } : line
  ));
  const steps = normalizeSketchSteps(irregular);
  assert.equal(steps.length, 4);
  assert.ok(steps.every((step) => step.op === 'line'));
});
