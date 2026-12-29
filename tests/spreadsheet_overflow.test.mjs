import test from 'node:test';
import assert from 'node:assert/strict';
import '../static/js/spreadsheet_overflow.js';

const {
  computeRowOverflowSpans,
  computeCrossedBorderIndices,
  computeEditingInputWidthPx,
} = globalThis.GlennBotSpreadsheetOverflow;

test('long text in A1 overflows across empty B1..J1 and stops before occupied K1', () => {
  const row = [
    'EPSON PRECISION PHILIPPINES INCORPORATED', // A (0)
    '', '', '', '', '', '', '', '', '',         // B..J (1..9)
    'yes yes yow',                              // K (10)
  ];
  const widths = new Array(11).fill(145);
  const wraps = new Array(11).fill(false);

  const spans = computeRowOverflowSpans(row, widths, wraps, -1);

  assert.equal(spans[0].canOverflow, true);
  assert.equal(spans[0].spanCols, 10); // A..J (10 columns)
  assert.equal(spans[0].maxWidthPx, 1450);

  // Empty neighbors do not overflow
  assert.equal(spans[1].canOverflow, false);
  assert.equal(spans[1].spanCols, 1);

  // Occupied K1 at last column cannot overflow further right
  assert.equal(spans[10].canOverflow, false);
  assert.equal(spans[10].spanCols, 1);
  assert.equal(spans[10].maxWidthPx, 145);
});

test('non-empty adjacent B1 immediately clips A1 to column A width', () => {
  const row = ['EPSON PRECISION PHILIPPINES INCORPORATED', 'Occupied', '', ''];
  const widths = [145, 145, 145, 145];
  const wraps = [false, false, false, false];

  const spans = computeRowOverflowSpans(row, widths, wraps, -1);

  assert.equal(spans[0].canOverflow, false);
  assert.equal(spans[0].spanCols, 1);
  assert.equal(spans[0].maxWidthPx, 145);

  // B1 itself can now overflow across empty C1..D1
  assert.equal(spans[1].canOverflow, true);
  assert.equal(spans[1].spanCols, 3);
  assert.equal(spans[1].maxWidthPx, 435);
});

test('wrapped cell never overflows horizontally even when right neighbor is empty', () => {
  const row = ['Long wrapped text inside column A', '', ''];
  const widths = [145, 145, 145];
  const wraps = [true, false, false];

  const spans = computeRowOverflowSpans(row, widths, wraps, -1);
  assert.equal(spans[0].canOverflow, false);
  assert.equal(spans[0].spanCols, 1);
  assert.equal(spans[0].maxWidthPx, 145);
});

test('actively edited neighbor cell blocks left overflow into it', () => {
  const row = ['EPSON PRECISION PHILIPPINES INCORPORATED', '', '', ''];
  const widths = [145, 145, 145, 145];
  const wraps = [false, false, false, false];

  // User double-clicks C1 (colIndex = 2) to start editing
  const spans = computeRowOverflowSpans(row, widths, wraps, 2);
  assert.equal(spans[0].canOverflow, true);
  assert.equal(spans[0].spanCols, 2); // Only A..B, stops before edited C1
  assert.equal(spans[0].maxWidthPx, 290);
});

test('computeCrossedBorderIndices hides ONLY vertical borders physically crossed by text', () => {
  const widths = [145, 145, 145, 145];

  // Short text (110px) fits inside A1 (145px) -> crosses 0 borders
  assert.deepEqual(computeCrossedBorderIndices(0, 110, widths, 4), []);

  // Medium text (220px) spills into B1 -> crosses A|B (index 0) only; B|C stays visible!
  assert.deepEqual(computeCrossedBorderIndices(0, 220, widths, 4), [0]);

  // Long text (340px) spills across B1 and into C1 -> crosses A|B (0) and B|C (1); C|D stays visible!
  assert.deepEqual(computeCrossedBorderIndices(0, 340, widths, 4), [0, 1]);

  // Very long text (600px) with spanCols=2 (C1 occupied) -> can cross A|B (0) max, NEVER B|C!
  assert.deepEqual(computeCrossedBorderIndices(0, 600, widths, 2), [0]);
});

test('computeEditingInputWidthPx expands up to available empty space when typing long text', () => {
  assert.equal(computeEditingInputWidthPx(145, 90, 580), 145);
  assert.equal(computeEditingInputWidthPx(145, 290, 580), 318);
  assert.equal(computeEditingInputWidthPx(145, 900, 580), 580);
});
