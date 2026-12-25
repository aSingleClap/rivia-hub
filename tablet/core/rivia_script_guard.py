# rivia_script_guard.py (core): what a small Google script inside one of Rivia's files may do (T254, Dec 24 2026).
#
# A list of what is allowed, not of what is forbidden: a review got past the forbidden words twice within minutes (sharing the file, a web
# formula glued together from pieces). So the code is really read (words, texts, brackets), and every word in it has to be known:
#   - only the app of its own file, plain JavaScript helpers and names the code defines itself; no this, eval, classes, async
#   - every .method() stands on a list; sharing, copying the file, web pictures, other files and services simply aren't on it
#   - functions never travel: they are defined under a name, called by it, or written right into forEach, map and the like. No x[y](), no
#     function in a variable of unknown origin, a parameter, a list or an object; no text that turns into code
#   - x[key]: the key is provably a number, or x is a plain {} of the script itself. So no method can be picked by a made-up name
#   - an "=" in a text is a formula, stands complete right inside setFormula/setValue(s), and fetches nothing from the web
# What stays possible: code that computes the letters of a web formula out of other letters, or copies a cell in which such a formula already
# stands as text. A model doesn't write that by accident, he has to tap the card first, and Google Sheets itself asks before such a formula
# may reach the web.
# The reader itself was compared with node's own JavaScript parser (T264): wherever both can read a program, they have to see the same words.
# Google's own locks stay on top: the one permission for that single file and the closed list of web addresses (rivia_google_scripts.py).
# Anything the reader doesn't understand is refused, with a sentence that says how to write it. Pure functions: no files, no network.
from __future__ import annotations

import re

MAX_CODE_CHARS = 20_000
TRIGGERS = ("onOpen", "onEdit", "onSelectionChange")       # functions Google runs by itself
APPS = {"sheet": "SpreadsheetApp", "doc": "DocumentApp", "slides": "SlidesApp"}


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# ---------- what is allowed ----------

_KEYWORDS = _words("var let const function return if else for while do break continue switch case default new typeof instanceof in of try catch "
                   "finally throw")
_LITERALS = _words("null true false undefined NaN Infinity")
_CALLABLE = _words("String Number Boolean parseInt parseFloat isNaN isFinite Array Date")
_NEWABLE = _words("Date Array Error RegExp")
_GLOBALS = _CALLABLE | _NEWABLE | _words("Math JSON Object Logger console Utilities")
_NOT_A_NAME = _words("eval Function Reflect Proxy Symbol Promise WebAssembly globalThis window self global arguments constructor prototype "
                     "Session Jdbc Browser MimeType Drive Gmail Calendar Docs Sheets Slides Tasks People AdminDirectory exports module require")

_JS_METHODS = _words("""
 charAt indexOf lastIndexOf includes startsWith endsWith slice substring substr split trim trimStart trimEnd toLowerCase toUpperCase padStart
 padEnd repeat replace replaceAll match search concat localeCompare toString toFixed toPrecision toLocaleString toLocaleDateString
 toLocaleTimeString toISOString toDateString test exec
 push pop shift unshift splice join reverse sort map filter forEach reduce reduceRight some every find findIndex findLast findLastIndex fill flat
 flatMap keys values entries from isArray of
 getTime getDate getDay getMonth getFullYear getHours getMinutes getSeconds setDate setMonth setFullYear setHours setMinutes setSeconds now parse
 getTimezoneOffset
 abs ceil floor round max min pow sqrt random trunc sign log log10 log2 exp sin cos tan atan atan2 hypot
 isInteger isFinite isNaN parseFloat parseInt stringify info warn error formatDate sleep
 getUi createMenu addItem addSeparator addSubMenu addToUi alert prompt getResponseText getSelectedButton""")
