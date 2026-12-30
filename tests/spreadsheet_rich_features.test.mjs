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

test('resolveCellCollapsedBorders reproduces Desktop Excel B5:C11 exact borders without expanding outward', () => {
  const sheet = {
    name: 'Sheet1',
    cells: { B5: 'Anyare sayo boss?', C5: 'asdasd', B6: 'asdsad', C6: 'asdasd' },
    cell_styles: {
      // Excel stores shared outer edges on adjacent empty cells:
      B4: { bb: true, bc: '#000000' },
      C4: { bb: true, bc: '#000000' },
      B5: { bt: true, br: true, bb: true, bl: true, bc: '#000000' },
      C5: { bt: true, br: true, bb: true, bl: true, bc: '#000000' },
      D5: { bl: true, bc: '#000000' },
      B6: { bt: true, br: true, bb: true, bl: true, bc: '#000000', b: true, i: true },
      C6: { bt: true, br: true, bb: true, bl: true, bc: '#000000', bg: '#7dd3fc' },
      D6: { bl: true, bc: '#000000' },
      B7: { bt: true, bc: '#000000' },
      C7: { bt: true, bc: '#000000' }
    }
  };

  // A5 (empty cell left of B5): mirrors B5's left border onto A5's right border so CSS border-collapse renders B5's left wall!
  const a5 = rich.resolveCellCollapsedBorders(sheet, 5, 0);
  assert.deepEqual(a5, { top: '', right: '#000000', bottom: '', left: '' });

  // B4 (above B5): ONLY bottom border — no side walls, no top wall!
  const b4 = rich.resolveCellCollapsedBorders(sheet, 4, 1);
  assert.deepEqual(b4, { top: '', right: '', bottom: '#000000', left: '' });

  // D5 (right of C5): ONLY left border — no outer box on column D!
  const d5 = rich.resolveCellCollapsedBorders(sheet, 5, 3);
  assert.deepEqual(d5, { top: '', right: '', bottom: '', left: '#000000' });

  // B7 (below B6): ONLY top border — no outer box on row 7!
  const b7 = rich.resolveCellCollapsedBorders(sheet, 7, 1);
  assert.deepEqual(b7, { top: '#000000', right: '', bottom: '', left: '' });

  // B5 (inside bordered table): all 4 sides #000000
  const b5Eff = rich.getCellEffectiveStyle(sheet, 'B5', 5, 1);
  assert.equal(b5Eff.border, true);
  const b5Borders = rich.resolveCellCollapsedBorders(sheet, 5, 1, b5Eff);
  assert.deepEqual(b5Borders, { top: '#000000', right: '#000000', bottom: '#000000', left: '#000000' });
  const b5Css = rich.buildCellInlineStyleStrings(b5Eff, b5Borders);
  assert.equal(b5Css.hasRightBorder, true);
  assert.equal(b5Css.hasLeftBorder, true);
  assert.ok(b5Css.tdStyle.includes('border:1px solid #000000;'));

  const d5Css = rich.buildCellInlineStyleStrings(rich.getCellEffectiveStyle(sheet, 'D5', 5, 3), d5);
  assert.equal(d5Css.hasRightBorder, false);
  assert.equal(d5Css.hasLeftBorder, true);
  assert.ok(d5Css.tdStyle.includes('border-left:1px solid #000000;'));
  assert.ok(!d5Css.tdStyle.includes('border-right:'));
});

test('Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json Code node runs cleanly in standalone n8n JS runtime and hashes rich formatting', () => {
  const wf = JSON.parse(
    fs.readFileSync(new URL('../Excel_XLSM_TwoWay_Workbook_Sync_Workflow.json', import.meta.url), 'utf8')
  );
  const pullNode = wf.nodes.find((n) => n.name === 'Format Whole-Workbook Snapshot (All Sheets)');
  assert.ok(pullNode && pullNode.parameters && pullNode.parameters.jsCode);

  const runPullNode = (wb) => {
    const $ = (name) => {
      if (name === 'Parse Excel Sync Request') return { item: { json: { fileId: wb.file_id } } };
      return { item: { json: {} } };
    };
    const fn = new Function('$', '$json', pullNode.parameters.jsCode);
    return fn($, { workbooks: [wb] })[0].json;
  };

  const wb1 = {
    file_id: 'file_n8n_portable',
    workbook_id: 'wb_n8n_1',
    title: 'Portable.xlsx',
    sheets: [
      {
        name: 'Sheet1',
        cells: { B5: 'Header', C5: 'Value' },
        cell_styles: { B5: { b: true, bt: true, br: true, bb: true, bl: true, bc: '#000000' } },
        wrap_cells: { B5: true },
        auto_filter: { ref: 'B5:C6' },
        tables: [{ name: 'Table1', ref: 'B5:C6', header_row: true, banded_rows: true, style_name: 'TableStyleMedium2' }],
        data_validations: [{ sqref: 'C6:C10', formula: '"OK,NG"', options: ['OK', 'NG'] }]
      }
    ]
  };
  const out1 = runPullNode(wb1);
  assert.equal(out1.status, 'success');
  assert.equal(out1.sheets.length, 1);
  assert.deepEqual(out1.sheets[0].cell_styles.B5, { b: true, bb: true, bc: '#000000', bl: true, br: true, bt: true });
  assert.equal(out1.sheets[0].wrap_cells.B5, true);
  assert.deepEqual(out1.sheets[0].auto_filter, { ref: 'B5:C6' });
  assert.equal(out1.sheets[0].tables[0].name, 'Table1');
  assert.deepEqual(out1.sheets[0].data_validations[0].options, ['OK', 'NG']);

  // Changing only style must change workbook_hash deterministically
  const wb2 = JSON.parse(JSON.stringify(wb1));
  wb2.sheets[0].cell_styles.C5 = { bg: '#7dd3fc' };
  const out2 = runPullNode(wb2);
  assert.notEqual(out1.workbook_hash, out2.workbook_hash);
});
