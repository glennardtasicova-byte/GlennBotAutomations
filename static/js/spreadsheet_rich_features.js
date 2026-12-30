/* ========================================================================= */
/* --- GLENNBOT SPREADSHEET RICH EXCEL FEATURES (PURE LOGIC + UI ENGINE) --- */
/* --- Cell Styles, Table Layouts, AutoFilter Popover & Dropdown Lists   --- */
/* ========================================================================= */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.GlennBotSpreadsheetRich = factory();
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const HEX_COLOR_RE = /^#[0-9a-f]{6}$/i;
  const COORD_RE = /^\$?([A-Za-z]{1,3})\$?(\d+)$/;

  function colLetterToIdx(colStr) {
    const clean = String(colStr || '').trim().toUpperCase().replace(/[^A-Z]/g, '');
    if (!clean) return 0;
    let res = 0;
    for (let i = 0; i < clean.length; i++) {
      res = res * 26 + (clean.charCodeAt(i) - 64);
    }
    return Math.max(0, res - 1);
  }

  function colIdxToLetter(index) {
    let n = Math.max(0, Math.floor(Number(index || 0))) + 1;
    let letters = '';
    while (n > 0) {
      const rem = (n - 1) % 26;
      letters = String.fromCharCode(65 + rem) + letters;
      n = Math.floor((n - 1) / 26);
    }
    return letters || 'A';
  }

  function parseCoord(coord) {
    const m = COORD_RE.exec(String(coord || '').trim());
    if (!m) return null;
    const colLetter = m[1].toUpperCase();
    const rowNum = parseInt(m[2], 10);
    if (!Number.isFinite(rowNum) || rowNum < 1) return null;
    return {
      colLetter,
      colIndex: colLetterToIdx(colLetter),
      rowNum,
      coord: `${colLetter}${rowNum}`
    };
  }

  function parseA1Range(refStr) {
    let raw = String(refStr || '').trim();
    if (!raw) return null;
    if (raw.includes('!')) {
      raw = raw.split('!').pop();
    }
    const parts = raw.split(':');
    const p1 = parseCoord(parts[0]);
    if (!p1) return null;
    const p2 = parts.length > 1 ? parseCoord(parts[1]) : p1;
    if (!p2) return null;
    return {
      startCol: Math.min(p1.colIndex, p2.colIndex),
      endCol: Math.max(p1.colIndex, p2.colIndex),
      startRow: Math.min(p1.rowNum, p2.rowNum),
      endRow: Math.max(p1.rowNum, p2.rowNum)
    };
  }

  function coordInRange(colIndex, rowNum, rng) {
    if (!rng) return false;
    return (
      colIndex >= rng.startCol &&
      colIndex <= rng.endCol &&
      rowNum >= rng.startRow &&
      rowNum <= rng.endRow
    );
  }

  function coordMatchesSqref(coord, sqref) {
    const p = parseCoord(coord);
    if (!p) return false;
    const tokens = String(sqref || '').trim().split(/[\s,]+/).filter(Boolean);
    for (let i = 0; i < tokens.length; i++) {
      const rng = parseA1Range(tokens[i]);
      if (rng && coordInRange(p.colIndex, p.rowNum, rng)) {
        return true;
      }
    }
    return false;
  }

  function normalizeHexColor(val) {
    const s = String(val || '').trim();
    if (!s) return '';
    if (HEX_COLOR_RE.test(s)) return s.toLowerCase();
    if (/^[0-9a-f]{6}$/i.test(s)) return `#${s.toLowerCase()}`;
    if (/^#[0-9a-f]{3}$/i.test(s)) {
      return `#${s[1]}${s[1]}${s[2]}${s[2]}${s[3]}${s[3]}`.toLowerCase();
    }
    return '';
  }

  function escapeHtmlSafe(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  /**
   * Resolves dropdown options for a Data Validation rule (supports pre-resolved options,
   * literal comma-separated formulas, and same-sheet or cross-sheet cell ranges).
   */
  function resolveDataValidationOptions(rule, activeSheet, allSheets) {
    if (!rule || typeof rule !== 'object') return [];
    const seen = new Set();
    const out = [];
    const pushUnique = (v) => {
      const s = String(v ?? '').trim();
      if (!s || seen.has(s)) return;
      seen.add(s);
      out.push(s);
    };

    const formula = String(rule.formula || '').trim();
    if (formula) {
      let cleaned = formula.startsWith('=') ? formula.slice(1).trim() : formula;
      if (
        (cleaned.startsWith('"') && cleaned.endsWith('"')) ||
        (cleaned.startsWith("'") && cleaned.endsWith("'"))
      ) {
        cleaned
          .slice(1, -1)
          .split(',')
          .forEach(pushUnique);
      } else {
        let targetSheet = activeSheet;
        let rangePart = cleaned;
        if (cleaned.includes('!')) {
          const bangIdx = cleaned.indexOf('!');
          let shName = cleaned.slice(0, bangIdx).trim();
          if (shName.startsWith("'") && shName.endsWith("'")) {
            shName = shName.slice(1, -1).replace(/''/g, "'");
          }
          rangePart = cleaned.slice(bangIdx + 1).trim();
          if (Array.isArray(allSheets)) {
            const matchSh = allSheets.find(
              (s) => String(s?.name || '').trim().toLowerCase() === shName.toLowerCase()
            );
            if (matchSh) targetSheet = matchSh;
          }
        }
        const rng = parseA1Range(rangePart);
        if (rng && targetSheet && targetSheet.cells) {
          const maxRows = Math.min(rng.endRow, rng.startRow + 250);
          const maxCols = Math.min(rng.endCol, rng.startCol + 20);
          for (let r = rng.startRow; r <= maxRows; r++) {
            for (let c = rng.startCol; c <= maxCols; c++) {
              const coord = `${colIdxToLetter(c)}${r}`;
              const rawVal = targetSheet.cells[coord];
              if (rawVal !== undefined && rawVal !== null && String(rawVal).trim() !== '') {
                pushUnique(rawVal);
              }
            }
          }
        } else if (cleaned.includes(',')) {
          cleaned.split(',').forEach(pushUnique);
        }
      }
    }

    if (out.length === 0 && Array.isArray(rule.options)) {
      rule.options.forEach(pushUnique);
    }
    return out;
  }

  function resolveDataValidationForCell(sheet, coord, allSheets) {
    if (!sheet || !Array.isArray(sheet.data_validations) || sheet.data_validations.length === 0) {
      return null;
    }
    const cleanCoord = String(coord || '').trim().toUpperCase();
    for (let i = 0; i < sheet.data_validations.length; i++) {
      const rule = sheet.data_validations[i];
      if (!rule || !rule.sqref) continue;
      if (coordMatchesSqref(cleanCoord, rule.sqref)) {
        const options = resolveDataValidationOptions(rule, sheet, allSheets);
        if (options.length > 0) {
          return {
            ruleIndex: i,
            sqref: rule.sqref,
            formula: rule.formula || '',
            options
          };
        }
      }
    }
    return null;
  }

  function extractBorderSides(styleObj) {
    if (!styleObj || typeof styleObj !== 'object') {
      return { bt: false, br: false, bb: false, bl: false, bc: '' };
    }
    const hasSideKeys = (
      Object.prototype.hasOwnProperty.call(styleObj, 'bt') ||
      Object.prototype.hasOwnProperty.call(styleObj, 'br') ||
      Object.prototype.hasOwnProperty.call(styleObj, 'bb') ||
      Object.prototype.hasOwnProperty.call(styleObj, 'bl')
    );
    const legacyAll = styleObj.border === true && !hasSideKeys;
    const bt = styleObj.bt === true || legacyAll;
    const br = styleObj.br === true || legacyAll;
    const bb = styleObj.bb === true || legacyAll;
    const bl = styleObj.bl === true || legacyAll;
    const bc = (bt || br || bb || bl) ? (normalizeHexColor(styleObj.bc) || '') : '';
    return { bt, br, bb, bl, bc };
  }

  /**
   * Computes effective visual style for a cell by layering:
   *  1. Excel Table style (header fill/text, alternating banded rows, table borders)
   *  2. Explicit cell_styles[coord] overrides (bold, italic, underline, fg, bg, align, per-side borders)
   */
  function getCellEffectiveStyle(sheet, coord, rowNum, colIndex) {
    const out = {
      b: false,
      i: false,
      u: false,
      fg: '',
      bg: '',
      align: '',
      bt: false,
      br: false,
      bb: false,
      bl: false,
      border: false,
      bc: '',
      inTable: false,
      isTableHeader: false
    };
    if (!sheet) return out;

    const tables = Array.isArray(sheet.tables) ? sheet.tables : [];
    for (let t = 0; t < tables.length; t++) {
      const tbl = tables[t];
      if (!tbl || !tbl.ref) continue;
      const rng = parseA1Range(tbl.ref);
      if (!rng || !coordInRange(colIndex, rowNum, rng)) continue;
      out.inTable = true;
      out.bt = true;
      out.br = true;
      out.bb = true;
      out.bl = true;
      out.border = true;
      out.bc = normalizeHexColor(tbl.border_color) || '#93c5fd';
      const hasHeader = tbl.header_row !== false;
      if (hasHeader && rowNum === rng.startRow) {
        out.isTableHeader = true;
        out.b = true;
        out.bg = normalizeHexColor(tbl.header_bg) || '#1e40af';
        out.fg = normalizeHexColor(tbl.header_fg) || '#ffffff';
      } else {
        const dataOffset = hasHeader ? rowNum - rng.startRow - 1 : rowNum - rng.startRow;
        const banded = tbl.banded_rows !== false;
        if (banded && dataOffset >= 0 && dataOffset % 2 === 1) {
          out.bg = normalizeHexColor(tbl.stripe_bg) || '#eff6ff';
        }
      }
      break;
    }

    const stylesMap = sheet.cell_styles && typeof sheet.cell_styles === 'object' ? sheet.cell_styles : {};
    const explicit = stylesMap[String(coord || '').toUpperCase()];
    if (explicit && typeof explicit === 'object') {
      if (explicit.b === true) out.b = true;
      else if (explicit.b === false) out.b = false;
      if (explicit.i === true) out.i = true;
      else if (explicit.i === false) out.i = false;
      if (explicit.u === true) out.u = true;
      else if (explicit.u === false) out.u = false;
      const fg = normalizeHexColor(explicit.fg);
      if (fg) out.fg = fg;
      const bg = normalizeHexColor(explicit.bg);
      if (bg) out.bg = bg;
      const al = String(explicit.align || '').toLowerCase();
      if (al === 'left' || al === 'center' || al === 'right') out.align = al;

      const hasExplicitSides = (
        Object.prototype.hasOwnProperty.call(explicit, 'bt') ||
        Object.prototype.hasOwnProperty.call(explicit, 'br') ||
        Object.prototype.hasOwnProperty.call(explicit, 'bb') ||
        Object.prototype.hasOwnProperty.call(explicit, 'bl')
      );
      if (hasExplicitSides) {
        if (explicit.bt === true) out.bt = true;
        else if (explicit.bt === false) out.bt = false;
        if (explicit.br === true) out.br = true;
        else if (explicit.br === false) out.br = false;
        if (explicit.bb === true) out.bb = true;
        else if (explicit.bb === false) out.bb = false;
        if (explicit.bl === true) out.bl = true;
        else if (explicit.bl === false) out.bl = false;
        out.border = Boolean(out.bt && out.br && out.bb && out.bl);
        if (out.bt || out.br || out.bb || out.bl) {
          const bc = normalizeHexColor(explicit.bc);
          if (bc) out.bc = bc;
        }
      } else if (explicit.border === true) {
        out.bt = true;
        out.br = true;
        out.bb = true;
        out.bl = true;
        out.border = true;
        const bc = normalizeHexColor(explicit.bc);
        if (bc) out.bc = bc;
      } else if (explicit.border === false) {
        out.bt = false;
        out.br = false;
        out.bb = false;
        out.bl = false;
        out.border = false;
        out.bc = '';
      }
    }
    return out;
  }

  /**
   * Resolves per-side rendered borders for CSS `border-collapse: collapse` tables.
   * Under border-collapse, when two adjacent cells share a 1px solid border edge,
   * the left cell's border-right beats the right cell's border-left, and the top cell's
   * border-bottom beats the bottom cell's border-top. Mirroring the right neighbor's `bl`
   * onto this cell's `right` and the bottom neighbor's `bt` onto this cell's `bottom`
   * guarantees crisp 1:1 Excel border alignment even when outer empty neighbor cells
   * have no explicit style.
   */
  function resolveCellCollapsedBorders(sheet, rowNum, colIndex, effStyle) {
    const coord = `${colIdxToLetter(colIndex)}${rowNum}`;
    const eff = effStyle || getCellEffectiveStyle(sheet, coord, rowNum, colIndex);
    const defaultCol = '#1e293b';
    const selfBc = eff && eff.bc ? eff.bc : defaultCol;

    const top = eff && eff.bt ? selfBc : '';
    const left = eff && eff.bl ? selfBc : '';
    let right = eff && eff.br ? selfBc : '';
    let bottom = eff && eff.bb ? selfBc : '';

    if (!right && sheet) {
      const rightCoord = `${colIdxToLetter(colIndex + 1)}${rowNum}`;
      const rightEff = getCellEffectiveStyle(sheet, rightCoord, rowNum, colIndex + 1);
      if (rightEff && rightEff.bl) {
        right = rightEff.bc || defaultCol;
      }
    }
    if (!bottom && sheet) {
      const bottomCoord = `${colIdxToLetter(colIndex)}${rowNum + 1}`;
      const bottomEff = getCellEffectiveStyle(sheet, bottomCoord, rowNum + 1, colIndex);
      if (bottomEff && bottomEff.bt) {
        bottom = bottomEff.bc || defaultCol;
      }
    }
    return { top, right, bottom, left };
  }

  function buildCellInlineStyleStrings(effStyle, resolvedBorders) {
    if (!effStyle && !resolvedBorders) {
      return { tdStyle: '', textStyle: '', hasBg: false, hasRightBorder: false, hasLeftBorder: false };
    }
    let tdStyle = '';
    let textStyle = '';
    let hasBg = false;

    if (effStyle && effStyle.bg) {
      tdStyle += `background-color:${effStyle.bg};`;
      hasBg = true;
    }

    let bTop = '';
    let bRight = '';
    let bBottom = '';
    let bLeft = '';
    if (resolvedBorders && typeof resolvedBorders === 'object') {
      bTop = resolvedBorders.top || '';
      bRight = resolvedBorders.right || '';
      bBottom = resolvedBorders.bottom || '';
      bLeft = resolvedBorders.left || '';
    } else if (effStyle) {
      const sides = extractBorderSides(effStyle);
      const fallbackBc = sides.bc || '#1e293b';
      if (sides.bt) bTop = fallbackBc;
      if (sides.br) bRight = fallbackBc;
      if (sides.bb) bBottom = fallbackBc;
      if (sides.bl) bLeft = fallbackBc;
    }

    if (bTop && bRight && bBottom && bLeft && bTop === bRight && bRight === bBottom && bBottom === bLeft) {
      tdStyle += `border:1px solid ${bTop};`;
    } else {
      if (bTop) tdStyle += `border-top:1px solid ${bTop};`;
      if (bRight) tdStyle += `border-right:1px solid ${bRight};`;
      if (bBottom) tdStyle += `border-bottom:1px solid ${bBottom};`;
      if (bLeft) tdStyle += `border-left:1px solid ${bLeft};`;
    }

    if (effStyle) {
      if (effStyle.b) textStyle += 'font-weight:700;';
      if (effStyle.i) textStyle += 'font-style:italic;';
      if (effStyle.u) textStyle += 'text-decoration:underline;';
      if (effStyle.fg) textStyle += `color:${effStyle.fg};`;
      if (effStyle.align === 'center') {
        textStyle += 'text-align:center;justify-content:center;width:100%;';
      } else if (effStyle.align === 'right') {
        textStyle += 'text-align:right;justify-content:flex-end;width:100%;';
      } else if (effStyle.align === 'left') {
        textStyle += 'text-align:left;justify-content:flex-start;';
      }
    }
    return {
      tdStyle,
      textStyle,
      hasBg,
      hasRightBorder: Boolean(bRight),
      hasLeftBorder: Boolean(bLeft)
    };
  }

  /**
   * Returns normalized AutoFilter spec for the active sheet, falling back to a Table's
   * header row when an Excel Table exists without an explicit worksheet autoFilter.
   */
  function getEffectiveAutoFilter(sheet) {
    if (!sheet) return null;
    const af = sheet.auto_filter;
    if (af && typeof af === 'object') {
      if (af.ref) {
        const rng = parseA1Range(af.ref);
        if (rng) {
          return {
            ref: af.ref,
            header_row: Number(af.header_row || rng.startRow),
            start_col: Number(af.start_col ?? rng.startCol),
            end_col: Number(af.end_col ?? rng.endCol),
            end_row: Math.max(Number(af.end_row || rng.endRow), Number(af.header_row || rng.startRow))
          };
        }
      }
      if (Number(af.header_row) >= 1 && af.start_col !== undefined && af.end_col !== undefined) {
        return {
          ref: `${colIdxToLetter(af.start_col)}${af.header_row}:${colIdxToLetter(af.end_col)}${Math.max(af.end_row || af.header_row, af.header_row)}`,
          header_row: Number(af.header_row),
          start_col: Number(af.start_col),
          end_col: Number(af.end_col),
          end_row: Math.max(Number(af.end_row || sheet.row_count || 25), Number(af.header_row))
        };
      }
    }
    const tables = Array.isArray(sheet.tables) ? sheet.tables : [];
    for (let i = 0; i < tables.length; i++) {
      const tbl = tables[i];
      if (!tbl || !tbl.ref || tbl.header_row === false || tbl.auto_filter === false) continue;
      const rng = parseA1Range(tbl.ref);
      if (rng) {
        return {
          ref: tbl.ref,
          header_row: rng.startRow,
          start_col: rng.startCol,
          end_col: rng.endCol,
          end_row: rng.endRow
        };
      }
    }
    return null;
  }

  function isAutoFilterHeaderCell(sheet, colIndex, rowNum) {
    const af = getEffectiveAutoFilter(sheet);
    if (!af) return false;
    return rowNum === af.header_row && colIndex >= af.start_col && colIndex <= af.end_col;
  }

  /**
   * Computes last non-empty data row within the AutoFilter columns so newly added rows
   * below the original filter ref are also included when filtering/sorting.
   */
  function getAutoFilterEffectiveEndRow(sheet, af) {
    if (!sheet || !af) return 1;
    let maxRow = Math.max(af.end_row || af.header_row, af.header_row);
    const cells = sheet.cells || {};
    Object.keys(cells).forEach((coord) => {
      if (String(cells[coord] ?? '').trim() === '') return;
      const p = parseCoord(coord);
      if (!p) return;
      if (p.colIndex >= af.start_col && p.colIndex <= af.end_col && p.rowNum > maxRow) {
        maxRow = p.rowNum;
      }
    });
    return maxRow;
  }

  function computeHiddenRowsByFilters(sheet, activeColFilters, evalCellFn) {
    const hidden = new Set();
    if (!sheet || !activeColFilters) return hidden;
    const filterEntries = Object.entries(activeColFilters).filter(
      ([, allowedSet]) => allowedSet instanceof Set
    );
    if (filterEntries.length === 0) return hidden;
    const af = getEffectiveAutoFilter(sheet);
    if (!af) return hidden;

    const cells = sheet.cells || {};
    const endRow = getAutoFilterEffectiveEndRow(sheet, af);
    const evalFn = typeof evalCellFn === 'function' ? evalCellFn : (v) => String(v ?? '');

    for (let r = af.header_row + 1; r <= endRow; r++) {
      let rowVisible = true;
      for (let i = 0; i < filterEntries.length; i++) {
        const colIdx = Number(filterEntries[i][0]);
        const allowedSet = filterEntries[i][1];
        const coord = `${colIdxToLetter(colIdx)}${r}`;
        const val = String(evalFn(cells[coord] ?? '', cells) ?? '').trim();
        if (!allowedSet.has(val)) {
          rowVisible = false;
          break;
        }
      }
      if (!rowVisible) hidden.add(r);
    }
    return hidden;
  }

  function computeSortedSheetRows(sheet, sortColIdx, direction, evalCellFn) {
    const af = getEffectiveAutoFilter(sheet);
    if (!sheet || !af) return false;
    const endRow = getAutoFilterEffectiveEndRow(sheet, af);
    if (endRow <= af.header_row + 1) return false;

    const cells = sheet.cells || {};
    const styles = sheet.cell_styles || {};
    const wraps = sheet.wrap_cells || {};
    const rowHeights = sheet.row_heights || {};
    const evalFn = typeof evalCellFn === 'function' ? evalCellFn : (v) => String(v ?? '');
    const dir = direction === 'desc' ? -1 : 1;

    const rowRecords = [];
    for (let r = af.header_row + 1; r <= endRow; r++) {
      const sortCoord = `${colIdxToLetter(sortColIdx)}${r}`;
      const disp = String(evalFn(cells[sortCoord] ?? '', cells) ?? '').trim();
      const rowData = {
        origRow: r,
        sortVal: disp,
        height: rowHeights[r],
        cols: {}
      };
      for (let c = af.start_col; c <= af.end_col; c++) {
        const coord = `${colIdxToLetter(c)}${r}`;
        rowData.cols[c] = {
          val: cells[coord],
          style: styles[coord] ? { ...styles[coord] } : undefined,
          wrap: Boolean(wraps[coord])
        };
      }
      rowRecords.push(rowData);
    }

    rowRecords.sort((a, b) => {
      const aEmpty = a.sortVal === '';
      const bEmpty = b.sortVal === '';
      if (aEmpty && bEmpty) return a.origRow - b.origRow;
      if (aEmpty) return 1; // Blanks always at bottom like MS Excel
      if (bEmpty) return -1;

      const aNum = Number(a.sortVal.replace(/,/g, ''));
      const bNum = Number(b.sortVal.replace(/,/g, ''));
      if (Number.isFinite(aNum) && Number.isFinite(bNum) && a.sortVal !== '' && b.sortVal !== '') {
        if (aNum !== bNum) return (aNum - bNum) * dir;
      }
      const cmp = a.sortVal.localeCompare(b.sortVal, undefined, { numeric: true, sensitivity: 'base' });
      if (cmp !== 0) return cmp * dir;
      return a.origRow - b.origRow;
    });

    for (let idx = 0; idx < rowRecords.length; idx++) {
      const targetRow = af.header_row + 1 + idx;
      const rec = rowRecords[idx];
      if (rec.height) rowHeights[targetRow] = rec.height;
      else delete rowHeights[targetRow];

      for (let c = af.start_col; c <= af.end_col; c++) {
        const coord = `${colIdxToLetter(c)}${targetRow}`;
        const cellRec = rec.cols[c];
        if (cellRec.val !== undefined && cellRec.val !== null && String(cellRec.val) !== '') {
          cells[coord] = cellRec.val;
        } else {
          delete cells[coord];
        }
        if (cellRec.style && Object.keys(cellRec.style).length > 0) {
          styles[coord] = cellRec.style;
        } else {
          delete styles[coord];
        }
        if (cellRec.wrap) wraps[coord] = true;
        else delete wraps[coord];
      }
    }
    sheet.cells = cells;
    sheet.cell_styles = styles;
    sheet.wrap_cells = wraps;
    sheet.row_heights = rowHeights;
    return true;
  }

  function coordsToBoundingRange(coords) {
    let minC = Infinity;
    let maxC = -1;
    let minR = Infinity;
    let maxR = -1;
    (coords || []).forEach((c) => {
      const p = parseCoord(c);
      if (!p) return;
      if (p.colIndex < minC) minC = p.colIndex;
      if (p.colIndex > maxC) maxC = p.colIndex;
      if (p.rowNum < minR) minR = p.rowNum;
      if (p.rowNum > maxR) maxR = p.rowNum;
    });
    if (minC === Infinity) return null;
    return {
      startCol: minC,
      endCol: maxC,
      startRow: minR,
      endRow: maxR,
      ref:
        minC === maxC && minR === maxR
          ? `${colIdxToLetter(minC)}${minR}`
          : `${colIdxToLetter(minC)}${minR}:${colIdxToLetter(maxC)}${maxR}`
    };
  }

  /* ========================================================================= */
  /* --- BROWSER INTERACTIVE CONTROLLER (TOOLBAR + FILTER + DROPDOWN UI)   --- */
  /* ========================================================================= */
  let _host = null;
  let _activeFiltersBySheet = {}; // { sheetKey: { [colIdx]: Set<string> } }
  let _popoverOutsideBound = false;

  function bindHost(host) {
    _host = host;
    if (typeof document !== 'undefined' && !_popoverOutsideBound) {
      _popoverOutsideBound = true;
      document.addEventListener('mousedown', (ev) => {
        const pop = document.getElementById('ss-rich-popover');
        if (!pop || pop.classList.contains('hidden')) return;
        const target = ev.target;
        if (
          pop.contains(target) ||
          target?.closest?.('.ss-filter-btn') ||
          target?.closest?.('.ss-dv-btn') ||
          target?.closest?.('#btn-ss-fmt-dropdown')
        ) {
          return;
        }
        closePopover();
      });
      document.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape') closePopover();
      });
    }
  }

  function _sheetFilterKey(sheet) {
    const wb = _host?.getWorkbook?.();
    const wbId = wb?.workbook_id || wb?.file_id || wb?.title || 'blank';
    return `${wbId}::${sheet?.name || 'Sheet1'}`;
  }

  function getActiveColumnFiltersMap(sheet) {
    if (!sheet) return {};
    const key = _sheetFilterKey(sheet);
    return _activeFiltersBySheet[key] || {};
  }

  function isColumnFilterActive(sheet, colIdx) {
    const map = getActiveColumnFiltersMap(sheet);
    return map[colIdx] instanceof Set;
  }

  function getHiddenRowsForSheet(sheet) {
    const map = getActiveColumnFiltersMap(sheet);
    const evalFn = _host?.evaluateCellDisplay || ((v) => String(v ?? ''));
    return computeHiddenRowsByFilters(sheet, map, evalFn);
  }

  function clearAllActiveColumnFilters() {
    const sheet = _host?.getActiveSheet?.();
    if (!sheet) return;
    delete _activeFiltersBySheet[_sheetFilterKey(sheet)];
    closePopover();
    _host?.renderGrid?.();
    syncToolbarUI();
    _host?.showToast?.('Cleared all column filters.');
  }

  function _ensureSheetRichFields(sheet) {
    if (!sheet) return;
    if (!sheet.cell_styles || typeof sheet.cell_styles !== 'object') sheet.cell_styles = {};
    if (!Array.isArray(sheet.data_validations)) sheet.data_validations = [];
    if (!Array.isArray(sheet.tables)) sheet.tables = [];
  }

  function _commitRichChange(sheet, toastMsg) {
    if (!sheet) return;
    _host?.saveLayout?.(sheet);
    _host?.renderGrid?.();
    syncToolbarUI();
    _host?.scheduleSync?.(true);
    if (toastMsg) _host?.showToast?.(toastMsg);
  }

  function toggleStyleFlag(flag) {
    if (!['b', 'i', 'u', 'border'].includes(flag)) return;
    _host?.exitEditMode?.();
    const sheet = _host?.getActiveSheet?.();
    if (!sheet) return;
    _ensureSheetRichFields(sheet);
    const coords = _host?.getSelectedCoords?.() || ['A1'];
    if (coords.length === 0) return;

    const allOn = coords.every((coord) => {
      const p = parseCoord(coord);
      if (!p) return false;
      const eff = getCellEffectiveStyle(sheet, coord, p.rowNum, p.colIndex);
      return Boolean(eff[flag]);
    });
    const nextVal = !allOn;

    coords.forEach((coord) => {
      const key = String(coord).toUpperCase();
      const entry = sheet.cell_styles[key] ? { ...sheet.cell_styles[key] } : {};
      if (nextVal) {
        entry[flag] = true;
        if (flag === 'border') {
          entry.bt = true;
          entry.br = true;
          entry.bb = true;
          entry.bl = true;
          if (!entry.bc) entry.bc = '#1e293b';
        }
      } else {
        const p = parseCoord(key);
        const tblOnly = p ? getCellEffectiveStyle({ ...sheet, cell_styles: {} }, key, p.rowNum, p.colIndex) : null;
        if (tblOnly && tblOnly[flag]) {
          entry[flag] = false;
          if (flag === 'border') {
            entry.bt = false;
            entry.br = false;
            entry.bb = false;
            entry.bl = false;
          }
        } else {
          delete entry[flag];
          if (flag === 'border') {
            delete entry.bt;
            delete entry.br;
            delete entry.bb;
            delete entry.bl;
            delete entry.bc;
          }
        }
      }
      if (Object.keys(entry).length > 0) sheet.cell_styles[key] = entry;
      else delete sheet.cell_styles[key];
    });
    _commitRichChange(sheet);
  }

  function setStyleAlign(align) {
    if (!['left', 'center', 'right'].includes(align)) return;
    _host?.exitEditMode?.();
    const sheet = _host?.getActiveSheet?.();
    if (!sheet) return;
    _ensureSheetRichFields(sheet);
    const coords = _host?.getSelectedCoords?.() || ['A1'];
    coords.forEach((coord) => {
      const key = String(coord).toUpperCase();
      const entry = sheet.cell_styles[key] ? { ...sheet.cell_styles[key] } : {};
      entry.align = align;
      sheet.cell_styles[key] = entry;
    });
    _commitRichChange(sheet);
  }

  function setStyleColor(kind, hexVal) {
    if (kind !== 'fg' && kind !== 'bg') return;
    const hex = normalizeHexColor(hexVal);
    if (!hex) return;
    _host?.exitEditMode?.();
    const sheet = _host?.getActiveSheet?.();
    if (!sheet) return;
    _ensureSheetRichFields(sheet);
    const coords = _host?.getSelectedCoords?.() || ['A1'];
    coords.forEach((coord) => {
      const key = String(coord).toUpperCase();
      const entry = sheet.cell_styles[key] ? { ...sheet.cell_styles[key] } : {};
      entry[kind] = hex;
      sheet.cell_styles[key] = entry;
    });
    const sw = document.getElementById(kind === 'fg' ? 'ss-fmt-fg-swatch' : 'ss-fmt-bg-swatch');
    if (sw) sw.style.backgroundColor = hex;
    _commitRichChange(sheet);
  }

  function clearSelectedFormatting() {
    _host?.exitEditMode?.();
    const sheet = _host?.getActiveSheet?.();
    if (!sheet) return;
    _ensureSheetRichFields(sheet);
    const coords = _host?.getSelectedCoords?.() || ['A1'];
    coords.forEach((coord) => {
      const key = String(coord).toUpperCase();
      delete sheet.cell_styles[key];
      if (sheet.wrap_cells) delete sheet.wrap_cells[key];
    });
    _commitRichChange(sheet, `Cleared formatting on ${coords.length === 1 ? coords[0] : `${coords.length} cells`}.`);
  }

  function toggleTableOnSelection() {
    _host?.exitEditMode?.();
    const sheet = _host?.getActiveSheet?.();
    if (!sheet) return;
    _ensureSheetRichFields(sheet);
    const coords = _host?.getSelectedCoords?.() || ['A1'];
    const activeCoord = _host?.getActiveCoord?.() || coords[0] || 'A1';
    const activeP = parseCoord(activeCoord);

    // If active cell is already inside a table, toggle it off
    if (activeP) {
      const existingIdx = sheet.tables.findIndex((tbl) => {
        const rng = parseA1Range(tbl?.ref);
        return rng && coordInRange(activeP.colIndex, activeP.rowNum, rng);
      });
      if (existingIdx >= 0) {
        const removed = sheet.tables.splice(existingIdx, 1)[0];
        if (sheet.auto_filter && sheet.auto_filter.ref === removed?.ref) {
          sheet.auto_filter = null;
          delete _activeFiltersBySheet[_sheetFilterKey(sheet)];
        }
        _commitRichChange(sheet, `Removed table layout (${removed?.ref || 'Table'}).`);
        return;
      }
    }

    // Build table range from selected cells (or auto-expand contiguous data block if only 1 cell selected)
    let rng = coordsToBoundingRange(coords);
    if (!rng) return;
    if (rng.startCol === rng.endCol && rng.startRow === rng.endRow) {
      const cells = sheet.cells || {};
      let maxC = rng.startCol;
      let maxR = rng.startRow;
      const colLimit = sheet.col_count || 10;
      const rowLimit = sheet.row_count || 25;
      for (let c = rng.startCol; c < colLimit; c++) {
        if (String(cells[`${colIdxToLetter(c)}${rng.startRow}`] ?? '').trim() !== '') {
          maxC = c;
        }
      }
      for (let r = rng.startRow; r <= rowLimit; r++) {
        let rowHasVal = false;
        for (let c = rng.startCol; c <= Math.max(maxC, rng.startCol); c++) {
          if (String(cells[`${colIdxToLetter(c)}${r}`] ?? '').trim() !== '') {
            rowHasVal = true;
            break;
          }
        }
        if (rowHasVal) maxR = r;
      }
      rng = {
        startCol: rng.startCol,
        endCol: Math.max(maxC, Math.min(colLimit - 1, rng.startCol + 3)),
        startRow: rng.startRow,
        endRow: Math.max(maxR, Math.min(rowLimit, rng.startRow + 5)),
        ref: ''
      };
      rng.ref = `${colIdxToLetter(rng.startCol)}${rng.startRow}:${colIdxToLetter(rng.endCol)}${rng.endRow}`;
    }

    const tblName = `Table${sheet.tables.length + 1}`;
    sheet.tables.push({
      name: tblName,
      ref: rng.ref,
      header_row: true,
      banded_rows: true,
      style_name: 'TableStyleMedium2',
      header_bg: '#1e40af',
      header_fg: '#ffffff',
      stripe_bg: '#eff6ff',
      border_color: '#93c5fd'
    });
    sheet.auto_filter = {
      ref: rng.ref,
      header_row: rng.startRow,
      start_col: rng.startCol,
      end_col: rng.endCol,
      end_row: rng.endRow
    };
    _commitRichChange(sheet, `Applied Table layout & Filter on ${rng.ref}.`);
  }

  function toggleAutoFilterOnSelection() {
    _host?.exitEditMode?.();
    const sheet = _host?.getActiveSheet?.();
    if (!sheet) return;
    _ensureSheetRichFields(sheet);

    if (sheet.auto_filter) {
      sheet.auto_filter = null;
      delete _activeFiltersBySheet[_sheetFilterKey(sheet)];
      closePopover();
      _commitRichChange(sheet, 'AutoFilter turned off.');
      return;
    }

    const coords = _host?.getSelectedCoords?.() || ['A1'];
    let rng = coordsToBoundingRange(coords);
    if (!rng) return;

    const cells = sheet.cells || {};
    const colLimit = sheet.col_count || 10;
    const rowLimit = sheet.row_count || 25;
    if (rng.startCol === rng.endCol) {
      let maxC = rng.startCol;
      for (let c = 0; c < colLimit; c++) {
        if (String(cells[`${colIdxToLetter(c)}${rng.startRow}`] ?? '').trim() !== '') {
          if (c < rng.startCol) rng.startCol = c;
          if (c > maxC) maxC = c;
        }
      }
      rng.endCol = Math.max(maxC, rng.startCol);
    }
    let maxR = rng.endRow;
    Object.keys(cells).forEach((k) => {
      if (String(cells[k] ?? '').trim() === '') return;
      const p = parseCoord(k);
      if (p && p.colIndex >= rng.startCol && p.colIndex <= rng.endCol && p.rowNum > maxR) {
        maxR = p.rowNum;
      }
    });
    rng.endRow = Math.min(rowLimit, Math.max(maxR, rng.startRow + 1));
    rng.ref = `${colIdxToLetter(rng.startCol)}${rng.startRow}:${colIdxToLetter(rng.endCol)}${rng.endRow}`;

    sheet.auto_filter = {
      ref: rng.ref,
      header_row: rng.startRow,
      start_col: rng.startCol,
      end_col: rng.endCol,
      end_row: rng.endRow
    };
    _commitRichChange(sheet, `AutoFilter enabled on Row ${rng.startRow} (${rng.ref}).`);
  }

  function syncToolbarUI() {
    if (typeof document === 'undefined') return;
    const sheet = _host?.getActiveSheet?.();
    if (!sheet) return;
    const activeCoord = _host?.getActiveCoord?.() || 'A1';
    const p = parseCoord(activeCoord) || { colIndex: 0, rowNum: 1 };
    const eff = getCellEffectiveStyle(sheet, activeCoord, p.rowNum, p.colIndex);

    const setActive = (id, on) => {
      const el = document.getElementById(id);
      if (el) el.classList.toggle('ss-fmt-btn-active', Boolean(on));
    };

    setActive('btn-ss-fmt-bold', eff.b);
    setActive('btn-ss-fmt-italic', eff.i);
    setActive('btn-ss-fmt-underline', eff.u);
    setActive('btn-ss-fmt-border', eff.border);
    setActive('btn-ss-fmt-align-left', eff.align === 'left');
    setActive('btn-ss-fmt-align-center', eff.align === 'center');
    setActive('btn-ss-fmt-align-right', eff.align === 'right');
    setActive('btn-ss-fmt-table', eff.inTable);
    setActive('btn-ss-fmt-filter', Boolean(getEffectiveAutoFilter(sheet)));

    const dv = resolveDataValidationForCell(sheet, activeCoord, _host?.getWorkbook?.()?.sheets || []);
    setActive('btn-ss-fmt-dropdown', Boolean(dv));

    const fgSw = document.getElementById('ss-fmt-fg-swatch');
    const fgIn = document.getElementById('ss-fmt-fg-input');
    if (fgSw) fgSw.style.backgroundColor = eff.fg || '#0f172a';
    if (fgIn && eff.fg) fgIn.value = eff.fg;

    const bgSw = document.getElementById('ss-fmt-bg-swatch');
    const bgIn = document.getElementById('ss-fmt-bg-input');
    if (bgSw) bgSw.style.backgroundColor = eff.bg || '#fef08a';
    if (bgIn && eff.bg) bgIn.value = eff.bg;

    const activeFilters = getActiveColumnFiltersMap(sheet);
    const activeFilterCount = Object.keys(activeFilters).filter((k) => activeFilters[k] instanceof Set).length;
    const clearBtn = document.getElementById('btn-ss-clear-filters');
    const clearLbl = document.getElementById('ss-clear-filters-label');
    if (clearBtn) {
      clearBtn.classList.toggle('hidden', activeFilterCount === 0);
      if (clearLbl && activeFilterCount > 0) {
        clearLbl.textContent = `Clear Filters (${activeFilterCount})`;
      }
    }
  }

  function closePopover() {
    if (typeof document === 'undefined') return;
    const pop = document.getElementById('ss-rich-popover');
    if (pop) {
      pop.classList.add('hidden');
      pop.innerHTML = '';
    }
  }

  function _positionPopover(pop, anchorEl) {
    if (!pop || !anchorEl) return;
    pop.classList.remove('hidden');
    const rect = anchorEl.getBoundingClientRect();
    const popW = Math.min(300, Math.max(220, pop.offsetWidth || 240));
    const popH = pop.offsetHeight || 260;
    let left = rect.left;
    let top = rect.bottom + 4;
    if (left + popW > window.innerWidth - 12) {
      left = Math.max(10, window.innerWidth - popW - 12);
    }
    if (top + popH > window.innerHeight - 12) {
      top = Math.max(10, rect.top - popH - 4);
    }
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  }

  function openFilterPopover(colIdx, anchorEl, event) {
    if (event) {
      event.preventDefault();
      event.stopPropagation();
    }
    const sheet = _host?.getActiveSheet?.();
    const af = getEffectiveAutoFilter(sheet);
    const pop = document.getElementById('ss-rich-popover');
    if (!sheet || !af || !pop) return;

    const colLetter = colIdxToLetter(colIdx);
    const cells = sheet.cells || {};
    const evalFn = _host?.evaluateCellDisplay || ((v) => String(v ?? ''));
    const headerTitle = String(evalFn(cells[`${colLetter}${af.header_row}`] ?? '', cells) || `Column ${colLetter}`).trim();
    const endRow = getAutoFilterEffectiveEndRow(sheet, af);

    const countsMap = new Map();
    for (let r = af.header_row + 1; r <= endRow; r++) {
      const val = String(evalFn(cells[`${colLetter}${r}`] ?? '', cells) ?? '').trim();
      countsMap.set(val, (countsMap.get(val) || 0) + 1);
    }
    const uniqueVals = Array.from(countsMap.keys()).sort((a, b) => {
      if (a === '') return 1;
      if (b === '') return -1;
      return a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });
    });

    const activeMap = getActiveColumnFiltersMap(sheet);
    const existingAllowed = activeMap[colIdx] instanceof Set ? activeMap[colIdx] : null;
    const selectedSet = new Set(existingAllowed ? Array.from(existingAllowed) : uniqueVals);

    pop.innerHTML = `
      <div class="px-3 py-2 bg-slate-100 border-b border-slate-200 flex items-center justify-between gap-2">
        <div class="font-bold text-slate-800 truncate text-xs"><i class="fas fa-filter text-sky-600 mr-1.5"></i>${escapeHtmlSafe(headerTitle)} (${colLetter})</div>
        <button type="button" id="ss-pop-close" class="text-slate-500 hover:text-slate-900 px-1"><i class="fas fa-times"></i></button>
      </div>
      <div class="p-2 border-b border-slate-200 flex items-center gap-1.5">
        <button type="button" id="ss-pop-sort-asc" class="flex-1 px-2 py-1 rounded bg-slate-100 hover:bg-sky-50 border border-slate-300 text-slate-800 text-[11px] font-semibold flex items-center justify-center gap-1"><i class="fas fa-sort-alpha-down text-sky-600"></i>Sort A–Z</button>
        <button type="button" id="ss-pop-sort-desc" class="flex-1 px-2 py-1 rounded bg-slate-100 hover:bg-sky-50 border border-slate-300 text-slate-800 text-[11px] font-semibold flex items-center justify-center gap-1"><i class="fas fa-sort-alpha-up text-sky-600"></i>Sort Z–A</button>
      </div>
      <div class="p-2 space-y-2">
        <input type="text" id="ss-pop-search" placeholder="Search values..." class="w-full rounded px-2 py-1 text-xs">
        <div class="flex items-center justify-between text-[11px] px-0.5">
          <button type="button" id="ss-pop-sel-all" class="text-sky-700 hover:underline font-semibold">Select All</button>
          <button type="button" id="ss-pop-clr-all" class="text-slate-600 hover:underline font-semibold">Uncheck All</button>
        </div>
        <div id="ss-pop-val-list" class="max-h-[175px] overflow-y-auto border border-slate-200 rounded p-1.5 space-y-1 bg-slate-50"></div>
      </div>
      <div class="px-2.5 py-2 bg-slate-100 border-t border-slate-200 flex items-center justify-between gap-2">
        <button type="button" id="ss-pop-clear-col" class="px-2 py-1 rounded text-[11px] font-semibold text-rose-700 hover:bg-rose-50">Clear Filter</button>
        <div class="flex items-center gap-1.5">
          <button type="button" id="ss-pop-cancel" class="px-2.5 py-1 rounded border border-slate-300 bg-white text-slate-700 text-[11px] font-semibold hover:bg-slate-50">Cancel</button>
          <button type="button" id="ss-pop-apply" class="px-3 py-1 rounded bg-sky-600 hover:bg-sky-700 text-white text-[11px] font-bold">Apply</button>
        </div>
      </div>
    `;

    const listEl = pop.querySelector('#ss-pop-val-list');
    const searchEl = pop.querySelector('#ss-pop-search');

    const renderList = (query = '') => {
      const q = String(query || '').trim().toLowerCase();
      listEl.innerHTML = '';
      let shown = 0;
      uniqueVals.forEach((val) => {
        const label = val === '' ? '(Blanks)' : val;
        if (q && !label.toLowerCase().includes(q)) return;
        shown++;
        const row = document.createElement('label');
        row.className = 'flex items-center justify-between gap-2 px-1.5 py-0.5 rounded hover:bg-sky-50 cursor-pointer text-xs text-slate-800';
        const left = document.createElement('span');
        left.className = 'flex items-center gap-1.5 min-w-0';
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.checked = selectedSet.has(val);
        cb.className = 'rounded border-slate-400 text-sky-600 shrink-0';
        cb.addEventListener('change', () => {
          if (cb.checked) selectedSet.add(val);
          else selectedSet.delete(val);
        });
        const txt = document.createElement('span');
        txt.className = val === '' ? 'italic text-slate-500 truncate' : 'truncate';
        txt.textContent = label;
        left.appendChild(cb);
        left.appendChild(txt);
        const cnt = document.createElement('span');
        cnt.className = 'text-[10px] font-mono text-slate-400 shrink-0';
        cnt.textContent = String(countsMap.get(val) || 0);
        row.appendChild(left);
        row.appendChild(cnt);
        listEl.appendChild(row);
      });
      if (shown === 0) {
        listEl.innerHTML = '<div class="text-[11px] text-slate-400 text-center py-3">No matching values</div>';
      }
    };

    renderList('');
    searchEl.addEventListener('input', () => renderList(searchEl.value));
    pop.querySelector('#ss-pop-close').onclick = closePopover;
    pop.querySelector('#ss-pop-cancel').onclick = closePopover;
    pop.querySelector('#ss-pop-sel-all').onclick = () => {
      uniqueVals.forEach((v) => selectedSet.add(v));
      renderList(searchEl.value);
    };
    pop.querySelector('#ss-pop-clr-all').onclick = () => {
      selectedSet.clear();
      renderList(searchEl.value);
    };
    pop.querySelector('#ss-pop-sort-asc').onclick = () => {
      if (computeSortedSheetRows(sheet, colIdx, 'asc', evalFn)) {
        closePopover();
        _commitRichChange(sheet, `Sorted Column ${colLetter} A → Z.`);
      } else {
        closePopover();
      }
    };
    pop.querySelector('#ss-pop-sort-desc').onclick = () => {
      if (computeSortedSheetRows(sheet, colIdx, 'desc', evalFn)) {
        closePopover();
        _commitRichChange(sheet, `Sorted Column ${colLetter} Z → A.`);
      } else {
        closePopover();
      }
    };
    pop.querySelector('#ss-pop-clear-col').onclick = () => {
      const key = _sheetFilterKey(sheet);
      if (_activeFiltersBySheet[key]) {
        delete _activeFiltersBySheet[key][colIdx];
      }
      closePopover();
      _host?.renderGrid?.();
      syncToolbarUI();
    };
    pop.querySelector('#ss-pop-apply').onclick = () => {
      const key = _sheetFilterKey(sheet);
      if (!_activeFiltersBySheet[key]) _activeFiltersBySheet[key] = {};
      if (selectedSet.size === uniqueVals.length) {
        delete _activeFiltersBySheet[key][colIdx];
      } else {
        _activeFiltersBySheet[key][colIdx] = new Set(selectedSet);
      }
      closePopover();
      _host?.renderGrid?.();
      syncToolbarUI();
    };

    _positionPopover(pop, anchorEl);
    searchEl.focus();
  }

  function openCellDropdownPopover(coord, anchorEl, event) {
    if (event) {
      event.preventDefault();
      event.stopPropagation();
    }
    const sheet = _host?.getActiveSheet?.();
    const pop = document.getElementById('ss-rich-popover');
    if (!sheet || !pop) return;
    const allSheets = _host?.getWorkbook?.()?.sheets || [];
    const dv = resolveDataValidationForCell(sheet, coord, allSheets);
    if (!dv || dv.options.length === 0) return;

    const currentVal = String(sheet.cells?.[coord] ?? '').trim();
    pop.innerHTML = `
      <div class="px-3 py-1.5 bg-slate-100 border-b border-slate-200 flex items-center justify-between gap-2">
        <span class="font-bold text-slate-700 text-[11px]"><i class="fas fa-caret-square-down text-purple-600 mr-1.5"></i>${escapeHtmlSafe(coord)} List</span>
        <button type="button" id="ss-dv-edit-link" class="text-[10px] font-semibold text-sky-700 hover:underline">Edit Options</button>
      </div>
      <div id="ss-dv-opt-list" class="max-h-[210px] overflow-y-auto py-1 divide-y divide-slate-100"></div>
      <div class="px-2.5 py-1.5 bg-slate-50 border-t border-slate-200 flex items-center justify-between">
        <button type="button" id="ss-dv-clear-val" class="text-[11px] text-rose-600 hover:underline font-semibold">Clear Cell</button>
        <button type="button" id="ss-dv-close" class="text-[11px] text-slate-500 hover:text-slate-900 font-semibold">Close</button>
      </div>
    `;

    const listEl = pop.querySelector('#ss-dv-opt-list');
    dv.options.forEach((opt) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      const isSelected = opt === currentVal;
      btn.className = `w-full text-left px-3 py-1.5 text-xs flex items-center justify-between gap-2 transition-colors ${
        isSelected ? 'bg-sky-50 text-sky-800 font-bold' : 'text-slate-800 hover:bg-slate-100'
      }`;
      const labelSpan = document.createElement('span');
      labelSpan.className = 'truncate';
      labelSpan.textContent = opt;
      btn.appendChild(labelSpan);
      if (isSelected) {
        const chk = document.createElement('i');
        chk.className = 'fas fa-check text-sky-600 text-[10px] shrink-0';
        btn.appendChild(chk);
      }
      btn.onclick = () => {
        closePopover();
        _host?.setCellValue?.(coord, opt);
      };
      listEl.appendChild(btn);
    });

    pop.querySelector('#ss-dv-clear-val').onclick = () => {
      closePopover();
      _host?.setCellValue?.(coord, '');
    };
    pop.querySelector('#ss-dv-close').onclick = closePopover;
    pop.querySelector('#ss-dv-edit-link').onclick = () => {
      openDropdownEditorPopover(anchorEl);
    };

    _positionPopover(pop, anchorEl);
  }

  function openDropdownEditorPopover(anchorEl) {
    _host?.exitEditMode?.();
    const sheet = _host?.getActiveSheet?.();
    const pop = document.getElementById('ss-rich-popover');
    if (!sheet || !pop) return;
    _ensureSheetRichFields(sheet);

    const coords = _host?.getSelectedCoords?.() || ['A1'];
    const activeCoord = _host?.getActiveCoord?.() || coords[0] || 'A1';
    const rng = coordsToBoundingRange(coords);
    const targetRef = rng ? rng.ref : activeCoord;
    const existing = resolveDataValidationForCell(sheet, activeCoord, _host?.getWorkbook?.()?.sheets || []);

    pop.innerHTML = `
      <div class="px-3 py-2 bg-slate-100 border-b border-slate-200 flex items-center justify-between gap-2">
        <div class="font-bold text-slate-800 text-xs"><i class="fas fa-caret-square-down text-purple-600 mr-1.5"></i>Dropdown List (${escapeHtmlSafe(targetRef)})</div>
        <button type="button" id="ss-dve-close" class="text-slate-500 hover:text-slate-900 px-1"><i class="fas fa-times"></i></button>
      </div>
      <div class="p-3 space-y-2">
        <label class="block text-[11px] font-semibold text-slate-700">Options (comma or one per line)</label>
        <textarea id="ss-dve-input" rows="4" placeholder="OK, NG, Pending, Hold" class="w-full rounded px-2 py-1.5 text-xs font-mono">${escapeHtmlSafe(existing ? existing.options.join(', ') : '')}</textarea>
        <p class="text-[10px] text-slate-500">Applies Excel Data Validation dropdown to <strong>${escapeHtmlSafe(targetRef)}</strong> and syncs with .xlsx.</p>
      </div>
      <div class="px-3 py-2 bg-slate-100 border-t border-slate-200 flex items-center justify-between gap-2">
        <button type="button" id="ss-dve-remove" class="px-2 py-1 rounded text-[11px] font-semibold text-rose-700 hover:bg-rose-50 ${existing ? '' : 'invisible'}">Remove List</button>
        <div class="flex items-center gap-1.5">
          <button type="button" id="ss-dve-cancel" class="px-2.5 py-1 rounded border border-slate-300 bg-white text-slate-700 text-[11px] font-semibold">Cancel</button>
          <button type="button" id="ss-dve-save" class="px-3 py-1 rounded bg-purple-600 hover:bg-purple-700 text-white text-[11px] font-bold">Save List</button>
        </div>
      </div>
    `;

    const inputEl = pop.querySelector('#ss-dve-input');
    pop.querySelector('#ss-dve-close').onclick = closePopover;
    pop.querySelector('#ss-dve-cancel').onclick = closePopover;
    pop.querySelector('#ss-dve-remove').onclick = () => {
      if (existing && existing.ruleIndex >= 0) {
        sheet.data_validations.splice(existing.ruleIndex, 1);
      }
      closePopover();
      _commitRichChange(sheet, `Removed dropdown list from ${targetRef}.`);
    };
    pop.querySelector('#ss-dve-save').onclick = () => {
      const opts = String(inputEl.value || '')
        .split(/[\r\n,]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const uniqueOpts = Array.from(new Set(opts));
      if (uniqueOpts.length === 0) {
        if (existing && existing.ruleIndex >= 0) {
          sheet.data_validations.splice(existing.ruleIndex, 1);
        }
        closePopover();
        _commitRichChange(sheet, `Removed dropdown list from ${targetRef}.`);
        return;
      }
      const newRule = {
        sqref: targetRef,
        options: uniqueOpts,
        formula: `"${uniqueOpts.join(',')}"`
      };
      if (existing && existing.ruleIndex >= 0 && sheet.data_validations[existing.ruleIndex]?.sqref === targetRef) {
        sheet.data_validations[existing.ruleIndex] = newRule;
      } else {
        sheet.data_validations.push(newRule);
      }
      closePopover();
      _commitRichChange(sheet, `Saved dropdown list (${uniqueOpts.length} items) on ${targetRef}.`);
    };

    _positionPopover(pop, anchorEl || document.getElementById('btn-ss-fmt-dropdown'));
    inputEl.focus();
  }

  return {
    // Pure logic exports (unit-testable in Node)
    colLetterToIdx,
    colIdxToLetter,
    parseCoord,
    parseA1Range,
    coordInRange,
    coordMatchesSqref,
    normalizeHexColor,
    resolveDataValidationOptions,
    resolveDataValidationForCell,
    extractBorderSides,
    getCellEffectiveStyle,
    resolveCellCollapsedBorders,
    buildCellInlineStyleStrings,
    getEffectiveAutoFilter,
    isAutoFilterHeaderCell,
    getAutoFilterEffectiveEndRow,
    computeHiddenRowsByFilters,
    computeSortedSheetRows,
    coordsToBoundingRange,
    // Interactive UI exports
    bindHost,
    getActiveColumnFiltersMap,
    isColumnFilterActive,
    getHiddenRowsForSheet,
    clearAllActiveColumnFilters,
    toggleStyleFlag,
    setStyleAlign,
    setStyleColor,
    clearSelectedFormatting,
    toggleTableOnSelection,
    toggleAutoFilterOnSelection,
    syncToolbarUI,
    closePopover,
    openFilterPopover,
    openCellDropdownPopover,
    openDropdownEditorPopover
  };
});