_METHODS = {
    "sheet": _words("""
 getActive getActiveSpreadsheet getActiveSheet getActiveRange getActiveCell getCurrentCell getSheets getSheetByName getSheetName getName setName
 insertSheet deleteSheet setActiveSheet moveActiveSheet renameActiveSheet getSpreadsheetTimeZone getSpreadsheetLocale toast flush getRange
 getRangeByName getDataRange getLastRow getLastColumn getMaxRows getMaxColumns getIndex getSheetId activate activateAsCurrentCell setActiveRange
 setActiveSelection appendRow insertRowAfter insertRowBefore insertRowsAfter insertRowsBefore insertRows insertColumnAfter insertColumnBefore
 insertColumnsAfter insertColumnsBefore insertColumns deleteRow deleteRows deleteColumn deleteColumns autoResizeColumn autoResizeColumns
 autoResizeRows setColumnWidth setColumnWidths setRowHeight setRowHeights getColumnWidth getRowHeight setFrozenRows setFrozenColumns getFrozenRows
 getFrozenColumns hideRow hideRows showRows unhideRow hideColumn hideColumns showColumns unhideColumn isRowHiddenByUser isColumnHiddenByUser
 hideSheet showSheet isSheetHidden setTabColor clear clearContent clearContents clearFormat clearFormats clearNote clearNotes clearDataValidations
 copyTo moveTo getValue getValues setValue setValues getDisplayValue getDisplayValues
 setFormula setFormulas setFormulaR1C1 setFormulasR1C1 getA1Notation getR1C1Notation getRow getColumn getRowIndex getNumRows getNumColumns
 getHeight getWidth getCell getSheet getNextDataCell getDataRegion offset isBlank isPartOfMerge getMergedRanges merge mergeAcross mergeVertically
 breakApart setBackground setBackgrounds getBackground getBackgrounds setFontColor setFontColors getFontColor getFontColors setFontWeight
 setFontWeights getFontWeight getFontWeights setFontStyle setFontStyles getFontStyle setFontLine setFontLines getFontLine setFontSize setFontSizes
 getFontSize setFontFamily getFontFamily setHorizontalAlignment setHorizontalAlignments setVerticalAlignment setVerticalAlignments setWrap setWraps
 setWrapStrategy setNumberFormat setNumberFormats getNumberFormat getNumberFormats setBorder setNote setNotes getNote getNotes insertCheckboxes
 removeCheckboxes check uncheck isChecked randomize removeDuplicates trimWhitespace autoFill splitTextToColumns insertCells deleteCells
 setTextRotation createTextFinder findNext findPrevious findAll replaceAllWith replaceWith matchCase matchEntireCell matchFormulaText
 newDataValidation setDataValidation getDataValidation requireValueInList requireValueInRange requireCheckbox requireDate requireDateAfter
 requireDateBefore requireDateBetween requireNumberBetween requireNumberEqualTo requireNumberGreaterThan requireNumberGreaterThanOrEqualTo
 requireNumberLessThan requireNumberLessThanOrEqualTo requireTextContains requireTextDoesNotContain requireTextEqualTo setAllowInvalid setHelpText
 build newConditionalFormatRule getConditionalFormatRules setConditionalFormatRules whenCellEmpty whenCellNotEmpty whenTextContains
 whenTextDoesNotContain whenTextEqualTo whenTextStartsWith whenTextEndsWith whenNumberBetween whenNumberEqualTo whenNumberGreaterThan
 whenNumberGreaterThanOrEqualTo whenNumberLessThan whenNumberLessThanOrEqualTo whenFormulaSatisfied setBold setItalic setStrikethrough
 setUnderline setRanges"""),
    "doc": _words("""
 getActiveDocument getBody getHeader getFooter addHeader addFooter getName getCursor getSelection setCursor setSelection newPosition newRange
 getRangeElements getElement isPartial getStartOffset getEndOffsetInclusive getOffset getSurroundingText getSurroundingTextOffset getText setText
 editAsText findText replaceText appendText insertText deleteText getTextAttributeIndices appendParagraph insertParagraph appendListItem
 insertListItem appendTable insertTable appendHorizontalRule insertHorizontalRule appendPageBreak insertPageBreak getParagraphs getListItems getTables
 getNumChildren getChild getChildIndex removeChild removeFromParent getParent getNextSibling getPreviousSibling isAtDocumentEnd getType asParagraph
 asListItem asText asTable asTableRow asTableCell asBody copy merge clear setHeading getHeading setAlignment getAlignment setBold isBold setItalic
 isItalic setUnderline isUnderline setStrikethrough isStrikethrough setFontSize getFontSize setFontFamily getFontFamily setForegroundColor
 getForegroundColor setBackgroundColor getBackgroundColor setAttributes getAttributes setSpacingBefore setSpacingAfter setLineSpacing setIndentStart
 setIndentEnd setIndentFirstLine getIndentStart setGlyphType getGlyphType setNestingLevel getNestingLevel setListId getListId setChecked isChecked
 getNumRows getRow getCell getNumCells appendTableRow insertTableRow appendTableCell insertTableCell removeRow removeCell setBorderColor
 setBorderWidth setColumnWidth setMinimumHeight setPaddingBottom setPaddingTop setPaddingLeft setPaddingRight setVerticalAlignment
 getTimeZone setMarginTop setMarginBottom setMarginLeft setMarginRight"""),
    "slides": _words("""
 getActivePresentation getSlides getName getSelection getCurrentPage asSlide appendSlide insertSlide getShapes getPlaceholders getPlaceholder
 getPlaceholderType getPageElements getPageElementType getPageElementRange getTextRange getText asString asRenderedString setText appendText
 insertText clear replaceAllText find getRuns getParagraphs getTextStyle getParagraphStyle setParagraphAlignment setBold isBold setItalic isItalic
 setUnderline isUnderline setStrikethrough setFontSize getFontSize setFontFamily getFontFamily setForegroundColor setBackgroundColor
 getListStyle applyListPreset removeFromList getFill setSolidFill setTransparent getBackground getBorder setWeight setDashStyle insertTextBox
 insertShape insertTable insertLine getShapeType asShape asTable asPageElement setLeft setTop setWidth setHeight getLeft getTop getWidth getHeight
 setRotation getRotation bringToFront sendToBack bringForward sendBackward setContentAlignment getContentAlignment getTables getCell getRow getColumn
 getRowIndex getColumnIndex getNumRows getNumColumns getNumCells appendRow insertRow appendColumn insertColumn remove duplicate move setSkipped
 isSkipped getNotesPage getSpeakerNotesShape getLayout getLayoutName getPageWidth getPageHeight getObjectId getStartIndex getEndIndex isEmpty
 getTitle setTitle getDescription setDescription"""),
}
# Read without calling them: what Google hands to onEdit, sizes, and the names of its value lists (BorderStyle.SOLID; constants are all capitals).
_PROPERTIES = _words("length size range value oldValue source rowStart rowEnd columnStart columnEnd selection authMode changeType index message name "
                     "Button ButtonSet BorderStyle WrapStrategy Direction CopyPasteType AutoFillSeries BandingTheme SheetType "
                     "ParagraphHeading HorizontalAlignment VerticalAlignment GlyphType ElementType Attribute PositionedLayout "
                     "PredefinedLayout ShapeType PlaceholderType ParagraphAlignment ContentAlignment PageElementType SelectionType ListPreset DashStyle")
_CONSTANT_RE = re.compile(r"[A-Z][A-Z0-9_]*\Z")
_LENGTHS = _words("length size")
_OWN_KEY_NO = _words("toJSON toString valueOf then constructor prototype __proto__ __defineGetter__ __defineSetter__ call apply bind")

# Lists and texts: only their .length is certainly a number.
_LIST_METHODS = _words("getValues getDisplayValues getBackgrounds getFontColors getFontWeights getNumberFormats getNotes split slice map filter concat "
                       "flat flatMap keys values entries from of getSheets getParagraphs getListItems getTables getSlides getShapes getPlaceholders "
                       "getPageElements getRuns getRangeElements findAll getMergedRanges trim toLowerCase toUpperCase substring substr replace "
                       "replaceAll padStart padEnd repeat join toFixed getDisplayValue getA1Notation getName getResponseText")

_CLEARS_RE = re.compile(r"(?:clear|delete|remove)[A-Z]?|(?:clear|remove)\Z")
_ALSO_CLEARS = _words("moveTo merge mergeAcross mergeVertically")      # in a sheet: leaves its old place empty; keeps only one cell
_WRITES = _words("setValue setValues setFormula setFormulas setFormulaR1C1 setFormulasR1C1 setText setNote setNotes replaceText replaceAllText "
                 "replaceAllWith replaceWith")
_LIST_POINT_METHODS = _words("getGlyphType setGlyphType getNestingLevel setNestingLevel getListId setListId")       # a paragraph hasn't got them
_KNOWS_LIST_POINTS = _words("getListItems asListItem LIST_ITEM appendListItem insertListItem addListItem copyListItem")
_NEEDS_A_TRIGGER = _words("onFormSubmit onChange onInstall doGet doPost")
_CHANGES_SLIDES_RE = re.compile(r"(?:set|insert|append|remove|delete|clear|duplicate|move|replace|group|ungroup|scale|align|bring|send)[A-Z]|(?:set|insert|append|remove|clear|duplicate|move|group|ungroup)\Z")
_FORMULA_METHODS = _words("setFormula setFormulas setFormulaR1C1 setFormulasR1C1 setValue setValues appendRow whenFormulaSatisfied")
_NUMBER_METHODS = _words("indexOf lastIndexOf findIndex findLastIndex search getRow getColumn getLastRow getLastColumn getNumRows getNumColumns getMaxRows "
                         "getMaxColumns getHeight getWidth getRowIndex getColumnIndex getFrozenRows getFrozenColumns getIndex getTime getDate getDay "
                         "getMonth getFullYear getHours getMinutes getSeconds now getNumChildren getChildIndex getNumCells getNestingLevel getOffset")
