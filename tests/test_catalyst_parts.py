"""A file as named parts, and back (`catalyst.parts`)."""

from __future__ import annotations

import random

import pytest

from catalyst import parts

ENTITY = """# `REQ-000001-Ab3xR9pQ` — A title

| Field | Value |
|---|---|
| **ID** | `REQ-000001-Ab3xR9pQ` |
| **Status** | Draft |

## Summary

Text.

```md
## Not a section
| **Not** | a field |
```

| **In a section** | not a field either |

## Test plan

Run it.
"""

RULES = """# Rules

Intro.

## `AUTH` Authentication

### `br-AUTH-000001-Ab3xR9pQ` First

Text.

#### Detail

### `br-AUTH-000002-Ab3xR9pQ` Second

Text.

## `DATA` Data

About data.
"""


def _names(found):
    return [p.name for p in found]


def test_an_entity_is_its_title_fields_and_sections():
    found = parts.entity(ENTITY)
    assert _names(found) == [
        "title",
        "after:title",
        "field:ID",
        "field:Status",
        "after:field:Status",
        "section:Summary",
        "section:Test plan",
    ]
    assert parts.join(found) == ENTITY
    assert next(p for p in found if p.name == "field:Status").text == "| **Status** | Draft |\n"


def test_a_rule_document_is_its_rules_each_up_to_the_next_heading_as_high():
    found = parts.rules(RULES)
    assert _names(found) == [
        "before",
        "rule:br-AUTH-000001-Ab3xR9pQ",
        "rule:br-AUTH-000002-Ab3xR9pQ",
        "after:rule:br-AUTH-000002-Ab3xR9pQ",
    ]
    assert parts.join(found) == RULES and "#### Detail" in found[1].text and "About data." in found[3].text


@pytest.mark.parametrize(
    "text",
    [
        ENTITY + "\n## Summary\n\nAgain.\n",
        ENTITY.replace("| **Status** | Draft |", "| **Step** | a |\n| **Steps** | b |"),
        "Prose only.\n",
    ],
    ids=["two sections of one name", "two fields catalyst reads as one", "nothing to name"],
)
def test_a_file_whose_parts_cannot_be_told_apart_is_one_part(text):
    assert parts.entity(text) == [parts.Part("file", text)]


def test_an_empty_file_has_no_part():
    assert parts.entity("") == [] and parts.join([]) == ""


def test_a_field_is_compared_as_catalyst_compares_field_names():
    assert parts.key("field:Requirement(s)") == parts.key("field:Requirements")
    assert parts.key("section:Steps") != parts.key("section:Step")


def test_line_endings_and_a_missing_last_one_are_kept():
    for text in (ENTITY.replace("\n", "\r\n"), ENTITY.rstrip("\n"), ENTITY.replace("Text.", "a\u2028b\x0cc")):
        found = parts.entity(text)
        assert parts.join(found) == text and _names(found) == _names(parts.entity(ENTITY))


def test_any_text_comes_back_as_it_was():
    """Lines of every kind in any order, some cut short: no arrangement loses or changes a character."""
    pool = [
        *ENTITY.splitlines(keepends=True),
        *RULES.splitlines(keepends=True),
        "~~~\n",
        "````\n",
        "\r\n",
        "\r",
        "#\n",
        "## \n",
    ]
    rng = random.Random(144)  # noqa: S311 — a repeatable test input, no secret
    for _ in range(3000):
        text = "".join(rng.choices(pool, k=rng.randrange(1, 25)))
        text = text[: rng.randrange(len(text) + 1)]
        for split in (parts.entity, parts.rules):
            found = split(text)
            assert parts.join(found) == text
            assert len({parts.key(p.name) for p in found}) == len(found)
