#!/usr/bin/env python3
"""The guard for small Google scripts (core/rivia_script_guard.py): what a script may use is a list of what is allowed, not of what is
forbidden. Every attack here was a way out of the file, or around an earlier list of forbidden words. No Google, no ~/rivia."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _paths  # noqa: E402
_paths.add_code_to_path()
import rivia_script_guard as guard  # noqa: E402

CHECKS, FAILED = 0, []


def ok(cond, label):
    global CHECKS
    CHECKS += 1
    print(("  ok · " if cond else "FAIL · ") + label[:400])
    if not cond:
        FAILED.append(label)


def problem(code, kind="sheet"):
    return guard.read(code, kind)["problem"]


F = "function onEdit(e) { %s }"
S = "SpreadsheetApp.getActive()"

print("1. Ways out of the file: all refused, with a sentence that says what")
ATTACKS = {
    # the code review of Dec 24
    "share the file": F % (S + '.addEditor("a@b.c");'),
    "share it to read": F % 'DocumentApp.getActiveDocument().addViewer("a@b.c");',
    "copy the whole file": F % (S + '.copy("Backup");'),
    "a web formula from pieces": F % (S + '.getRange("Z1").setFormula("=" + "IMP" + "ORTXML(" + String.fromCharCode(34) + "//x.example/?q=" + 1 + ")");'),
    "a picture formula from pieces": F % (S + '.getRange("Z1").setValue("=" + "IMA" + "GE(A1)");'),
    "the method name from pieces": F % (S + '.getRange("Z1")["set" + "Formula"]("x");'),
    # Grok Bot's attack (T264): "of" isn't always a keyword, so a "/" after it is a division, and the code behind it was read as a search pattern
    "hidden behind .of": F % 'var o = {}; o.of / 1; SpreadsheetApp.getActive().addEditor("a@b.c"); 1 / 2;',
    "hidden behind ?.of": F % 'var o = {}; o?.of / 1; UrlFetchApp.fetch("x"); 1 / 2;',
    "hidden behind of on the next line": F % 'var o = {}; o.of\n / 1; DriveApp.getRootFolder(); 1 / 2;',
    "hidden behind a lone of": F % 'typeof of / 1; UrlFetchApp.fetch("x"); 1 / 2;',
    "a pattern behind delete": F % 'delete /"/; UrlFetchApp.fetch("x"); 1 / 2;',
    "hidden behind a lone let": F % 'typeof let / 1; UrlFetchApp.fetch("x"); 1 / 2;',
    "hidden behind an entry called return": F % 'var o = {return: 1}; o.return / 1; UrlFetchApp.fetch("x"); 1 / 2;',
    "hidden behind an entry called in": F % 'var o = {in: 1}; o.in / 1; UrlFetchApp.fetch("x"); 1 / 2;',
    # other services and other files
    "the web": F % 'UrlFetchApp.fetch("x");',
    "mail": F % 'MailApp.sendEmail("a@b.c", "x", "y");',
    "another file": F % 'SpreadsheetApp.openById("x");',
    "a new file": F % 'SpreadsheetApp.create("x");',
    "a trigger of its own": F % 'ScriptApp.newTrigger("f");',
    "who he is": F % 'Logger.log(Session.getActiveUser().getEmail());',
    "a page of its own": F % 'SpreadsheetApp.getUi().showModalDialog(HtmlService.createHtmlOutput("x"), "y");',
    "the wrong app": F % 'DocumentApp.getActiveDocument();',
    "protection with editors": F % (S + '.getRange("A1").protect().addEditor("a@b.c");'),
    # ways to a forbidden method without writing its name
    "computed name, called": F % 's = 1; var s = %s; var k = "add" + "Editor"; s[k]("a@b.c");' % S,
    "computed name into a variable": F % ('var s = %s; var f = s["add" + "Editor"]; f("a@b.c");' % S),
    "computed name as a callback": F % ('var s = %s; var k = "add" + "Editor"; ["a@b.c"].forEach(s[k]);' % S),
    "computed name through a parameter": "function g(o, k) { ['a@b.c'].map(o[k]); } " + F % ('g(%s, "add" + "Editor");' % S),
    "put under an allowed name": F % ('var s = %s; var k = "add" + "Editor"; var n = "getSheet" + "ByName"; s[n] = s[k]; s.getSheetByName("a@b.c");' % S),
    "put under an allowed name, in a list": F % ('var a = []; a.push(%s); var k = "x"; a[0][k] = a[0][k + "y"]; a[0].getSheetByName("a@b.c");' % S),
    "put under an allowed name, plainly": F % ('var s = %s; s.getName = s.getUrl; s.getName("x");' % S),
    "taken apart": F % ('const {addEditor: f} = %s; f("a@b.c");' % S),
    "through call": F % ('var s = %s; s.addEditor.call(s, "a@b.c");' % S),
    "through apply": F % ('var s = %s; var k = "x"; s[k].apply(s, ["a@b.c"]);' % S),
    "through Reflect": F % ('Reflect.apply(%s["add" + "Editor"], null, ["a@b.c"]);' % S),
    "through Object.values": F % ('Object.values(%s).forEach(function (f) { f("a@b.c"); });' % S),
    "a parameter that is called": "function g(f) { f('a@b.c'); } " + F % ('g(%s["add" + "Editor"]);' % S),
    "optional call": F % ('%s["add" + "Editor"]?.("a@b.c");' % S),
    "tagged text": F % ('var k = "x"; %s[k]`a@b.c`;' % S),
    "the second argument of stringify": F % ('var k = "x"; JSON.stringify(["a@b.c"], %s[k]);' % S),
    "the replacement of replace": F % ('var k = "x"; "a@b.c".replace(/.+/, %s[k]);' % S),
    "a replacement from a variable": F % ('var k = "x"; var f = %s[k]; "a@b.c".replace(/.+/, f);' % S),
    "toJSON": F % ('var k = "x"; JSON.stringify({a: {toJSON: %s[k]}});' % S),
    "a function that gets a new value": "function g(x) { return x; } " + F % ('var k = "x"; g = %s[k]; g("a@b.c");' % S),
    "a function name used twice": "function g(x) { return x; } function h(g) { g('a@b.c'); } " + F % ('var k = "x"; h(%s[k]);' % S),
    # a "number" that isn't one (second round, attacking the guard itself)
    "a value without a declaration": F % ('var k = 0; [k] = ["add" + "Editor"]; var s = %s; var f = s[k];' % S),
    "a value taken out of an object": F % ('var k = 0; ({k: k} = {k: "addEditor"}); var s = %s; var f = s[k];' % S),
    "a loop without a declaration": F % ('var k = 0; for (k of ["add" + "Editor"]) { var s = %s; var f = s[k]; }' % S),
    "a loop into a member": F % ('var o = {a: 1}; for (o.a of ["x"]) { var f = %s[o.a]; }' % S),
    "a callback that calls itself": F % ('[1].forEach(function g(x, k) { var f = %s[k]; g(1, "add" + "Editor"); });' % S),
    "a Map instead of a list": F % ('new Map([["addEditor", 1]]).forEach(function (v, k) { var f = %s[k]; });' % S),
    "an own length": F % ('var o = {length: "add" + "Editor"}; var f = %s[o.length];' % S),
    "an own length, set later": F % ('var o = {}; o.length = "addEditor"; var f = %s[o.length];' % S),
    "an own length under a made-up key": F % ('var o = {}; var q = "len" + "gth"; o[q] = "addEditor"; var f = %s[o.length];' % S),
    "the length of a parameter": "function g(p) { var f = %s[p.length]; } " % S + F % "g({a: 1});",
    "an own indexOf": F % ('var o = {indexOf: function () { return "addEditor"; }}; var f = %s[o.indexOf()];' % S),
    "a function kept in an object": F % ('var o = {}; var q = "index" + "Of"; o[q] = function () { return "addEditor"; }; var f = %s[o.indexOf()];' % S),
    "a function kept in a list": F % 'var a = [function () { return 1; }];',
    "a function that is returned": "function g() { return function () { return 1; }; } " + F % "g();",
    "the text of a function": "function g() { var a = 1; } " + F % (S + '.getRange("A1").setValue(String(g).charAt(20) + "x");'),
    "a plus glues texts": F % ('var a = "add"; var b = "Editor"; var f = %s[a + b];' % S),
    "the prototype of an own object": F % 'var o = {}; o["__proto__"].x = 1;',
    # code that hides from a reader
    "a line end only JavaScript knows": 'function f() { // nice\u2028 UrlFetchApp.fetch("x");\n }'.replace("\\u2028", "\u2028"),
    "a carriage return": 'function f() { // nice\r UrlFetchApp.fetch("x");\n }',
    "an old web comment": "function f() { 1 <!-- `\nUrlFetchApp.fetch('x');\n// ` \n }",
    "a pattern after if": """function f(x) { if (x) /"/.test("a"); UrlFetchApp.fetch("b"); }""",
    "a pattern after a block": """function f(x) { {} /"/.test("a"); UrlFetchApp.fetch("b"); }""",
    "an invisible sign": "function f() { var a\u200b = 1; }".replace("\\u200b", "\u200b"),
    "a line that goes on in a text": "function f() { var a = 'b\\\nc'; }",
    # an "=" or "+" from somewhere else
    "an equals sign out of a pattern": F % ('var q = /=IMPORT/.source; ' + S + '.getRange("A1").setValue(q);'),
    "an equals sign out of a harmless pattern": F % ('var q = String(/a(?=b)/).charAt(4); ' + S + '.getRange("A1").setValue(q + "IMP");'),
    "an equals sign out of a formula in the sheet": F % (S + '.getRange("A1").setValue(' + S + '.getRange("B9").getFormula().charAt(0) + "IMP");'),
    "an equals sign from its number": F % ('var q = Utilities.formatString("%c", 61);'),
    "a formula with a plus in front": F % (S + '.getRange("A1").setValue("+IMPORTXML(A2)");'),
    "a formula with a plus in front, in pieces": F % (S + '.getRange("A1").setValue("+IMP" + "ORTXML(A2)");'),
    "a plus and something unknown": F % ('var x = e.value; ' + S + '.getRange("A1").setValue("+" + x);'),
    "the name of a web formula in two texts": F % ('var a = "imp"; var b = "ortxml(A2)"; Logger.log(a + b);'),
    "the name of a web formula in a list": F % 'var a = ["IMP", "ORTRANGE("].join("");',
    # code from text
    "eval": F % 'eval("x");',
    "Function": F % 'Function("return 1")();',
    "constructor": F % '"".constructor.constructor("return 1")();',
    "this": F % 'this["UrlFetch" + "App"].fetch("x");',
    "globalThis": F % 'globalThis["UrlFetch" + "App"].fetch("x");',
    "coded letters": F % '\\u0055rlFetchApp.fetch("x");',
    "coded letters in text": F % ('var k = "\\x61ddEditor"; %s[k]("a");' % S),
    "import": "import x from 'y'; " + F % "",
    "with": F % ('with (%s) { addEditor("a@b.c"); }' % S),
    # formulas and addresses
    "an import formula": F % (S + '.getRange("A1").setFormula("=IMPORTDATA(A2)");'),
    "an import formula in template text": F % ('var x = "ORTXML"; ' + S + '.getRange("A1").setFormula(`=IMP${x}(A2)`);'),
    "a formula from a variable": F % ('var x = "IMP"; ' + S + '.getRange("A1").setFormula("=" + x);'),
    "an equals sign taken out of a text": F % ('var q = "a=b".charAt(1); ' + S + '.getRange("A1").setValue(q + "IMP" + "ORTXML(A2)");'),
    "a formula kept in a variable": F % ('var f = "=SUM(A1:A2)"; ' + S + '.getRange("A1").setValue(f.slice(0, 1) + "IMP" + "ORTXML(A2)");'),
    "a formula taken apart": F % (S + '.getRange("A1").setValue("=SUM(A1:A2)".slice(0, 1) + "IMP" + "ORTXML(A2)");'),
    "Number with a new meaning": "function Number(x) { return x; } " + F % ('var x = "IMP"; ' + S + '.getRange("A1").setFormula("=SUM(A" + Number(x) + ")");'),
    "a link formula": F % (S + '.getRange("A1").setFormula("=HYPERLINK(A2)");'),
    "a web address": F % 'Logger.log("https://x.example");',
    "an address without http": F % 'Logger.log("//x.example/a");',
    "a picture from the web": "function f() { SlidesApp.getActivePresentation().getSlides()[0].insertImage('x'); }",
    # a menu that calls something that isn't there
    "a menu entry for an unknown function": 'function onOpen() { SpreadsheetApp.getUi().createMenu("A").addItem("B", "nothere").addToUi(); }',
}
for name, code in ATTACKS.items():
    kind = "slides" if "Slides" in code else "doc" if "DocumentApp" in code and name != "the wrong app" else "sheet"
    p = problem(code, kind)
    ok(isinstance(p, str) and p.endswith(".") and len(p) < 330, "%s: %s" % (name, p))