# Methods that call what they are given, and at which place it stands. (Second value: which parameter of it is a number.)
_CALLS_BACK = {**{m: (0, 1) for m in ("forEach", "map", "filter", "some", "every", "find", "findIndex", "findLast", "findLastIndex", "flatMap")},
               "reduce": (0, 2), "reduceRight": (0, 2), "sort": (0, None), "from": (1, 1), "replace": (1, None), "replaceAll": (1, None)}

_WEB_FORMULA_RE = re.compile(r"(?:IMPORT[A-Z]*|IMAGE|HYPERLINK|WEBSERVICE|GOOGLEFINANCE|ENCODEURL)\s*\(", re.IGNORECASE)
# The same names over the borders between the texts of a script ("IMP" and "ORTXML(").
_WEB_FORMULA_IN_PIECES_RE = re.compile(r"(?i:IMPORT(?:XML|HTML|DATA|FEED|RANGE)|HYPERLINK)\s*\(|IMAGE\(")
_WEB_ADDRESS_RE = re.compile(r"//|\bwww\.|\bhttps?\b", re.IGNORECASE)

# ---------- reading ----------

_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_NUMBER_RE = re.compile(r"(?:0[xXoObB][0-9a-fA-F_]+|\d[\d_]*(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)n?")
_SIGNS = ("...", "===", "!==", "**=", "&&=", "||=", "??=", ">>>", "=>", "==", "!=", "<=", ">=", "&&", "||", "??", "?.", "++", "--", "+=", "-=", "*=", "/=",
          "%=", "&=", "|=", "^=", "<<", ">>", "**", *"{}()[];,<>+-*/%&|^!~?:=.")
_ASSIGN = frozenset({"=", "+=", "-=", "*=", "/=", "%=", "**=", "&&=", "||=", "??=", "&=", "|=", "^="})
_OPENS, _CLOSES = {"(": ")", "[": "]", "{": "}"}, {")", "]", "}"}
_SOMETIMES_KEYWORDS = _words("of let yield await delete void")      # a name in one place, a keyword in another; or never allowed, but a keyword
# Signs that change what a reader sees: other line ends (code after them would hide in a comment), zero-width and direction marks.
_HIDDEN_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\xad؜᠎​-‏ -‮⁠-⁯﻿￹-￻]")


class _No(Exception):
    """The one sentence why not."""


class _Tok:
    __slots__ = ("kind", "text", "nl", "pair", "after_dot")

    def __init__(self, kind: str, text: str, nl: bool, after_dot: bool = False):
        self.kind, self.text, self.nl, self.pair, self.after_dot = kind, text, nl, -1, after_dot

    def __eq__(self, sign):              # t == "(": this sign, never a text or name that looks like it
        return self.kind == "sign" and self.text == sign

    __hash__ = None


def _unescape(src: str, i: int) -> tuple[str, int]:
    """What the backslash at src[i] stands for, and where it goes on."""
    c = src[i + 1] if i + 1 < len(src) else ""
    if c in ("u", "x") or c.isdigit() or c in ("", "\n", "\r"):
        raise _No("Script code may not write letters as \\u or \\x codes; use the letter itself.")
    return {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}.get(c, c), i + 2


def _tokenize(src: str) -> list[_Tok]:
    """The code as words, numbers, texts, search patterns and signs. `a${b}c` becomes ("a" + (b) + "c"), so that one rule fits both."""
    out: list[_Tok] = []
    open_signs: list[int] = []
    templates: list[int] = []            # how many brackets were open where a ${ began
    i, n, nl = 0, len(src), False

    def add(kind: str, text: str) -> None:
        nonlocal nl
        t = _Tok(kind, text, nl, bool(out) and out[-1].kind == "sign" and out[-1].text in (".", "?."))
        nl = False
        if kind == "sign" and text in _OPENS:
            open_signs.append(len(out))
        elif kind == "sign" and text in _CLOSES:
            if not open_signs or _OPENS[out[open_signs[-1]].text] != text:
                raise _No("The code can't be read: a %s has no opening bracket." % text)
            k = open_signs.pop()
            t.pair, out[k].pair = k, len(out)
        out.append(t)

    def template(i: int) -> int:
        """Reads the text of a `...` from i up to its end or the next ${."""
        text = []
        while i < n:
            if src[i] == "\\":
                c, i = _unescape(src, i)
                text.append(c)
            elif src[i] == "`":
                add("text", "".join(text))
                add("sign", ")")
                return i + 1
            elif src.startswith("${", i):
                add("text", "".join(text))
                add("sign", "+")
                add("sign", "(")
                templates.append(len(open_signs))
                return i + 2
            else:
                text.append(src[i])
                i += 1
        raise _No("The code can't be read: a `text` isn't closed.")

    while i < n:
        ch = src[i]
        if ch in " \t":
            i += 1
        elif ch in "\n\r":
            nl = True
            i += 1
        elif src.startswith("//", i):
            while i < n and src[i] not in "\n\r":
                i += 1
        elif src.startswith("/*", i):
            end = src.find("*/", i + 2)
            if end < 0:
                raise _No("The code can't be read: a comment isn't closed.")
            nl = nl or "\n" in src[i:end]
            i = end + 2
        elif ch in "'\"":
            text, i = [], i + 1
            while True:
                if i >= n or src[i] in "\n\r":
                    raise _No("The code can't be read: a text isn't closed.")
                if src[i] == ch:
                    break
                if src[i] == "\\":
                    c, i = _unescape(src, i)
                    text.append(c)
                else:
                    text.append(src[i])
                    i += 1
            add("text", "".join(text))
            i += 1
        elif ch == "`":
            if out and _ends_operand(out[-1]):
                raise _No("Script code may not put a `text` right behind a name; write a plain call with ( ).")
            add("sign", "(")
            i = template(i + 1)
        elif ch == "}" and templates and len(open_signs) == templates[-1]:
            templates.pop()
            add("sign", ")")
            add("sign", "+")
            i = template(i + 1)
        elif ch.isdigit() or ch == "." and src[i + 1:i + 2].isdigit():
            m = _NUMBER_RE.match(src, i)
            add("number", m.group(0))
            i = m.end()
            if i < n and (_IDENT_RE.match(src, i) or src[i].isdigit()):
                raise _No("The code can't be read near %r." % src[max(0, i - 8):i + 8])
        elif _IDENT_RE.match(src, i):
            m = _IDENT_RE.match(src, i)
            add("name", m.group(0))
            i = m.end()
        elif ch == "/" and _pattern_may_start(out):
            start, i, in_class = i, i + 1, False                # (what it may contain is looked at in check)
            while i < n and src[i] not in "\n\r" and (src[i] != "/" or in_class):
                if src[i] == "\\":
                    if src[i + 1:i + 2] in ("u", "x"):
                        raise _No("Script code may not write letters as \\u or \\x codes; use the letter itself.")
                    i += 1
                elif src[i] == "[":
                    in_class = True
                elif src[i] == "]":
                    in_class = False
                i += 1
            if i >= n or src[i] != "/":
                raise _No("The code can't be read: a search pattern isn't closed.")
            i += 1
            while i < n and src[i].isalpha():
                i += 1
            add("pattern", src[start:i])
        else:
            sign = next((s for s in _SIGNS if src.startswith(s, i)), None)
            if sign is None:
                raise _No("The code can't be read: %r doesn't belong there." % ch)
            if sign == "?." and src[i + 2:i + 3].isdigit():
                sign = "?"
            add("sign", sign)
            i += len(sign)
    if templates or open_signs:
        raise _No("The code can't be read: a bracket isn't closed.")
    return out


