"""Tool-calling surface exposed to Claude during discovery.

Deliberately narrow and structured rather than a general 'computer use' pixel
interface: click/type/select act on a `ref` from the most recent observation
(unambiguous - Playwright resolves it against the same live DOM that produced
the observation); extract_cell targets table content directly by row/column,
matching the RELATIVE locator grammar the artifact will later store. Keeping
the tool surface structured (not raw selectors) means the LLM never has to get
CSS/XPath syntax right - it only has to point at what it already sees.
"""

from __future__ import annotations

TOOLS = [
    {
        "name": "navigate",
        "description": "Navigate the browser to a URL. Only URLs within the allowlisted target are permitted.",
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "Absolute or relative URL to navigate to."}},
            "required": ["url"],
        },
    },
    {
        "name": "click",
        "description": "Click an interactive element by its ref index from the most recent observation.",
        "input_schema": {
            "type": "object",
            "properties": {"ref": {"type": "integer", "description": "The element's index in the last observation's elements list."}},
            "required": ["ref"],
        },
    },
    {
        "name": "type",
        "description": "Type text into an input or textarea by its ref index from the most recent observation. Replaces any existing value.",
        "input_schema": {
            "type": "object",
            "properties": {
                "ref": {"type": "integer"},
                "text": {"type": "string"},
            },
            "required": ["ref", "text"],
        },
    },
    {
        "name": "select_option",
        "description": "Choose an option in a <select> dropdown by its ref index and the option's value.",
        "input_schema": {
            "type": "object",
            "properties": {
                "ref": {"type": "integer"},
                "value": {"type": "string"},
            },
            "required": ["ref", "value"],
        },
    },
    {
        "name": "extract_cell",
        "description": (
            "Read the text of a table cell: the row is the first row whose text contains "
            "row_containing, and cell_index is the 0-indexed column within that row (as shown in "
            "tables_text). Use this to read data like an account balance."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "row_containing": {"type": "string", "description": "Distinctive text that identifies the row, e.g. 'Savings'."},
                "cell_index": {"type": "integer", "description": "0-indexed column position of the value within the row."},
                "output_name": {"type": "string", "description": "Name of the declared output this value fulfills, e.g. 'savings_balance'."},
            },
            "required": ["row_containing", "cell_index", "output_name"],
        },
    },
    {
        "name": "finish",
        "description": "Declare the goal successfully achieved. Only call this once the target state is actually visible and all declared outputs have been extracted.",
        "input_schema": {
            "type": "object",
            "properties": {"summary": {"type": "string", "description": "One sentence describing the final state reached."}},
            "required": ["summary"],
        },
    },
    {
        "name": "escalate",
        "description": (
            "Stop and request human intervention because the goal cannot be safely or reliably "
            "completed autonomously (e.g. no matching element found after reasonable attempts, an "
            "unexpected/ambiguous state, or a risky action needing human judgment)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "reason_code": {
                    "type": "string",
                    "enum": [
                        "stuck_no_locator_match",
                        "repeated_failure",
                        "risky_action_confirmation",
                        "unclassified_error",
                    ],
                },
                "explanation": {"type": "string"},
            },
            "required": ["reason_code", "explanation"],
        },
    },
]