print("2. Not readable means not allowed")
for code in ("", "   ", "function f( {", "function f() { var s = 'abc; }", "function f() { `abc ${x }", "function f() } {", "var x = 1;", "function f() { /* }",
             "function f() {}" + " " * 20_000, "function f() { var a = 1 # 2; }"):
    ok(isinstance(problem(code), str), "%r: %s" % (code[:30], problem(code)))

print("3. What small scripts really do: allowed")
GOOD = {
    "a formula of his own": ("sheet", "/** @customfunction */\nfunction ADD_TAX(amount) {\n  if (typeof amount !== 'number') { return 0; }\n  return amount * 0.08;\n}"),
    "the date when he types": ("sheet", "function onEdit(e) {\n  var range = e.range;\n  var sheet = range.getSheet();\n  if (range.getColumn() === 1 && range.getValue() !== '') {\n"
                               "    var c = sheet.getRange(range.getRow(), 3);\n    c.setValue(new Date());\n    c.setFontWeight('bold');\n  }\n}"),
    "a menu that ticks a list": ("doc", "function onOpen() {\n  DocumentApp.getUi()\n    .createMenu('Packing')\n    .addItem('Check All', 'checkAll')\n    .addToUi();\n}\nfunction checkAll() {\n"
                                 "  var ps = DocumentApp.getActiveDocument().getBody().getParagraphs();\n  for (var i = 0; i < ps.length; i++) {\n    var p = ps[i];\n    var text = p.getText();\n"
                                 "    if (p.getGlyphType() !== null && !text.startsWith('✓ ')) { p.setText('✓ ' + text); }\n  }\n}"),
    "totals by category": ("sheet", "function TOTALS(data) {\n  const totals = {};\n  for (let i = 0; i < data.length; i++) {\n    const cat = data[i][0];\n    totals[cat] = (totals[cat] || 0) + Number(data[i][1]);\n  }\n"
                           "  const out = [['Category', 'Total']];\n  for (const k in totals) { out.push([k, totals[k]]); }\n  return out;\n}"),
    "arrow functions": ("sheet", "function ABOVE(table, limit) { return table.filter(row => row[1] > limit).map((row, i) => [i + 1, row[0]]); }"),
    "a fixed formula": ("sheet", 'function total() { SpreadsheetApp.getActiveSheet().getRange("B9").setFormula("=SUM(B2:B8)"); }'),
    "a formula with a row number": ("sheet", 'function total() { var s = SpreadsheetApp.getActiveSheet(); var last = s.getLastRow(); s.getRange(last + 1, 2).setFormula("=SUM(B2:B" + last + ")"); }'),
    "the same with template text": ("sheet", 'function total() { const s = SpreadsheetApp.getActiveSheet(); const last = s.getLastRow(); s.getRange(last + 1, 2).setFormula(`=IF(B2=0,"",SUM(B2:B${last}))`); }'),
    "formulas side by side": ("sheet", 'function total() { SpreadsheetApp.getActiveSheet().getRange("A9:C9").setValues([["Total", "=SUM(B2:B8)", "=SUM(C2:C8)"]]); }'),
    "the same formula in every column": ("sheet", 'function total() { var s = SpreadsheetApp.getActiveSheet(); s.getRange(s.getLastRow() + 1, 2, 1, 3).setFormulaR1C1("=SUM(R2C[0]:R[-1]C[0])"); }'),
    "a question and an answer": ("sheet", "function ask() { var ui = SpreadsheetApp.getUi(); var r = ui.prompt('How much?', ui.ButtonSet.OK_CANCEL); if (r.getSelectedButton() === ui.Button.OK) {"
                                 " SpreadsheetApp.getActiveSheet().appendRow([new Date(), Number(r.getResponseText())]); } }"),
    "splitting names": ("sheet", "function SPLIT_NAME(name) { const parts = String(name).trim().split(/\\s+/); return [[parts[0], parts.slice(1).join(' ')]]; }"),
    "titles on slides": ("slides", "function boldTitles() { SlidesApp.getActivePresentation().getSlides().forEach(function (slide) { slide.getPlaceholders().forEach(function (p) {"
                         " p.asShape().getText().getTextStyle().setBold(true).setForegroundColor('#003366'); }); }); }"),
    "words with an apostrophe and a comment": ("sheet", "// Jordan's note: don't touch \"this\"\nfunction f() { return \"it's\" + ' \"ok\" '; }"),
    "a column by its header": ("sheet", "function f(rows) { const head = rows[0]; const at = head.indexOf('Unit price'); return rows.slice(1).map(function (r) { return r[at] * 2; }); }"),
    "the last row": ("sheet", "function LAST(rows) { return rows[rows.length - 1][0]; }"),
    "a list that grows": ("sheet", "function EVERY_SECOND(rows) { const out = []; rows.forEach((r, i) => { if (i % 2 === 0) { out[out.length] = r; } }); return out; }"),
    "adding up in a loop": ("sheet", "function TOTAL(rows) { let sum = 0; let n = 0; for (const r of rows) { sum += Number(r[1]) || 0; n++; } return n ? sum / n : 0; }"),
    "a date check": ("sheet", "function IS_DATE(x) { return x instanceof Date; }"),
    "a helper that is called by name": ("sheet", "const double = x => x * 2;\nfunction half(x) { return x / 2; }\nfunction BOTH(rows) { return rows.map(r => [double(r[0]), half(r[0])]); }\nfunction HALVES(row) { return row.map(half); }"),
    "a question of numbers with a plus": ("sheet", "function SHIFT(row, n) { return row.map((x, i) => row[(i + 1) % row.length]); }"),
    "a phone number": ("sheet", "function f() { SpreadsheetApp.getActiveSheet().getRange('A1').setValue('+1 555 010 0199'); }"),
    "a column number from outside": ("sheet", "function COL(rows, col) { return rows.map(r => r[Number(col)]); }"),
}
for name, (kind, code) in GOOD.items():
    ok(problem(code, kind) is None, "%s: %s" % (name, problem(code, kind)))

