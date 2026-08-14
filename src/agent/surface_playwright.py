"""Playwright-backed 'computer use' surface for the discovery loop.

Perception: every interactive element on the page (a, button, input, select,
textarea, [role]) is extracted with role/accessible-name/row-context metadata -
the same signals a screen reader or a human scanning the table would use. This
works on the mock app's hostile, non-semantic, table-based markup without
assuming a clean DOM or test ids.

Actuation: elements are acted on by position in that same extraction (`ref`),
resolved through Playwright's own indexing (`locator(SELECTOR).nth(ref)`) so
perception and action always agree on what "element 7" means for a given
observation. This is deliberately simpler than the replay engine's locator
resolution (src/replay/locator.py) - discovery acts immediately on what it just
saw, so it doesn't need ranked fallbacks. Fallback robustness is decided when
the successful run is converted into an artifact (src/agent/locator_inference.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from playwright.sync_api import Dialog, Page

from src.common.logging import RunLogger

INTERACTIVE_SELECTOR = "a, button, input:not([type=hidden]), select, textarea, [role]"

_ELEMENT_META_JS = r"""
(elements) => elements.map((el) => {
  function txt(s) { return (s || '').replace(/\s+/g, ' ').trim().slice(0, 80); }
  function accessibleName(el) {
    const aria = el.getAttribute('aria-label');
    if (aria) return txt(aria);
    const tag = el.tagName.toLowerCase();
    if (tag === 'input') {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      if (type === 'submit' || type === 'button') return txt(el.value);
      return txt(el.placeholder || el.value || '');
    }
    if (tag === 'select') return '';
    return txt(el.textContent);
  }
  function roleOf(el) {
    const explicit = el.getAttribute('role');
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a' && el.hasAttribute('href')) return 'link';
    if (tag === 'button') return 'button';
    if (tag === 'input') {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      if (type === 'submit' || type === 'button') return 'button';
      if (type === 'checkbox') return 'checkbox';
      return 'textbox';
    }
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    return 'generic';
  }
  function rowText(el) {
    const tr = el.closest('tr');
    if (!tr) return null;
    const firstCell = tr.querySelector('td, th');
    return firstCell ? txt(firstCell.textContent) : null;
  }
  function labelCellText(el) {
    const td = el.closest('td');
    if (!td) return null;
    const prev = td.previousElementSibling;
    if (prev && (prev.tagName === 'TD' || prev.tagName === 'TH')) return txt(prev.textContent);
    return null;
  }
  const rect = el.getBoundingClientRect();
  return {
    tag: el.tagName.toLowerCase(),
    role: roleOf(el),
    name: accessibleName(el),
    html_name: el.getAttribute('name'),
    href: el.tagName === 'A' ? el.getAttribute('href') : null,
    row_text: rowText(el),
    label_cell_text: labelCellText(el),
    visible: !!(rect.width || rect.height),
    x: Math.round(rect.x + rect.width / 2),
    y: Math.round(rect.y + rect.height / 2),
  };
});
"""

_TABLES_TEXT_JS = (
    "() => Array.from(document.querySelectorAll('table'))"
    ".map(t => t.innerText).join('\\n---\\n')"
)


@dataclass
class Observation:
    url: str
    title: str
    elements: list[dict[str, Any]]
    tables_text: str
    screenshot_path: Path | None


class PlaywrightSurface:
    def __init__(self, page: Page, logger: RunLogger, dialog_policy: Literal["accept", "dismiss"] = "dismiss"):
        self.page = page
        self.logger = logger
        self.dialog_policy = dialog_policy
        self.dialogs_seen: list[dict[str, str]] = []
        page.on("dialog", self._on_dialog)

    def _on_dialog(self, dialog: Dialog) -> None:
        record = {"message": dialog.message, "dialog_type": dialog.type}
        self.dialogs_seen.append(record)
        self.logger.event("dialog_encountered", **record, policy=self.dialog_policy)
        if self.dialog_policy == "accept":
            dialog.accept()
        else:
            dialog.dismiss()

    def observe(self, screenshot_name: str | None = None) -> Observation:
        self.page.wait_for_load_state("domcontentloaded")
        elements = self.page.locator(INTERACTIVE_SELECTOR).evaluate_all(_ELEMENT_META_JS)
        elements = [e for e in elements if e.get("visible")]
        tables_text = self.page.evaluate(_TABLES_TEXT_JS)
        screenshot_path = None
        if screenshot_name:
            screenshot_path = self.logger.screenshot_path(screenshot_name)
            self.page.screenshot(path=str(screenshot_path))
        return Observation(
            url=self.page.url, title=self.page.title(),
            elements=elements, tables_text=tables_text, screenshot_path=screenshot_path,
        )

    def navigate(self, url: str) -> None:
        self.page.goto(url)

    def click(self, ref: int) -> None:
        self.page.locator(INTERACTIVE_SELECTOR).nth(ref).click()

    def type_text(self, ref: int, text: str) -> None:
        self.page.locator(INTERACTIVE_SELECTOR).nth(ref).fill(text)

    def select_option(self, ref: int, value: str) -> None:
        self.page.locator(INTERACTIVE_SELECTOR).nth(ref).select_option(value)

    def press_key(self, key: str) -> None:
        self.page.keyboard.press(key)

    def extract_cell(self, row_containing: str, cell_index: int) -> str:
        # get_by_text matches the innermost element containing the text, so this
        # correctly finds the specific data row rather than an outer layout <tr>
        # that also "contains" the text somewhere in its nested markup.
        anchor = self.page.get_by_text(row_containing, exact=False).first
        row = anchor.locator("xpath=ancestor::tr[1]")
        cell = row.locator(":scope > td").nth(cell_index)
        return cell.inner_text().strip()
