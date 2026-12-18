"""Small, escaped HTML controls shared by the local dashboard."""
import re
from decimal import Decimal
from contextvars import ContextVar
from html import escape
from html.parser import HTMLParser
from base64 import b64encode
from hashlib import sha256
from pathlib import Path

# The ledger-page mark: a page whose ruled lines get shorter, like entries being totalled.
LOGO_DRAWING = '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M7.5 9H16.5M7.5 12.5H14M7.5 16H11"/>'
_LOGO_STROKE = 'fill="none" stroke-width="2" stroke-linecap="round"'
BRANDMARK = (f'<svg class="brandmark" viewBox="0 0 24 24" aria-hidden="true" focusable="false" '
             f'stroke="currentColor" {_LOGO_STROKE}>{LOGO_DRAWING}</svg>')
# The browser tab has no page colour to follow, so the icon carries the light and dark accents itself.
TAB_ICON = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" {_LOGO_STROKE}>'
            '<style>*{stroke:#0c625a}@media (prefers-color-scheme:dark){*{stroke:#4fc7a8}}</style>'
            f'{LOGO_DRAWING}</svg>')


def _dashboard_script(filename):
    source = Path(__file__).with_name(filename).read_bytes()
    integrity = "sha256-" + b64encode(sha256(source).digest()).decode("ascii")
    return source, integrity, f'<script defer src="/{filename}" integrity="{integrity}"></script>'


DASHBOARD_SCRIPTS = {"/" + name: _dashboard_script(name)
                     for name in ("retrieval-progress.js", "month-picker.js", "table-tools.js", "tab-bookmarks.js", "page-swap.js")}
_, PROGRESS_INTEGRITY, PROGRESS_SCRIPT = DASHBOARD_SCRIPTS["/retrieval-progress.js"]
MONTH_PICKER_SCRIPT = DASHBOARD_SCRIPTS["/month-picker.js"][2]
TABLE_TOOLS_SCRIPT = DASHBOARD_SCRIPTS["/table-tools.js"][2]
TAB_BOOKMARKS_SCRIPT = DASHBOARD_SCRIPTS["/tab-bookmarks.js"][2]
PAGE_SWAP_SCRIPT = DASHBOARD_SCRIPTS["/page-swap.js"][2]

form_token = ContextVar("form_token", default="")
form_revision = ContextVar("form_revision", default="")
# Returns (workspace, record stamp) for a form of the open practical workspace: callable(action, record key).
form_stamper = ContextVar("form_stamper", default=None)
# While a fetch runs: the actions that can still be saved. Other practical forms are shown disabled.
form_waiting = ContextVar("form_waiting", default=None)
WAITING_LINE = "Available when the current fetch finishes."
# A rejected submission being shown again: dict(action, fields, message, field).
form_rejected = ContextVar("form_rejected", default=None)


def esc(value):
    return escape("" if value is None else str(value), quote=True)


def section_links(*sections):
    if not sections:
        return ""
    links = ''.join(f'<li><a href="#{esc(anchor)}">{esc(label)}</a></li>' for anchor, label in sections)
    return ('<nav class="section-links" aria-label="On this page">'
            '<span aria-hidden="true">On this page</span><ul>' + links + '</ul></nav>')


def page_destination(href, label):
    return f'<a class="page-destination" href="{esc(href)}">{esc(label)}</a>'


def view_navigation(label, views, current, *, swap=""):
    """Tabs; with swap, page-swap.js replaces that region in place instead of loading the page."""
    target = f' data-swap="{esc(swap)}"' if swap else ""
    links = []
    for key, (href, name) in views.items():
        active = ' aria-current="page"' if key == current else ""
        links.append(f'<a href="{esc(href)}"{active}{target}>{esc(name)}</a>')
    return f'<nav class="view-nav" aria-label="{esc(label)}">' + ''.join(links) + '</nav>'


def table_note(text):
    note = esc(text)
    return (f'<button type="button" class="table-info" data-table-note aria-label="{note}" hidden>'
            '<span aria-hidden="true">i</span></button>'
            f'<noscript><small class="cell-note">{note}</small></noscript>')