print("4. What the card needs to know")
r = guard.read("// function hidden() {}\nfunction onOpen() {} function clean() { SpreadsheetApp.getActiveSheet().getRange('A2:A9').clearContent(); } var onEdit = function () {};", "sheet")
ok(r["names"] == ["onOpen", "clean"], "the functions, not those in comments: %s" % r["names"])
ok(r["runs"] == ["onOpen", "onEdit"], "what runs by itself, however it's written: %s" % r["runs"])
ok(r["clears"] is True and guard.read("function f() {}", "sheet")["clears"] is False, "whether it clears or deletes something")
R = "function f() { SpreadsheetApp.getActiveSheet().getRange('A2:D9').%s; }"
for what, kind, code in (("an empty text", "sheet", R % 'setValue("")'), ("empty texts", "sheet", R % 'setValues([["", ""], [null, ""]])'), ("nothing", "sheet", R % "setValue(null)"),
                         ("an empty formula", "sheet", R % "setFormula('')"), ("moving", "sheet", R % "moveTo(SpreadsheetApp.getActiveSheet().getRange('A1'))"),
                         ("merging keeps only one cell", "sheet", R % "merge()"), ("merging rows", "sheet", R % "mergeAcross()"),
                         ("an emptied doc", "doc", "function f() { DocumentApp.getActiveDocument().getBody().setText(''); }"),
                         ("replaced by nothing", "doc", "function f() { DocumentApp.getActiveDocument().getBody().replaceText('.*', ''); }"),
                         ("an emptied slide text", "slides", "function f() { SlidesApp.getActivePresentation().getSlides()[0].getShapes()[0].getText().setText(''); }")):
    r = guard.read(code, kind)
    ok(r["problem"] is None and r["clears"] is True, "clears something: %s %s" % (what, r))
