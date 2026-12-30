import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const src = fs.readFileSync(new URL('../static/js/spreadsheet_rich_features.js', import.meta.url), 'utf8');
const mod = { exports: {} };
new Function('module', 'exports', 'globalThis', src)(mod, mod.exports, {});
const rich = mod.exports;

test('parseA1Range and coordMatchesSqref handle multi-range sqrefs', () => {
  const rng = rich.parseA1Range('Sheet1!$B$3:$E$12');
  assert.deepEqual(rng, { startCol: 1, endCol: 4, startRow: 3, endRow: 12 });
  assert.equal(rich.coordMatchesSqref('C5', 'B3:E12 G1:G10'), true);
  assert.equal(rich.coordMatchesSqref('G9', 'B3:E12 G1:G10'), true);
  assert.equal(rich.coordMatchesSqref('F5', 'B3:E12 G1:G10'), false);
});

test('getCellEffectiveStyle layers Excel Table header/stripes with explicit cell_styles overrides', () => {
  const sheet = {
    name: 'Sheet1',
    tables: [
      {
        name: 'Table1',
        ref: 'A3:C6',
        header_row: true,
        banded_rows: true,
        header_bg: '#1e40af',
        header_fg: '#ffffff',
        stripe_bg: '#eff6ff',
        border_color: '#93c5fd'
      }
    ],
    cell_styles: {
      B5: { bg: '#fef08a', fg: '#92400e', i: true, u: true }
    }
  };

  // Header row A3
  const hdr = rich.getCellEffectiveStyle(sheet, 'A3', 3, 0);
  assert.equal(hdr.isTableHeader, true);
  assert.equal(hdr.b, true);
  assert.equal(hdr.bg, '#1e40af');
  assert.equal(hdr.fg, '#ffffff');
  assert.equal(hdr.border, true);

  // First data row A4 (even offset 0 -> no stripe)
  const r4 = rich.getCellEffectiveStyle(sheet, 'A4', 4, 0);
  assert.equal(r4.inTable, true);
  assert.equal(r4.bg, '');
  assert.equal(r4.border, true);

  // Second data row A5 (odd offset 1 -> banded stripe)
  const r5 = rich.getCellEffectiveStyle(sheet, 'A5', 5, 0);
  assert.equal(r5.bg, '#eff6ff');

  // Explicit cell override on B5 wins over table stripe
  const b5 = rich.getCellEffectiveStyle(sheet, 'B5', 5, 1);
  assert.equal(b5.bg, '#fef08a');
  assert.equal(b5.fg, '#92400e');
  assert.equal(b5.i, true);
  assert.equal(b5.u, true);
});

test('resolveDataValidationForCell resolves both literal lists and cross-sheet range references', () => {
  const allSheets = [
    {
      name: 'Main',
      cells: {},
      data_validations: [
        { sqref: 'C4:C10', options: ['OK', 'NG', 'Pending'], formula: '"OK,NG,Pending"' },
        { sqref: 'D4:D10', options: [], formula: '=Catalog!$A$1:$A$3' }
      ]
    },
    {
      name: 'Catalog',
      cells: { A1: 'Vendor A', A2: 'Vendor B', A3: 'Vendor C' }
    }
  ];

  const c5 = rich.resolveDataValidationForCell(allSheets[0], 'C5', allSheets);
  assert.deepEqual(c5.options, ['OK', 'NG', 'Pending']);

  const d6 = rich.resolveDataValidationForCell(allSheets[0], 'D6', allSheets);
  assert.deepEqual(d6.options, ['Vendor A', 'Vendor B', 'Vendor C']);

  const a1 = rich.resolveDataValidationForCell(allSheets[0], 'A1', allSheets);
  assert.equal(a1, null);
});

test('computeHiddenRowsByFilters hides non-matching rows and leaves header row visible', () => {
  const sheet = {
    name: 'Sheet1',
    row_count: 10,
    col_count: 4,
    cells: {
      A3: 'Part',
      B3: 'Status',
      A4: 'P-1',
      B4: 'OK',
      A5: 'P-2',
      B5: 'NG',
      A6: 'P-3',
      B6: 'OK',
      A7: 'P-4',
      B7: ''
    },
    auto_filter: { ref: 'A3:B7', header_row: 3, start_col: 0, end_col: 1, end_row: 7 }
  };

  const hidden = rich.computeHiddenRowsByFilters(sheet, { 1: new Set(['OK']) });
  assert.equal(hidden.has(3), false); // Header never hidden
  assert.equal(hidden.has(4), false); // OK
  assert.equal(hidden.has(5), true);  // NG -> hidden
  assert.equal(hidden.has(6), false); // OK
  assert.equal(hidden.has(7), true);  // Blank -> hidden
});

test('computeSortedSheetRows sorts numerically/alphabetically while keeping cell_styles attached and blanks last', () => {
  const sheet = {
    name: 'Sheet1',
    row_count: 8,
    col_count: 3,
    cells: {
      A1: 'Item',
      B1: 'Qty',
      A2: 'Gamma',
      B2: '30',
      A3: 'Alpha',
      B3: '5',
      A4: 'EmptyRow',
      B4: '',
      A5: 'Beta',
      B5: '12'
    },
    cell_styles: {
      A3: { b: true, bg: '#dcfce7' },
      A2: { fg: '#991b1b' }
    },
    wrap_cells: { A3: true },
    auto_filter: { ref: 'A1:B5', header_row: 1, start_col: 0, end_col: 1, end_row: 5 }
  };

  const ok = rich.computeSortedSheetRows(sheet, 1, 'asc');
  assert.equal(ok, true);
  assert.equal(sheet.cells.A2, 'Alpha');
  assert.equal(sheet.cells.B2, '5');
  assert.equal(sheet.cells.A3, 'Beta');
  assert.equal(sheet.cells.B3, '12');
  assert.equal(sheet.cells.A4, 'Gamma');
  assert.equal(sheet.cells.B4, '30');
  assert.equal(sheet.cells.A5, 'EmptyRow'); // Blank Qty stays at bottom
  assert.equal(sheet.cell_styles.A2.bg, '#dcfce7'); // Alpha's style moved to row 2!
  assert.equal(sheet.wrap_cells.A2, true); // Alpha's wrap moved to row 2!
  assert.equal(sheet.cell_styles.A4.fg, '#991b1b'); // Gamma's style moved to row 4!
});
