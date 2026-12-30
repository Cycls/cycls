// A blank Word document and Excel workbook, made here for "Make something new"; right to left in Arabic.
import { strToU8, zipSync } from "fflate";

const NS = "http://schemas.openxmlformats.org";
const pack = (parts: Record<string, string>) =>
  zipSync(Object.fromEntries(Object.entries(parts).map(([k, v]) => [k, strToU8(`<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n${v}`)])));
const rels = (type: string, target: string) =>
  `<Relationships xmlns="${NS}/package/2006/relationships"><Relationship Id="rId1" Type="${NS}/officeDocument/2006/relationships/${type}" Target="${target}"/></Relationships>`;
const types = (parts: Record<string, string>) =>
  `<Types xmlns="${NS}/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>` +
  `<Default Extension="xml" ContentType="application/xml"/>` +
  Object.entries(parts).map(([p, c]) => `<Override PartName="${p}" ContentType="application/vnd.openxmlformats-officedocument.${c}+xml"/>`).join("") + `</Types>`;

export const blankDocx = (rtl: boolean) => pack({
  "[Content_Types].xml": types({ "/word/document.xml": "wordprocessingml.document.main" }),
  "_rels/.rels": rels("officeDocument", "word/document.xml"),
  "word/document.xml": `<w:document xmlns:w="${NS}/wordprocessingml/2006/main"><w:body><w:p>${rtl ? "<w:pPr><w:bidi/></w:pPr>" : ""}</w:p>` +
    `<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="708" w:footer="708" w:gutter="0"/>` +
    `${rtl ? "<w:bidi/>" : ""}</w:sectPr></w:body></w:document>`,
});

export const blankXlsx = (rtl: boolean) => pack({
  "[Content_Types].xml": types({ "/xl/workbook.xml": "spreadsheetml.sheet.main", "/xl/worksheets/sheet1.xml": "spreadsheetml.worksheet" }),
  "_rels/.rels": rels("officeDocument", "xl/workbook.xml"),
  "xl/workbook.xml": `<workbook xmlns="${NS}/spreadsheetml/2006/main" xmlns:r="${NS}/officeDocument/2006/relationships">` +
    `<sheets><sheet name="${rtl ? "ورقة1" : "Sheet1"}" sheetId="1" r:id="rId1"/></sheets></workbook>`,
  "xl/_rels/workbook.xml.rels": rels("worksheet", "worksheets/sheet1.xml"),
  "xl/worksheets/sheet1.xml": `<worksheet xmlns="${NS}/spreadsheetml/2006/main"><sheetViews><sheetView ${rtl ? 'rightToLeft="1" ' : ""}workbookViewId="0"/></sheetViews><sheetData/></worksheet>`,
});