def _ends_operand(t: _Tok) -> bool:
    # x.return and x.of are values like any other: after a dot no word is a keyword.
    return t.kind in ("number", "text", "pattern") or t.kind == "name" and (t.after_dot or t.text not in _KEYWORDS) or t.kind == "sign" and t.text in _CLOSES


def _pattern_may_start(out: list[_Tok]) -> bool:
    """Is a "/" here a search pattern or a division? Only the clear cases count, or a text could hide code."""
    if not out:
        return True
    t = out[-1]
    if (t.kind == "sign" and t.text in ("++", "--", "}") or t == ")" and t.pair > 0 and out[t.pair - 1].text in ("if", "while", "for", "switch", "catch", "with")
            or t.kind == "name" and (t.text in _SOMETIMES_KEYWORDS or t.after_dot and t.text in _KEYWORDS)):      # x.return / 2: nobody needs it
        raise _No("The code can't be read for certain at a /; put the search pattern into a variable first.")
    return not _ends_operand(t)


# ---------- the rules ----------

class _Code:
    def __init__(self, src: str, kind: str | None):
        self.t = _tokenize(src)
        self.kind = kind
        apps = {APPS[kind]} if kind else set(APPS.values())
        self.globals = _GLOBALS | apps
        self.methods = _JS_METHODS.union(*(_METHODS[k] for k in ([kind] if kind else APPS)))
        self.functions: set[str] = set()          # defined in the code, and never anything else
        self.top: list[str] = []
        self.values: dict[str, list] = {}         # variable or parameter -> what it gets: (from, to) in the code, True: a number, None: unknown
        self.keys: set[str] = set()               # of {...} in the code
        self.key_at: set[int] = set()
        self.declared_at: set[int] = set()
        self.pattern_at: set[int] = set()         # [a, b] in a declaration
        self.literals: set[int] = set()           # where functions without a declaration of their own start ...
        self.placed: set[int] = set()             # ... and which of them stand where they may
        self.handed: set[int] = set()             # function names given to forEach and the like
        self.clears = False

    # -- small helpers --
    def is_sign(self, i: int, *signs: str) -> bool:
        return 0 <= i < len(self.t) and self.t[i].kind == "sign" and self.t[i].text in signs

    def name(self, i: int) -> str:
        return self.t[i].text if 0 <= i < len(self.t) and self.t[i].kind == "name" else ""

    def is_member(self, i: int) -> bool:
        return self.is_sign(i - 1, ".", "?.")

    def is_function(self, a: int, b: int) -> bool:
        """[a, b) is a function written right there."""
        if self.name(a) == "function":
            return True
        return self.is_sign(a, "(") and self.is_sign(self.t[a].pair + 1, "=>") or bool(self.name(a)) and self.is_sign(a + 1, "=>")

    def split(self, a: int, b: int, *signs: str) -> list[tuple[int, int]]:
        parts, start, i = [], a, a
        while i < b:
            t = self.t[i]
            if t.kind == "sign" and t.text in signs and (t.text not in "+-" or i > a and _ends_operand(self.t[i - 1])):
                parts.append((start, i))
                start = i + 1
            i = t.pair + 1 if t.kind == "sign" and t.text in _OPENS else i + 1
        return parts + [(start, b)]

    def arguments(self, i: int) -> list[tuple[int, int]]:
        """Of the call whose ( is at i."""
        return [p for p in self.split(i + 1, self.t[i].pair, ",") if p[0] < p[1]]

    def expression_end(self, a: int) -> int:
        i = a
        while i < len(self.t):
            t = self.t[i]
            if t.kind == "sign" and (t.text in _CLOSES or t.text in (",", ";")):
                return i
            if i > a and t.nl and _ends_operand(self.t[i - 1]) and (t.kind != "sign" or t.text == "{"):
                return i                                     # a new line starts a new statement
            if self.name(i) in ("of", "in") and i == a:
                return i
            i = t.pair + 1 if t.kind == "sign" and t.text in _OPENS else i + 1
        return i

    # -- 1. what the code defines --
    def is_object(self, i: int) -> bool:
        """The { at i opens a value like {a: 1}, not a block."""
        p = self.t[i - 1] if i else None
        if p is None:
            return False
        if p.kind == "name":
            return p.text in ("return", "in", "of", "typeof", "case")
        if p == ":":
            j = i - 2
            while j >= 0 and not self.is_sign(j, "{", "}", ";", ",", "?"):
                if self.name(j) in ("case", "default"):
                    return False
                j -= 1
            return True
        return p.kind == "sign" and p.text not in (")", "]", "}", "{", ";", "=>", "++", "--")

    def define(self, name: str, what) -> None:
        if name in self.globals or name in _KEYWORDS or name in _LITERALS or name in _NOT_A_NAME or name.startswith("__") or re.search(r"(?:App|Service)\Z", name):
            raise _No("Script code may not use %s as a name of its own; choose another name." % name)
        self.values.setdefault(name, []).append(what)

    def parameters(self, a: int, b: int, number_at: int | None = None) -> None:
        for k, (x, y) in enumerate(p for p in self.split(a, b, ",") if p[0] < p[1]):
            if self.is_sign(x, "..."):
                x += 1
            if self.is_sign(x, "["):
                self.pattern(x)
            elif self.name(x):
                self.define(self.name(x), True if k == number_at and y == x + 1 else None)
            else:
                raise _No("Script code may not take things apart with {...} in brackets; use a plain name and item.name.")

    def pattern(self, i: int) -> None:
        """const [a, b] = ..."""
        self.pattern_at.add(i)
        for x, y in self.split(i + 1, self.t[i].pair, ","):
            if x < y:
                x += self.is_sign(x, "...")
                if not self.name(x):
                    raise _No("Script code may only use plain names in [a, b] = ...")
                self.define(self.name(x), None)

    def definitions(self) -> None:
        depth = 0
        for i, t in enumerate(self.t):
            if t.kind == "sign":
                depth += (t.text in _OPENS) - (t.text in _CLOSES)
                if t == "{" and self.is_object(i):
                    self.object_keys(i)
                if t == "=>":
                    self.arrow(i)
                continue
            if t.kind != "name" or self.is_member(i):
                continue
            if t.text == "function":
                if self.is_sign(i + 1, "*"):
                    raise _No("Script code may not use function*.")
                named = bool(self.name(i + 1))
                if named:
                    self.functions.add(self.name(i + 1))
                    self.define(self.name(i + 1), None)
                if not (named and self.starts_statement(i)):
                    self.literals.add(i)
                elif depth == 0:
                    self.top.append(self.name(i + 1))
                p = i + 1 + named
                if not self.is_sign(p, "("):
                    raise _No("The code can't be read near function %s." % self.name(i + 1))
                # With a name it could call itself, with anything in the place of the running number.
                self.parameters(p + 1, self.t[p].pair, None if named else self.number_parameter(i))
            elif t.text in ("var", "let", "const"):
                self.variables(i + 1)
            elif t.text == "catch" and self.is_sign(i + 1, "("):
                self.parameters(i + 2, self.t[i + 1].pair)
        # NAME = ..., NAME += ..., NAME++, for (NAME of ...)
        for i, t in enumerate(self.t):
            if self.is_sign(i + 1, "=") and (t == "}" or t == "]" and t.pair not in self.pattern_at and not (t.pair and _ends_operand(self.t[t.pair - 1]))):
                raise _No("Script code may set several names at once only in a declaration, like const [a, b] = row.")
            if t.kind == "name" and t.text == "for" and not self.is_member(i) and self.is_sign(i + 1, "("):
                self.loop(i + 1)
            if t.kind != "name" or t.text not in self.values or self.is_member(i) or i in self.key_at:
                continue
            nxt = self.t[i + 1] if i + 1 < len(self.t) else None
            if nxt is not None and nxt.kind == "sign" and nxt.text in _ASSIGN and i not in self.declared_at:
                self.values[t.text].append((i + 2, self.expression_end(i + 2)) if nxt.text in ("=", "+=", "||=", "&&=", "??=") else True)
            elif self.is_sign(i + 1, "++", "--") or self.is_sign(i - 1, "++", "--"):
                self.values[t.text].append(True)
        for f in list(self.functions):
            if len(self.values[f]) > 1:
                raise _No("Script code may use the name %s only once, for the function." % f)

    def starts_statement(self, i: int) -> bool:
        p = self.t[i - 1] if i else None
        if p is None or p.kind == "sign" and p.text in (";", "}", ")"):
            return True
        return p == "{" and not self.is_object(i - 1) or self.t[i].nl and _ends_operand(p)

    def loop(self, o: int) -> None:
        end = self.t[o].pair
        if len(self.split(o + 1, end, ";")) > 1 or self.name(o + 1) in ("var", "let", "const"):
            return
        if self.name(o + 1) not in self.values or self.name(o + 2) not in ("of", "in"):
            raise _No("Script code has to write a loop like for (const row of rows).")
        self.values[self.name(o + 1)].append(None)

    def variables(self, i: int) -> None:
        while True:
            if self.is_sign(i, "["):
                self.pattern(i)
                i = self.t[i].pair + 1
                if not self.is_sign(i, "="):
                    return                              # for (const [a, b] of ...)
                i = self.expression_end(i + 1)
            elif self.name(i):
                name = self.name(i)
                self.declared_at.add(i)
                if self.is_sign(i + 1, "="):
                    end = self.expression_end(i + 2)
                    if self.is_function(i + 2, end):
                        self.placed.add(i + 2)
                        self.functions.add(name)
                        self.define(name, None)
                    else:
                        self.define(name, (i + 2, end))
                    i = end
                elif self.name(i + 1) in ("of", "in"):
                    self.define(name, None)
                    return
                else:
                    self.define(name, "nothing yet")
                    i += 1
            else:
                raise _No("Script code may not take things apart with {...} = ...; use a plain name and item.name.")
            if not self.is_sign(i, ","):
                return
            i += 1

    def arrow(self, i: int) -> None:
        if self.is_sign(i - 1, ")"):
            a = self.t[i - 1].pair
            self.literals.add(a)
            self.parameters(a + 1, i - 1, self.number_parameter(a))
        elif self.name(i - 1):
            self.literals.add(i - 1)
            self.define(self.name(i - 1), None)

    def number_parameter(self, i: int) -> int | None:
        """The function at i is handed to forEach, map ...: which of its parameters is the running number."""
        if self.is_sign(i - 1, "(") and self.is_member(i - 2) and self.name(i - 2) in _CALLS_BACK:
            place, number = _CALLS_BACK[self.name(i - 2)]
            return number if place == 0 else None
        return None

    def object_keys(self, i: int) -> None:
        for x, y in self.split(i + 1, self.t[i].pair, ","):
            if x >= y:
                continue
            if self.is_sign(x, "..."):
                raise _No("Script code may not spread {...} into another one; name the entries.")
            if y == x + 1 and self.name(x):
                self.keys.add(self.name(x))              # {total}: also a name that is used
            elif self.t[x].kind in ("name", "text", "number") and self.is_sign(x + 1, ":"):
                self.keys.add(self.t[x].text)
                self.key_at.add(x)
            else:
                raise _No("Script code may only use plain entries like {name: value}.")
        bad = self.keys & (_OWN_KEY_NO | _LENGTHS | self.methods)
        if bad:
            raise _No("Script code may not use an entry named %s; choose another name." % sorted(bad)[0])

    # -- 2. which variables are numbers, which are lists, which are plain {} --
    def kinds(self) -> None:
        known = {n: [x for x in v if x != "nothing yet"] for n, v in self.values.items() if None not in v}
        self.numbers = {n for n, v in known.items() if v}
        self.lists = {n for n, v in known.items() if v and True not in v}
        while True:
            numbers = {n for n in self.numbers if all(x is True or self.is_number(*x) for x in known[n])}
            lists = {n for n in self.lists if all(self.is_list(*x) for x in known[n])}
            if (numbers, lists) == (self.numbers, self.lists):
                break
            self.numbers, self.lists = numbers, lists
        self.objects = {n for n, v in known.items() if v and True not in v and all(self.is_sign(x[0], "{") and self.t[x[0]].pair == x[1] - 1 for x in v)}

    def signs(self, a: int, b: int) -> set[str]:
        """The signs of [a, b) that stand in no inner bracket."""
        out, i = set(), a
        while i < b:
            t = self.t[i]
            if t.kind == "sign":
                out.add(t.text)
            i = t.pair + 1 if t.kind == "sign" and t.text in _OPENS else i + 1
        return out

    def is_number(self, a: int, b: int, depth: int = 0) -> bool:
        """Whatever JavaScript makes of [a, b), it is a number. Only "+" can glue texts; - * / % and | always give a number."""
        if a >= b or depth > 40:
            return False
        signs = self.signs(a, b)
        if signs & ({",", "=>", ";", "!", "<", ">", "<=", ">=", "==", "!=", "===", "!=="} | _ASSIGN):
            return False
        if "?" in signs:
            q = self.split(a, b, "?")
            c = self.split(q[1][0], b, ":")
            return len(q) == 2 and len(c) == 2 and all(self.is_number(x, y, depth + 1) for x, y in c)
        parts = self.split(a, b, "||", "&&", "??")
        if len(parts) > 1:
            return all(self.is_number(x, y, depth + 1) for x, y in parts)
        if signs & {"|", "&", "^", "<<", ">>", ">>>"}:
            return True
        parts = self.split(a, b, "+", "-")
        got = self.is_number_term(*parts[0], depth + 1)
        for (_x, sign), (x, y) in zip(parts, parts[1:]):
            got = True if self.is_sign(sign, "-") else got and self.is_number_term(x, y, depth + 1)
        return got

    def is_number_term(self, a: int, b: int, depth: int) -> bool:
        if a >= b:
            return False
        if self.signs(a, b) & {"*", "/", "%", "**"} or self.is_sign(a, "+", "-", "~", "++", "--") or self.is_sign(b - 1, "++", "--"):
            return True
        if b == a + 1:
            return self.t[a].kind == "number" or self.name(a) in self.numbers
        last = self.t[b - 1]
        if last.kind == "name":
            return last.text == "length" and self.is_member(b - 1) and self.is_list(a, b - 2)
        if last == ")":
            o = last.pair
            if o == a:
                return self.is_number(a + 1, b - 1, depth + 1)
            if not self.is_chain(a, b):
                return False
            if self.is_member(o - 1):
                return self.name(o - 1) in _NUMBER_METHODS or self.name(o - 3) == "Math" and o - 3 == a
            return o - 1 == a and self.name(a) in ("Number", "parseInt", "parseFloat")
        return False

    def is_list(self, a: int, b: int) -> bool:
        """[a, b) is certainly a list or a text."""
        if a >= b:
            return False
        if b == a + 1:
            return self.t[a].kind == "text" or self.name(a) in self.lists
        if self.is_sign(a, "[", "(") and self.t[a].pair == b - 1:
            return self.is_sign(a, "[") or self.is_list(a + 1, b - 1)
        parts = self.split(a, b, "+")
        if len(parts) > 1:
            return any(y == x + 1 and self.t[x].kind == "text" for x, y in parts)
        if not (self.is_sign(b - 1, ")") and self.is_chain(a, b)):
            return False
        o = self.t[b - 1].pair
        if self.is_member(o - 1):
            return self.name(o - 1) in _LIST_METHODS
        return self.name(o - 1) in ("String", "Array") and o - 1 == a + (self.name(a) == "new")

    def is_chain(self, a: int, b: int) -> bool:
        """[a, b) is one value with .names, (calls) and [indexes] behind it, nothing else."""
        i = a + 1 if self.t[a].kind != "sign" else self.t[a].pair + 1 if self.t[a].text in ("(", "[") else -1
        if self.name(a) == "new":
            i = a + 2
        while 0 < i < b:
            if self.is_sign(i, ".", "?.") and self.name(i + 1):
                i += 2
            elif self.is_sign(i, "(", "["):
                i = self.t[i].pair + 1
            else:
                return False
        return i == b

    # -- 3. every word, call and key --
    def check(self) -> None:
        for i, t in enumerate(self.t):
            if t.kind == "name" and i not in self.key_at:
                self.member(i) if self.is_member(i) else self.word(i)
            elif t == "(":
                self.call(i)
            elif t == "[" and i and (_ends_operand(self.t[i - 1]) or self.is_sign(i - 1, "?.")) and not self.is_sign(i - 1, "}"):
                self.index(i)
            elif t.kind == "text":
                self.text(i)
            elif t.kind == "pattern":
                if _WEB_ADDRESS_RE.search(t.text[1:]):
                    raise _No("Script code may not contain web addresses, because scripts here can't reach the web.")
                if "=" in t.text:
                    raise _No('Script code may not use "=" in a search pattern.')
        if self.literals - self.placed:
            raise _No("A function has to be defined under its name, or be written right into forEach, map, filter and the like.")
        if self.kind != "doc" and _WEB_FORMULA_IN_PIECES_RE.search("".join(t.text for t in self.t if t.kind == "text")):
            raise _No("Script code may not put together formulas that fetch something, because scripts here can't reach the web.")

    def word(self, i: int) -> None:
        w = self.t[i].text
        if w in self.functions and not (self.is_sign(i + 1, "(") or i in self.handed or i in self.declared_at or self.name(i - 1) == "function"):
            raise _No("The function %s can only be called, like %s(x), or be given to forEach, map, filter and the like." % (w, w))
        if w in _KEYWORDS or w in _LITERALS or w in self.values:
            return
        if w not in self.globals:
            raise _No("Script code may not use %s: scripts here know only %s, plain JavaScript and the names they define themselves."
                      % (w, " or ".join(sorted(self.globals & set(APPS.values())))))
        if self.is_sign(i + 1, *_ASSIGN) or self.is_sign(i + 1, "++", "--"):
            raise _No("Script code may not change %s." % w)

    def member(self, i: int) -> None:
        w = self.t[i].text
        base = self.name(i - 2)
        of_own_object = base in self.objects and not self.is_member(i - 2)
        if self.is_sign(i + 1, "("):
            if w not in self.methods:
                raise _No("Script code may not use .%s(): it isn't one of the things a script may do inside its own file%s."
                          % (w, "; write your own helpers as plain functions" if w in self.keys else ""))
            if base == "Object" and not (w in ("keys", "values", "entries") and self.only_own_object(i + 1)):
                raise _No("Script code may use only Object.keys, .values and .entries, with a {...} of its own.")
            self.clears = self.clears or bool(_CLEARS_RE.match(w)) or w in _ALSO_CLEARS and self.kind != "doc" or w in _WRITES and self.writes_nothing(i + 1)
            return
        if w == "prototype":
            raise _No("Script code may not use .prototype. To see whether something is a date, write x instanceof Date.")
        if w in _OWN_KEY_NO:
            raise _No("Script code may not use .%s." % w)
        if w in self.methods and not of_own_object:
            raise _No("Script code has to call .%s() right there; it can't be kept for later." % w)
        if self.is_sign(i + 1, *_ASSIGN) or self.is_sign(i + 1, "++", "--"):
            if w in _LENGTHS or not (of_own_object or w in self.keys):
                raise _No("Script code may set .%s only on a {...} of its own." % w)
            return
        if not (of_own_object or w in self.keys or w in _PROPERTIES or _CONSTANT_RE.match(w)):
            raise _No("Script code may not use .%s: it isn't one of the things a script may do inside its own file." % w)

    def writes_nothing(self, i: int) -> bool:
        """setValue(""), setValues([["", null]]), replaceText("x", ""): the call whose ( is at i empties what is there."""
        args = self.arguments(i)
        if not args:
            return False
        what = self.t[slice(*args[-1])]
        return all(t.kind == "text" and not t.text or t.kind == "name" and t.text in ("null", "undefined") or t.kind == "sign" and t.text in "[]()," for t in what)

    def only_own_object(self, i: int) -> bool:
        a = self.arguments(i)
        return len(a) == 1 and a[0][1] == a[0][0] + 1 and self.name(a[0][0]) in self.objects

    def call(self, i: int) -> None:
        if not i:
            return
        p = self.t[i - 1]
        if p == "?." or p.kind in ("text", "number", "pattern") or p.kind == "sign" and p.text in _CLOSES:
            raise _No("Script code may only call things by their name, like total(x) or sheet.getRange(1, 1).")
        if p.kind != "name":
            return                                       # brackets around a value
        w = p.text
        if self.is_member(i - 1):
            self.handed_over(i, w)
            return
        if w in _KEYWORDS or self.name(i - 2) == "function":
            return
        if self.name(i - 2) == "new":
            if w not in _NEWABLE:
                raise _No("Script code may not use new %s()." % w)
            return
        if w not in self.functions and w not in _CALLABLE:
            raise _No("Script code may only call functions it defines itself; %s isn't one." % w)

    def handed_over(self, i: int, method: str) -> None:
        """Whatever a method calls later has to be a function anyone can read."""
        args = self.arguments(i)
        if method == "addItem":
            if len(args) != 2 or self.t[args[1][0]].kind != "text" or args[1][1] != args[1][0] + 1 or self.t[args[1][0]].text not in self.top:
                raise _No('A menu entry needs the name of a function in this script, like .addItem("Sort", "sortRows").')
        if method == "stringify" and len(args) > 1 and self.name(args[1][0]) != "null":
            raise _No("Script code may use JSON.stringify only with the value, null and the indent.")
        if method not in _CALLS_BACK:
            return
        place = _CALLS_BACK[method][0]
        if len(args) <= place:
            return
        a, b = args[place]
        if self.is_function(a, b):
            self.placed.add(a)
            return
        if b == a + 1 and (self.name(a) in self.functions or self.name(a) in ("String", "Number", "Boolean")):
            self.handed.add(a)
            return
        if method == "sort" and (self.t[a].kind == "number" or self.is_sign(a, "{") or self.is_sign(a, "[") and self.is_sign(a + 1, "{")):
            return                                       # range.sort(2), range.sort({column: 2, ascending: true})
        if method in ("replace", "replaceAll"):
            first = self.split(a, b, "+")[0]
            if first[1] == first[0] + 1 and self.t[first[0]].kind == "text" or self.name(a) in ("String", "Number") and self.is_sign(a + 1, "("):
                return
            raise _No("In .%s(a, b) the new text has to be written right there or stand in String(...)." % method)
        raise _No("What .%s() should do has to be written right there or be a function of this script." % method)

    def index(self, i: int) -> None:
        a, b = i + 1, self.t[i].pair
        if self.is_number(a, b):
            return
        k = self.t[a].text if b == a + 1 and self.t[a].kind == "text" else None
        if k in _OWN_KEY_NO or k in _LENGTHS:
            raise _No("Script code may not use an entry named %s; choose another name." % k)
        if self.name(i - 1) in self.objects and not self.is_member(i - 1) or k is not None and (not _IDENT_RE.fullmatch(k) or k in self.keys):
            return
        raise _No("In x[...] the script has to be sure that it's a number: write x[Number(...)], or use a {...} of its own.")

    # -- 4. texts: no addresses, and an "=" only in a whole formula --
    def text(self, i: int) -> None:
        s = self.t[i].text
        if _WEB_ADDRESS_RE.search(s):
            raise _No("Script code may not contain web addresses, because scripts here can't reach the web.")
        if _WEB_FORMULA_RE.search(s):
            raise _No("Script code may not use %s, because scripts here can't reach the web." % _WEB_FORMULA_RE.search(s).group(0).rstrip("( ").upper())
        if "=" in s and i not in self.key_at:
            self.formula(i)
        elif s.lstrip().startswith("+") and self.kind != "doc" and (re.match(r"\s*\+\s*[A-Za-z(]", s) or self.is_sign(i + 1, "+")):
            # "+SUM(1,2)" is a formula for Google Sheets too.
            raise _No("""A formula starts with "=", not with "+". For a text that starts with a plus, write "'+" + x.""")

    def formula(self, i: int) -> None:
        say = 'An "=" in a text is only for a whole formula right inside setFormula("=SUM(B2:B8)") or setValue(s); numbers in it are fine, other pieces not%s.'
        a = b = i
        while True:
            # the value this text belongs to, from separator to separator
            while a > 0 and not self.is_sign(a - 1, "(", "[", "{", ",", ";", "?", ":", "=", "=>", *_ASSIGN) and self.name(a - 1) not in _KEYWORDS:
                a = self.t[a - 1].pair if self.is_sign(a - 1, *_CLOSES) else a - 1
            while b + 1 < len(self.t) and not self.is_sign(b + 1, ")", "]", "}", ",", ";", "?", ":"):
                b = self.t[b + 1].pair if self.is_sign(b + 1, *_OPENS) else b + 1
            grouped = self.is_sign(a - 1, "(") and not (a >= 2 and _ends_operand(self.t[a - 2])) and self.is_sign(b + 1, ")")
            if not grouped:
                break
            a, b = a - 1, b + 1
            if b == self.t[a].pair and not (self.is_sign(b + 1, "+") or self.is_sign(a - 1, "+")) and self.is_sign(b + 1, ")", "]", ",", "?", ":"):
                break
        joined = self.joined(a, b + 1)
        if joined is None or not joined.lstrip().startswith("="):
            raise _No(say % "")
        if _WEB_FORMULA_RE.search(joined) or _WEB_ADDRESS_RE.search(joined):
            raise _No("Script code may not use formulas that fetch something, because scripts here can't reach the web.")
        # outwards through [..], choices and brackets to the call it is for
        k = a - 1
        while k >= 0:
            if self.is_sign(k, *_CLOSES):
                k = self.t[k].pair - 1
            elif self.is_sign(k, "(") and k and _ends_operand(self.t[k - 1]):
                break
            elif self.is_sign(k, "{", ";"):
                raise _No(say % "")
            else:
                k -= 1
        if k < 0 or not self.is_member(k - 1) or self.name(k - 1) not in _FORMULA_METHODS:
            raise _No(say % "")

    def joined(self, a: int, b: int, depth: int = 0) -> str | None:
        """The text of "=SUM(B2:B" + last + ")" with 0 for every number; None when another piece is in it."""
        if depth > 40:
            return None
        if self.is_sign(a, "(") and self.t[a].pair == b - 1:
            return self.joined(a + 1, b - 1, depth + 1)
        parts = self.split(a, b, "+")
        if len(parts) > 1:
            got = [self.joined(x, y, depth + 1) for x, y in parts]
            return None if None in got else "".join(got)
        if b == a + 1 and self.t[a].kind == "text":
            return self.t[a].text
        return "0" if self.is_number(a, b) else None

    # -- 5. allowed, and still it would never work: what real Google files answered on Dec 24 --
    def names_outside(self, a: int, b: int) -> set[str]:
        """The names in [a, b) that aren't behind a dot."""
        return {self.name(i) for i in range(a, b) if self.name(i) and not self.is_member(i)}

    def answers(self, a: int, b: int) -> bool:
        """The function with this body gives a value back itself, as one for a cell does; not only something written inside .map()."""
        i = a
        while i < b:
            if self.name(i) == "function" and not self.is_member(i):
                o = i + 1 + bool(self.name(i + 1))
                i = self.t[self.t[o].pair + 1].pair
            elif self.is_sign(i, "=>") and self.is_sign(i + 1, "{"):
                i = self.t[i + 1].pair
            elif self.name(i) == "return" and not self.is_sign(i + 1, ";", "}"):
                return True
            i += 1
        return False

    def changes_slides(self, f: str, bodies: dict, seen: set[str]) -> bool:
        """f, or something it calls, takes the slides and changes them."""
        if f in seen or f not in bodies:
            return False
        seen.add(f)
        a, b = bodies[f]
        members = {self.name(i) for i in range(a, b) if self.is_member(i)}
        if "getActivePresentation" in members and any(_CHANGES_SLIDES_RE.match(m) for m in members):
            return True
        return any(self.changes_slides(g, bodies, seen) for g in self.names_outside(a, b) & self.functions)

    def bodies_and_started(self) -> tuple[dict, set[str]]:
        """{top-level function: where its body is}, and every name that something in the script starts."""
        started = {t.text for t in self.t if t.kind == "text"}          # .addItem("Sort", "sortRows")
        bodies = {}
        for i, t in enumerate(self.t):
            if t.kind == "name" and not self.is_member(i):
                if self.name(i - 1) != "function":
                    started.add(t.text)
                elif t.text in self.top:
                    o = self.t[i + 1].pair + 1
                    bodies[t.text] = (o + 1, self.t[o].pair)
        return bodies, started

    def for_cells(self) -> list[str]:
        """The functions he can use in a cell, like =ADD_TAX(B2)."""
        bodies, started = self.bodies_and_started()
        return [f for f, (a, b) in bodies.items() if f not in started and f not in TRIGGERS and self.answers(a, b)]

    def wont_work(self) -> str | None:
        app = APPS[self.kind]
        file = {"sheet": "Sheet", "doc": "Doc", "slides": "Slides"}[self.kind]
        members = {self.name(i) for i in range(len(self.t)) if self.is_member(i)}
        bodies, started = self.bodies_and_started()
        for f, (a, b) in bodies.items():
            if f in TRIGGERS:
                if f != "onOpen" and self.kind != "sheet":
                    return "Google starts %s only in Sheets, never in a %s. Use a menu entry instead (onOpen with addItem)." % (f, file)
                if self.kind == "slides" and self.changes_slides(f, bodies, set()):
                    return "In Slides onOpen may only make the menu: Google doesn't let it change slides by itself. Put the rest into a function with a menu entry."
                continue
            if f in _NEEDS_A_TRIGGER:
                return "Google doesn't start %s by itself: that takes a trigger of its own, which scripts here can't have. Say so, or find a way with onEdit or a menu." % f
            if f not in started and not (self.kind == "sheet" and self.answers(a, b)):
                return ("Nothing starts %s, so he couldn't use it. Give it a menu entry: function onOpen() { %s.getUi().createMenu(\"...\").addItem(\"...\", \"%s\").addToUi(); }"
                        % (f, app, f))
        of_a_list = sorted(members & _LIST_POINT_METHODS)
        if self.kind == "doc" and of_a_list and not members & _KNOWS_LIST_POINTS:
            return "In a Doc only list points have .%s(): take them from body.getListItems(), not from getParagraphs()." % of_a_list[0]
        return None