_CONTROL = re.compile(r'<(/?)(input|select|option|textarea)\b[^>]*>', re.I)
_DETAILS = re.compile(r'<details\b[^>]*>|</details>|data-rejection')
_UNTYPED = {"hidden", "file", "password", "submit", "button", "reset", "image"}


class _Tag(HTMLParser):
    def __init__(self, raw):
        super().__init__()
        self.attrs = {}
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        self.attrs = self.attrs or dict(attrs)


def _attrs(raw):
    return _Tag(raw).attrs


def _tag(name, attrs):
    return '<' + name + ''.join(f' {key}' if value is None else f' {key}="{esc(value)}"'
                                for key, value in attrs.items()) + '>'


def _controls(inner):
    """Yield (match, closing, tag, attributes) for every form control tag."""
    for found in _CONTROL.finditer(inner):
        closing = bool(found.group(1))
        yield found, closing, found.group(2).lower(), {} if closing else _attrs(found.group(0))


def refill(inner, fields):
    """Put a rejected submission's typed values back into its own controls."""
    def typed(name):
        return name is not None and isinstance(fields.get(name), str)

    out, at, select, skip = [], 0, None, False
    for found, closing, tag, attrs in _controls(inner):
        if not skip:
            out.append(inner[at:found.start()])
        at, skip, raw, name = found.end(), False, found.group(0), attrs.get("name")
        if closing:
            select = None if tag == "select" else select
        elif tag == "select":
            select = name if typed(name) else None
        elif tag == "option":
            if select is not None and "value" in attrs and ("selected" in attrs) != (attrs["value"] == fields[select]):
                chosen = attrs["value"] == fields[select]
                attrs.pop("selected", None)
                if chosen:
                    attrs["selected"] = None
                raw = _tag(tag, attrs)
        elif tag == "textarea":
            if typed(name):
                out.append(raw + esc(fields[name]))
                skip = True
                continue
        else:
            kind = (attrs.get("type") or "text").lower()
            if kind in ("checkbox", "radio"):
                want = typed(name) and fields[name] == attrs.get("value", "on")
                if name and (kind == "checkbox" or typed(name)) and want != ("checked" in attrs):
                    attrs.pop("checked", None)
                    if want:
                        attrs["checked"] = None
                    raw = _tag(tag, attrs)
            elif kind not in _UNTYPED and typed(name) and attrs.get("value", "") != fields[name]:
                attrs["value"] = fields[name]
                raw = _tag(tag, attrs)
        out.append(raw)
    return ''.join(out) + ("" if skip else inner[at:])


def place_message(inner, message, field=""):
    """Show a rejection beside the field it names, or at the top of the form."""
    if not message:
        return inner

    def visible(tag, attrs):
        return "disabled" not in attrs and (tag in ("select", "textarea") or (
            tag == "input" and (attrs.get("type") or "text").lower() not in _UNTYPED))

    controls = [item for item in _controls(inner) if not item[1] and item[2] != "option" and visible(item[2], item[3])]
    target = next((item for item in controls if field and item[3].get("name") == field), None)
    first = target or (controls[0] if controls else None)
    # data-rejection marks the one message reveal() opens a folded section for.
    notice = f'<p class="notice" role="alert" data-rejection>{esc(message)}</p>'
    if first is None:
        return notice + inner
    found, _, tag, attrs = first
    attrs["autofocus"] = None
    note = ""
    if target:
        marker = "error-" + field
        attrs["aria-invalid"] = "true"
        attrs["aria-describedby"] = (attrs.get("aria-describedby", "") + " " + marker).strip()
        note = f'<span class="field-error" role="alert" id="{esc(marker)}" data-rejection>{esc(message)}</span>'
    end = found.end()
    if target and tag != "input":
        close = inner.lower().find(f'</{tag}>', end)
        end = close + len(tag) + 3 if close >= 0 else end
    control = _tag(tag, attrs) + inner[found.end():end]
    if not target:
        return notice + inner[:found.start()] + control + inner[end:]
    # A message inside the label would be read with its name and again as its description, so it follows the label;
    # one wrapper keeps the two in the field's place in a grid.
    lower = inner.lower()
    opened = lower.rfind("<label", 0, found.start())
    closed = lower.find("</label>", end)
    if opened >= 0 and lower.find("</label>", opened, found.start()) < 0 and closed >= 0:
        closed += len("</label>")
        return (inner[:opened] + '<div class="field-rejected">' + inner[opened:found.start()] + control
                + inner[end:closed] + note + '</div>' + inner[closed:])
    return inner[:found.start()] + control + note + inner[end:]