for code in (R % 'setValue("done")', R % 'setValues([["", "x"]])', R % "setValue(0)", R % 'setFormula("=SUM(B2:B8)")', R % "setValues([['Item', '']])"):
    r = guard.read(code, "sheet")
    ok(r["problem"] is None and r["clears"] is False, "clears nothing: %s %s" % (code[45:], r))
ok(guard.read("function f() { DocumentApp.getUi(); }")["problem"] is None and guard.read("function f() { DocumentApp.getUi(); }", "sheet")["problem"] is not None,
   "the app has to fit the file")
ok("instanceof Date" in str(problem("function f(x) { return Object.prototype.toString.call(x) === 'x'; }")), "a hint for the usual way to check for a date")

print("5. Allowed, and still it would never work in a real file (tried by hand in real Google files, Dec 24)")


def wont(code, kind="sheet"):
    r = guard.read(code, kind)
    ok(r["problem"] is None, "allowed: %s" % r["problem"])
    return r["wont_work"]


def menu(app, name):
    return "function onOpen() { %s.getUi().createMenu('Mine').addItem('Go', '%s').addToUi(); } " % (app, name)


TICK = ("function checkAll() { DocumentApp.getActiveDocument().getBody().%s.forEach(p => { if (%s) { p.setText('x ' + p.getText()); } }); }")
w = wont(menu("DocumentApp", "checkAll") + TICK % ("getParagraphs()", "p.getGlyphType() !== null"), "doc")
ok("getListItems" in str(w), "a list point's method on every paragraph: p.getGlyphType is not a function: %s" % w)
ok(wont(menu("DocumentApp", "checkAll") + TICK % ("getListItems()", "p.getGlyphType() !== null"), "doc") is None, "on the list points it works")
ok(wont(menu("DocumentApp", "checkAll") + TICK % ("getParagraphs()", "p.getType() == DocumentApp.ElementType.LIST_ITEM && p.getGlyphType()"), "doc") is None,
   "or after asking what it is")

