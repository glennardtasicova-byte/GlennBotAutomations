(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.GlennBotSpreadsheetOverflow = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : window, function () {
  /**
   * Computes Excel-style horizontal overflow spans for a single spreadsheet row.
   *
   * Rules (matching Microsoft Excel):
   *  - Empty cells never overflow (spanCols = 1).
   *  - Cells with Wrap Text enabled never overflow horizontally (spanCols = 1).
   *  - Non-empty unwrapped cells overflow right across consecutive EMPTY neighbor
   *    cells until hitting either a non-empty cell, an actively edited cell, or the
   *    end of the sheet columns.
   *
   * @param {string[]} rowDisplayValues - Evaluated display text per column (0..colCount-1)
   * @param {number[]} colWidthsPx      - Width in px per column (0..colCount-1)
   * @param {boolean[]} wrapFlags       - Wrap Text enabled flag per column
   * @param {number} [editingColIndex=-1] - Column index currently in inline edit mode (-1 if none)
   * @returns {Array<{canOverflow: boolean, spanCols: number, maxWidthPx: number}>}
   */
  function computeRowOverflowSpans(rowDisplayValues, colWidthsPx, wrapFlags, editingColIndex = -1) {
    const colCount = Array.isArray(colWidthsPx) ? colWidthsPx.length : 0;
    const result = new Array(colCount);

    for (let c = 0; c < colCount; c++) {
      const baseWidth = Math.max(40, Number(colWidthsPx[c] || 145));
      const text = String((rowDisplayValues && rowDisplayValues[c]) ?? '');
      const isWrapped = Boolean(wrapFlags && wrapFlags[c]);

      if (isWrapped || text.trim() === '') {
        result[c] = {
          canOverflow: false,
          spanCols: 1,
          maxWidthPx: baseWidth,
        };
        continue;
      }

      let spanCols = 1;
      let maxWidthPx = baseWidth;

      while (c + spanCols < colCount) {
        const nextIdx = c + spanCols;
        const nextText = String((rowDisplayValues && rowDisplayValues[nextIdx]) ?? '');
        if (nextText.trim() !== '' || nextIdx === editingColIndex) {
          break;
        }
        maxWidthPx += Math.max(40, Number(colWidthsPx[nextIdx] || 145));
        spanCols += 1;
      }

      result[c] = {
        canOverflow: spanCols > 1,
        spanCols,
        maxWidthPx,
      };
    }

    return result;
  }

  /**
   * Computes which exact vertical column borders a cell's rendered text physically crosses,
   * so only the crossed internal borders between empty cells are hidden (just like MS Excel).
   *
   * Example:
   *  - Cell A1 (colIndex=0, width 145px) has text width 260px and spanCols=10 (B1..J1 empty).
   *  - 260 > 145 - 2 => crosses border 0|1 (A|B).
   *  - 260 <= 145 + 145 - 2 (288) => stops inside B1; border 1|2 (B|C) remains visible!
   *  - Returns [0] (meaning border between col 0 and col 1 is crossed).
   *
   * @param {number} colIndex     - Starting column index of the overflowing cell
   * @param {number} textWidthPx  - Measured visual width of text including horizontal padding
   * @param {number[]} colWidthsPx - Width in px per column
   * @param {number} spanCols     - Max available column span (>= 1)
   * @returns {number[]} Array of left-column indices whose right border is crossed
   */
  function computeCrossedBorderIndices(colIndex, textWidthPx, colWidthsPx, spanCols) {
    const crossed = [];
    if (!Array.isArray(colWidthsPx) || spanCols <= 1) return crossed;
    const measured = Number(textWidthPx || 0);
    if (measured <= 0) return crossed;

    let accWidth = Math.max(40, Number(colWidthsPx[colIndex] || 145));
    const maxBorderStep = Math.min(spanCols - 1, colWidthsPx.length - 1 - colIndex);

    for (let step = 0; step < maxBorderStep; step++) {
      if (measured > accWidth - 2) {
        crossed.push(colIndex + step);
        accWidth += Math.max(40, Number(colWidthsPx[colIndex + step + 1] || 145));
      } else {
        break;
      }
    }

    return crossed;
  }

  /**
   * Computes the expanded inline-editing input width (in px) so long cell values
   * can also be seen & edited comfortably across empty right-hand cells like MS Excel.
   *
   * @param {number} baseColWidthPx   - Width of the edited cell's column
   * @param {number} textWidthPx      - Estimated or measured width of current input text
   * @param {number} availableSpanPx  - Available width across empty right-hand cells
   * @returns {number}
   */
  function computeEditingInputWidthPx(baseColWidthPx, textWidthPx, availableSpanPx) {
    const baseW = Math.max(55, Number(baseColWidthPx || 145));
    const availW = Math.max(baseW, Number(availableSpanPx || baseW));
    const desiredW = Math.ceil(Number(textWidthPx || 0)) + 28;
    if (desiredW <= baseW) return baseW;
    return Math.min(availW, desiredW);
  }

  return {
    computeRowOverflowSpans,
    computeCrossedBorderIndices,
    computeEditingInputWidthPx,
  };
});