def reveal(body):
    """Open the collapsed sections that hold the placed rejection message, and no others."""
    if 'data-rejection' not in body or '<details' not in body:
        return body
    stack, wanted = [], set()
    for found in _DETAILS.finditer(body):
        text = found.group(0)
        if text == "</details>":
            if stack:
                stack.pop()
        elif text.startswith("<details"):
            stack.append(found)
        else:
            wanted.update(item.start() for item in stack)
    out, at = [], 0
    for found in _DETAILS.finditer(body):
        if found.start() in wanted and "open" not in _attrs(found.group(0)):
            out.append(body[at:found.start()] + "<details open" + found.group(0)[len("<details"):])
            at = found.end()
    return ''.join(out) + body[at:]


def submit_for(action, ident, label):
    """A Save button placed outside its form (by id). It waits with the form while a fetch runs."""
    waiting = form_waiting.get()
    held = ' class="waiting" disabled' if waiting is not None and action.startswith("p-") and action not in waiting else ''
    return f'<button type="submit" form="{esc(ident)}"{held}>{esc(label)}</button>'


def form(action, inner, multipart=False, *, refill_values=True, record="", swap="", ident=""):
    """A post form. With swap, page-swap.js saves it in place and shows that region of the answer."""
    rejected = form_rejected.get()
    if rejected and rejected["action"] == action and not rejected.get("placed"):
        fields = rejected["fields"]
        # A page can hold one action several times; hidden fields tell the submitted instance apart.
        same = not refill_values or all(
            attrs.get("value", "") == fields[attrs.get("name")] for _, closing, tag, attrs in _controls(inner)
            if not closing and tag == "input" and (attrs.get("type") or "").lower() == "hidden"
            and isinstance(fields.get(attrs.get("name")), str))
        if same:
            rejected["placed"] = True
            if refill_values:
                inner = refill(inner, fields)
            inner = place_message(inner, rejected["message"], rejected["field"])
    waiting = form_waiting.get()
    if waiting is not None and action.startswith("p-") and action not in waiting:
        # The script that follows the fetch enables these again when it ends, so typed values are not lost.
        inner = (f'<fieldset disabled class="waiting" title="{WAITING_LINE}">{inner}</fieldset>'
                 + (f'<p class="busy-line">{WAITING_LINE}</p>' if "<label" in inner else ""))
    encoding = ' enctype="multipart/form-data"' if multipart else ''
    stamps = ""
    if form_stamper.get():
        workspace, stamp = form_stamper.get()(action, record)
        stamps = (f'<input type="hidden" name="workspace" value="{esc(workspace)}">'
                  f'<input type="hidden" name="stamp" value="{esc(stamp)}">')
    swap = f' data-swap="{esc(swap)}"' if swap else ''
    swap += f' id="{esc(ident)}"' if ident else ''
    return (f'<form method="post" action="/action"{encoding}{swap}>'
            f'<input type="hidden" name="action" value="{esc(action)}">'
            f'<input type="hidden" name="token" value="{esc(form_token.get())}">'
            f'<input type="hidden" name="revision" value="{esc(form_revision.get())}">{stamps}{inner}</form>')


# A typed amount: a text field with a decimal keyboard, so the scroll wheel never changes it. The server still checks it.
# Spaces around a pasted amount are allowed; the server strips them.
DECIMAL = (r' inputmode="decimal" pattern="\s*[0-9]*[.]?[0-9]*\s*" '
           'title="Enter a number such as 1250.50, without commas or a currency sign"')