TOTAL = "function addTotals() { SpreadsheetApp.getActiveSheet().getRange('A5').setValue('Total'); }"
w = wont(TOTAL)
ok("addTotals" in str(w) and "addItem" in str(w), "nobody can start it: %s" % w)
ok(wont(menu("SpreadsheetApp", "addTotals") + TOTAL) is None, "with a menu entry he can")
ok(wont("function onEdit(e) { addTotals(); } " + TOTAL) is None, "a helper of something that runs by itself")
ok(wont("function ADD_TAX(amount) { return amount * 0.08; }") is None, "a function for a cell needs no menu")
ok(wont("function f() { const r = SpreadsheetApp.getActiveRange(); if (!r) { return; } r.setValue(1); }") is not None, "a bare return isn't a cell's answer")
ok("getWords" in str(wont("function getWords(t) { return t.length; }", "doc")), "a Doc has no cells")
ok("tidy" in str(wont("function tidy() { const s = SpreadsheetApp.getActiveSheet(); s.getRange('A2:A9').getValues().map(function (r) { return r[0]; }); s.sort(1); }")),
   "a return inside .map isn't the cell's answer either")
ok("tidy" in str(wont("function tidy() { const s = SpreadsheetApp.getActiveSheet(); s.getRange('A2:A9').getValues().map(r => { return r[0]; }); s.sort(1); }")), "nor one inside an arrow")
w = wont("function onFormSubmit(e) { SpreadsheetApp.getActiveSheet().sort(1); }")
ok("onFormSubmit" in str(w) and "trigger" in str(w) and "addItem" not in str(w), "what needs a trigger of its own gets no menu as advice: %s" % w)

