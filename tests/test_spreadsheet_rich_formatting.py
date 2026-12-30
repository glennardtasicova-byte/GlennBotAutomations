import io
import unittest
import zipfile

from services.spreadsheet_formatting import (
    vba_bgr_to_hex,
    normalize_cell_styles_map,
    normalize_auto_filter,
    normalize_data_validations,
    normalize_tables,
)
from routers.spreadsheet_routes import (
    build_xlsx_bytes_from_sheets,
    validate_and_parse_xlsx_bytes,
)
from services.excel_portal_service import build_excel_vba_macro_source


class TestSpreadsheetRichFormatting(unittest.TestCase):
    def test_vba_bgr_to_hex(self):
        # Pure red in VBA RGB(255, 0, 0) = 255 -> #ff0000
        self.assertEqual(vba_bgr_to_hex(255), "#ff0000")
        # Pure blue in VBA RGB(0, 0, 255) = 16711680 -> #0000ff
        self.assertEqual(vba_bgr_to_hex(0xFF0000), "#0000ff")
        # Yellow RGB(254, 240, 138) -> BGR = (138<<16)|(240<<8)|254
        bgr_yellow = (138 << 16) | (240 << 8) | 254
        self.assertEqual(vba_bgr_to_hex(bgr_yellow), "#fef08a")

    def test_xlsx_roundtrip_styles_filter_and_dropdowns(self):
        sheets = [
            {
                "id": "sheet_1",
                "name": "Inspection",
                "row_count": 20,
                "col_count": 6,
                "cells": {
                    "A1": "EPSON QUALITY LOG",
                    "A3": "Part Code",
                    "B3": "Supplier",
                    "C3": "PE Judgment",
                    "A4": "P-100",
                    "B4": "Acme Corp",
                    "C4": "OK",
                    "A5": "P-200",
                    "B5": "Beta Mfg",
                    "C5": "NG",
                },
                "wrap_cells": {"B4": True},
                "cell_styles": {
                    "A1": {"b": True, "u": True, "fg": "#1e3a8a", "bg": "#dbeafe", "align": "center"},
                    "A3": {"b": True, "i": True, "fg": "#ffffff", "bg": "#1e40af", "border": True, "bc": "#93c5fd"},
                    "C4": {"b": True, "fg": "#166534", "bg": "#dcfce7"},
                    "C5": {"b": True, "fg": "#991b1b", "bg": "#fee2e2"},
                },
                "auto_filter": {
                    "ref": "A3:C5",
                    "header_row": 3,
                    "start_col": 0,
                    "end_col": 2,
                    "end_row": 5,
                },
                "data_validations": [
                    {"sqref": "C4:C20", "options": ["OK", "NG", "Pending"], "formula": '"OK,NG,Pending"'}
                ],
                "tables": [],
            },
            {
                "id": "sheet_2",
                "name": "Lists",
                "row_count": 10,
                "col_count": 3,
                "cells": {"A1": "Alpha", "A2": "Beta", "A3": "Gamma"},
                "wrap_cells": {},
                "cell_styles": {},
                "auto_filter": None,
                "data_validations": [],
                "tables": [],
            },
        ]

        xlsx_bytes = build_xlsx_bytes_from_sheets(sheets)
        parsed = validate_and_parse_xlsx_bytes(xlsx_bytes, "RichTest.xlsx")

        self.assertEqual(parsed.get("status"), "success", parsed.get("message"))
        sh0 = parsed["sheets"][0]

        # Cell styles preserved cleanly
        self.assertTrue(sh0["cell_styles"]["A1"].get("b"))
        self.assertTrue(sh0["cell_styles"]["A1"].get("u"))
        self.assertEqual(sh0["cell_styles"]["A1"].get("fg"), "#1e3a8a")
        self.assertEqual(sh0["cell_styles"]["A1"].get("bg"), "#dbeafe")
        self.assertEqual(sh0["cell_styles"]["A1"].get("align"), "center")

        self.assertTrue(sh0["cell_styles"]["A3"].get("b"))
        self.assertTrue(sh0["cell_styles"]["A3"].get("i"))
        self.assertTrue(sh0["cell_styles"]["A3"].get("border"))
        self.assertEqual(sh0["cell_styles"]["C4"].get("bg"), "#dcfce7")
        self.assertEqual(sh0["cell_styles"]["C5"].get("fg"), "#991b1b")

        # Wrap text preserved
        self.assertTrue(sh0["wrap_cells"].get("B4"))

        # AutoFilter preserved
        self.assertIsNotNone(sh0["auto_filter"])
        self.assertEqual(sh0["auto_filter"]["header_row"], 3)
        self.assertEqual(sh0["auto_filter"]["start_col"], 0)
        self.assertEqual(sh0["auto_filter"]["end_col"], 2)

        # Data Validation dropdown preserved
        self.assertEqual(len(sh0["data_validations"]), 1)
        self.assertEqual(sh0["data_validations"][0]["sqref"], "C4:C20")
        self.assertEqual(sh0["data_validations"][0]["options"], ["OK", "NG", "Pending"])

    def test_xlsx_excel_table_xml_detection(self):
        # Build a valid .xlsx then inject xl/tables/table1.xml + worksheet rels + <tableParts>
        base_bytes = build_xlsx_bytes_from_sheets(
            [
                {
                    "id": "sheet_1",
                    "name": "Sheet1",
                    "cells": {"A1": "Item", "B1": "Status", "A2": "Bolt", "B2": "OK"},
                }
            ]
        )
        out_buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(base_bytes), "r") as zin, zipfile.ZipFile(
            out_buf, "w", zipfile.ZIP_DEFLATED
        ) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "xl/worksheets/sheet1.xml":
                    txt = data.decode("utf-8")
                    txt = txt.replace(
                        "</worksheet>",
                        '<tableParts count="1"><tablePart r:id="rIdT1"/></tableParts></worksheet>',
                    )
                    if 'xmlns:r=' not in txt:
                        txt = txt.replace(
                            "<worksheet ",
                            '<worksheet xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ',
                        )
                    data = txt.encode("utf-8")
                zout.writestr(item, data)

            zout.writestr(
                "xl/worksheets/_rels/sheet1.xml.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rIdT1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/table" Target="../tables/table1.xml"/>'
                "</Relationships>",
            )
            zout.writestr(
                "xl/tables/table1.xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<table xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" id="1" name="QualityTable" displayName="QualityTable" ref="A1:B2" headerRowCount="1">'
                '<autoFilter ref="A1:B2"/>'
                '<tableStyleInfo name="TableStyleMedium7" showRowStripes="1"/>'
                "</table>",
            )

        parsed = validate_and_parse_xlsx_bytes(out_buf.getvalue(), "TableTest.xlsx")
        self.assertEqual(parsed.get("status"), "success", parsed.get("message"))
        sh0 = parsed["sheets"][0]
        self.assertEqual(len(sh0["tables"]), 1)
        tbl = sh0["tables"][0]
        self.assertEqual(tbl["name"], "QualityTable")
        self.assertEqual(tbl["ref"], "A1:B2")
        self.assertTrue(tbl["banded_rows"])
        self.assertEqual(tbl["header_bg"], "#047857")  # Green TableStyleMedium7 palette
        self.assertIsNotNone(sh0["auto_filter"])

    def test_cross_sheet_dropdown_normalization(self):
        sheets = [
            {"name": "Main", "cells": {}},
            {"name": "Lookup", "cells": {"A1": "Pass", "A2": "Fail", "A3": "Hold"}},
        ]
        dvs = normalize_data_validations(
            [{"sqref": "D2:D50", "formula": "=Lookup!$A$1:$A$3"}],
            current_sheet_name="Main",
            sheets_by_name={"main": sheets[0], "lookup": sheets[1]},
        )
        self.assertEqual(len(dvs), 1)
        self.assertEqual(dvs[0]["options"], ["Pass", "Fail", "Hold"])

    def test_xlsx_roundtrip_per_side_borders_do_not_expand_neighbors(self):
        sheets = [
            {
                "id": "sheet_1",
                "name": "Sheet1",
                "row_count": 15,
                "col_count": 6,
                "cells": {"B5": "Anyare sayo boss?", "C5": "asdasd"},
                "cell_styles": {
                    "B4": {"bb": True, "bc": "#000000"},
                    "B5": {"bt": True, "br": True, "bb": True, "bl": True, "bc": "#000000"},
                    "C5": {"bt": True, "br": True, "bb": True, "bl": True, "bc": "#000000"},
                    "D5": {"bl": True, "bc": "#000000"},
                    "B12": {"bt": True, "bc": "#000000"},
                },
            }
        ]
        xlsx_bytes = build_xlsx_bytes_from_sheets(sheets)
        parsed = validate_and_parse_xlsx_bytes(xlsx_bytes, "PerSideBorders.xlsx")
        self.assertEqual(parsed.get("status"), "success", parsed.get("message"))
        cs = parsed["sheets"][0]["cell_styles"]

        # B4 must ONLY have bottom border (not full box)
        self.assertTrue(cs["B4"].get("bb"))
        self.assertFalse(cs["B4"].get("bt", False))
        self.assertFalse(cs["B4"].get("br", False))
        self.assertFalse(cs["B4"].get("bl", False))
        self.assertFalse(cs["B4"].get("border", False))

        # D5 must ONLY have left border
        self.assertTrue(cs["D5"].get("bl"))
        self.assertFalse(cs["D5"].get("br", False))
        self.assertFalse(cs["D5"].get("border", False))

        # B12 must ONLY have top border
        self.assertTrue(cs["B12"].get("bt"))
        self.assertFalse(cs["B12"].get("bb", False))
        self.assertFalse(cs["B12"].get("border", False))

        # B5 and C5 have all 4 sides + border=True
        for coord in ("B5", "C5"):
            self.assertTrue(cs[coord].get("border"))
            self.assertTrue(cs[coord].get("bt"))
            self.assertTrue(cs[coord].get("br"))
            self.assertTrue(cs[coord].get("bb"))
            self.assertTrue(cs[coord].get("bl"))
            self.assertEqual(cs[coord].get("bc"), "#000000")

    def test_vba_macro_contains_rich_sync_and_close_flush(self):
        vba = build_excel_vba_macro_source(
            base_url="https://app.glennardtasico.com",
            file_id="file_123",
        )
        self.assertIn("GBP_ColorToHex", vba)
        self.assertIn("GBP_HexToBgr", vba)
        self.assertIn("GBP_BuildCellStyleJson", vba)
        self.assertIn("GBP_BuildAutoFilterJson", vba)
        self.assertIn("GBP_BuildTablesJson", vba)
        self.assertIn("GBP_BuildDataValidationsJson", vba)
        self.assertIn("GBP_ApplyTablesToSheet", vba)
        self.assertIn("GBP_ApplyStylesToSheet", vba)
        self.assertIn("GBP_ApplyAutoFilterToSheet", vba)
        self.assertIn("GBP_ApplyDataValidationsToSheet", vba)
        self.assertIn("gHasPendingLocalPush", vba)
        self.assertIn('""cell_styles"":', vba)
        self.assertIn('""auto_filter"":', vba)
        self.assertIn('""tables"":', vba)
        self.assertIn('""data_validations"":', vba)
        # Per-side border push keys
        self.assertIn('""bt"":true', vba)
        self.assertIn('""br"":true', vba)
        self.assertIn('""bb"":true', vba)
        self.assertIn('""bl"":true', vba)
        # 2-way pull TSV record parsers
        self.assertIn('parts(0) = "STYLE"', vba)
        self.assertIn('parts(0) = "TABLE"', vba)
        self.assertIn('parts(0) = "AUTOFILTER"', vba)
        self.assertIn('parts(0) = "DV"', vba)


if __name__ == "__main__":
    unittest.main()