def input_field(label, name, value='', kind='text', required=False, *, maximum=None, described_by=None, placeholder='',
                unit=''):
    """A labelled input. kind "decimal" takes an amount; unit is shown inside the field and read as part of the label."""
    attr = f' placeholder="{esc(placeholder)}"' if placeholder else ''
    attr += ' required' if required else ''
    if maximum is not None:
        attr += f' max="{esc(maximum)}"'
    if described_by:
        attr += f' aria-describedby="{esc(described_by)}"'
    step = ' step="any"' if kind == 'number' else ''
    if kind == 'decimal':
        kind, step = 'text', DECIMAL
    control = f'<input name="{esc(name)}" type="{esc(kind)}" value="{esc(value)}"{attr}{step}>'
    if unit:
        control = f'<span class="field-unit">{control}<span aria-hidden="true">{esc(unit)}</span></span>'
        label = f'{esc(label)}<span class="sr-only"> ({esc(unit)})</span>'
    else:
        label = esc(label)
    return f'<label>{label}{control}</label>'


def select_field(label, name, options, selected=''):
    choices = ''.join(f'<option value="{esc(k)}"{" selected" if str(k) == str(selected) else ""}>'
                      f'{esc(v)}</option>' for k, v in options)
    return f'<label>{esc(label)}<select name="{esc(name)}">{choices}</select></label>'


def scroll_table(markup, headers, label=""):
    """Keep wide data tables reachable by keyboard in browsers that do not focus scroll areas."""
    attrs = ""
    if len(headers) >= 4:
        name = label or "Table with " + " and ".join(headers[:2])
        attrs = f' tabindex="0" role="region" aria-label="{esc(name)}"'
    return f'<div class="table-scroll"{attrs}>{markup}</div>'


def _exact_sol(value, signed):
    # Kamino figures derived from USD can hold less than one lamport; say so rather than show 0.
    text = "<0.000000001" if 0 < abs(value) < Decimal("0.000000001") else f"{abs(value):,.9f}".rstrip("0").rstrip(".")
    return ("-" if value < 0 else "+" if signed and value > 0 else "") + text


def sol_text(value, *, signed=False):
    """A SOL (or staking token) amount for the screen: two decimals, and never a real amount shown as zero."""
    value = Decimal(value)
    rounded = abs(value).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")
    text = "<0.01" if value and not rounded else f"{rounded:,.2f}"
    return ("-" if value < 0 else "+" if signed and value > 0 else "") + text


def sol_amount(value, *, signed=False):
    """The same amount as markup. When rounding dropped something, the exact amount is the element's title."""
    value = Decimal(value)
    shown = esc(sol_text(value, signed=signed))
    if value == value.quantize(Decimal("0.01"), rounding="ROUND_HALF_UP"):
        return shown
    return f'<span class="amount" title="{esc(_exact_sol(value, signed))}">{shown}</span>'


STATUS_LABELS = {"estimated": "Estimated", "partial": "Partial", "absent": "Missing", "uncounted": "Not counted"}


def status_label(kind, text=""):
    """One of the four states a figure can be in, as a label, then the detail in plain words.

    Estimated: modelled, not observed. Partial: covers part of what it names. Missing: the operator can supply it.
    Not counted: left out of the total. A recorded figure carries no label.
    """
    if kind not in STATUS_LABELS:
        raise ValueError("Unknown status: " + str(kind))
    return f'<span class="status status-{kind}">{STATUS_LABELS[kind]}</span>' + (" " + esc(text) if text else "")


def grid(*controls):
    return '<div class="field-grid">' + ''.join(controls) + '</div>'


def button(title, *, busy=""):
    """A submit button. ``busy`` is what it says while a slow save runs, when scripts are on."""
    wait = f' data-busy="{esc(busy)}"' if busy else ""
    return f'<button type="submit"{wait}>{esc(title)}</button>'