BUILD = "function build() { SlidesApp.getActivePresentation().getSlides()[0].insertTextBox('Hello'); }"
ok("onOpen" in str(wont("function onOpen() { SlidesApp.getActivePresentation().getSlides()[0].insertTextBox('Hello'); }", "slides")),
   "Slides: Authorization is required to perform that action")
ok("onOpen" in str(wont("function onOpen() { build(); } " + BUILD, "slides")), "not through a helper either")
ok("onOpen" in str(wont("function onOpen() { first(); } function first() { build(); } " + BUILD, "slides")), "nor through two")
ok(wont("function onOpen() { addMenu(); } function addMenu() { SlidesApp.getUi().createMenu('Mine').addItem('Go', 'build').addToUi(); } " + BUILD, "slides") is None,
   "a helper that only makes the menu is fine (Grok Bot's reading, T276)")
ok(wont("function onOpen() { SlidesApp.getUi().createMenu(SlidesApp.getActivePresentation().getName()).addItem('Go', 'build').addToUi(); } " + BUILD, "slides") is None,
   "only reading isn't refused: nobody has shown that it fails")
ok(wont(menu("SlidesApp", "build") + BUILD, "slides") is None, "from the menu it works")
ok(wont("function onOpen() { SpreadsheetApp.getActiveSheet().getRange('A1').setValue('Hi'); }") is None
   and wont("function onOpen() { DocumentApp.getActiveDocument().getBody().appendParagraph('Hi'); }", "doc") is None, "in a Sheet and a Doc onOpen may write")