# ---------- the one entrance ----------

def read(source, kind: str | None = None) -> dict:
    """{"problem": one plain sentence or None, "names": its top-level functions, "runs": the TRIGGERS in it, "clears": it clears or deletes
    something in the file, "menu": it has a menu, "cells": its functions for a cell, "wont_work": why it would never work although it's allowed (these two only
    with the kind of file)}.
    A trigger counts wherever its name stands, so a card can only say too much."""
    text = source if isinstance(source, str) else ""
    words = set(_IDENT_RE.findall(text))
    out = {"problem": None, "names": [], "runs": [t for t in TRIGGERS if t in words], "clears": False, "menu": "addItem" in words, "cells": [], "wont_work": None}
    try:
        if not text.strip():
            raise _No("Script code must be non-empty JavaScript text.")
        if len(text) > MAX_CODE_CHARS:
            raise _No("Script code is too long; the limit is 20,000 characters.")
        if _HIDDEN_RE.search(text):
            raise _No("Script code contains a hidden or invalid character.")
        if "<!--" in text or "-->" in text:
            raise _No("Script code may not contain <!-- or -->.")
        code = _Code(text, kind)
        code.definitions()
        out["names"] = list(dict.fromkeys(code.top))
        code.kinds()
        code.check()
        out["clears"] = code.clears
        if not code.top:
            raise _No("Script code must define at least one top-level function.")
        if kind in APPS:
            out["wont_work"] = code.wont_work()
            out["cells"] = code.for_cells() if kind == "sheet" else []
    except _No as e:
        out["problem"] = str(e)
    except RecursionError:
        out["problem"] = "The code can't be read: it is nested too deeply."
    return out