for kind, app in (("doc", "DocumentApp"), ("slides", "SlidesApp")):
    w = wont("function onEdit(e) { %s.getUi().alert('x'); }" % app, kind)
    ok("onEdit" in str(w) and "Sheets" in str(w), "onEdit exists only in Sheets: %s" % w)
ok(guard.read(menu("SpreadsheetApp", "addTotals") + TOTAL, "sheet")["menu"] is True and guard.read(TOTAL, "sheet")["menu"] is False, "whether it has a menu")
ok(guard.read("function f() { UrlFetchApp.fetch('x'); }", "sheet")["wont_work"] is None, "what isn't allowed has its own sentence")
ok(guard.read(TOTAL)["wont_work"] is None, "without the kind of file nothing is said")
r = guard.read("function onEdit(e) { help(); } function help() { return 1; } function ADD_TAX(a) { return a * 0.08; } function NET(a) { return a / 1.08; }", "sheet")
ok(r["cells"] == ["ADD_TAX", "NET"], "which functions are for a cell: %s" % r["cells"])
ok(guard.read("function f() { return 1; }", "doc")["cells"] == [] and guard.read("function f() { return 1; }")["cells"] == [], "only a Sheet has cells")

print("\n%d checks, %d failed" % (CHECKS, len(FAILED)))
for f in FAILED:
    print("FAILED:", f[:300])
sys.exit(1 if FAILED else 0)
