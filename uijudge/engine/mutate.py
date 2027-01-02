"""Seeded mutation engine: plant one targeted defect on a copy of a page.

``mutate(html, defect_class, severity, seed)`` parses the page (BeautifulSoup,
``html.parser`` — deterministic, no lxml), selects a target element deterministically from
the seed, applies a small DOM/CSS edit, and returns a :class:`MutationResult` carrying the
mutated HTML and an ``injection_record`` (defect class, criterion, target selector,
before/after values, severity params, seed, and — for viewport-conditional defects — the
viewports where the defect is claimed to manifest).

Mutators are a plain module-level registry (``@mutator(...)``), no framework. Each mutator
is honest about what it *claims*; the render-verifier (:mod:`uijudge.engine.verify`) then
*measures* whether the claim actually holds and issues the receipt. A mutation with no
receipt is discarded upstream — never silently kept.

Defect-class -> (criterion_code, track):

a11y      contrast:degrade  wcag:1.4.3 | alt:strip/alt:garble wcag:1.1.1 |
          label:orphan wcag:4.1.2 | heading:skip wcag:1.3.1 | target:shrink wcag:2.5.8 |
          focus:obscure wcag:2.4.11
layout    overlap:shift redecheck:element-collision | clip:overflow redecheck:element-protrusion |
          protrude:viewport redecheck:viewport-protrusion | responsive:fixed-width redecheck:small-range |
          z:occlude/chart:label-occlude layout:occlusion | align:break layout:alignment
referring align:flip style:text-align | weight:strip style:font-weight | size:jitter style:font-size
          (style feeders: they don't assert an a11y/layout defect; they diversify computed
          styles so the L4 generator sees both true and false property assertions.)
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from bs4 import BeautifulSoup

from .wcag import pick_color_for_ratio

if TYPE_CHECKING:
    from bs4.element import Tag

# Severity -> parameter bands. Each mutator reads what it needs.
SEVERITIES = ("mild", "moderate", "severe")

Soup = BeautifulSoup
MutatorFn = Callable[[Soup, str, random.Random], dict]


@dataclass(frozen=True)
class MutatorSpec:
    """Registry entry for one defect class."""

    defect_class: str
    criterion_code: str
    track: str
    fn: MutatorFn
    salt: int
    verify_viewports: tuple[str, ...] = ("desktop",)


_MUTATORS: dict[str, MutatorSpec] = {}
_NEXT_SALT = [1]


def mutator(
    defect_class: str,
    criterion_code: str,
    track: str,
    verify_viewports: tuple[str, ...] = ("desktop",),
) -> Callable[[MutatorFn], MutatorFn]:
    """Register a mutator function under ``defect_class``."""

    def deco(fn: MutatorFn) -> MutatorFn:
        salt = _NEXT_SALT[0]
        _NEXT_SALT[0] += 1
        _MUTATORS[defect_class] = MutatorSpec(defect_class, criterion_code, track, fn, salt, verify_viewports)
        return fn

    return deco


def registered_classes() -> list[str]:
    """Return the registered defect classes in a stable order."""
    return sorted(_MUTATORS)


def spec_for(defect_class: str) -> MutatorSpec:
    """Return the :class:`MutatorSpec` for a defect class (KeyError if unknown)."""
    return _MUTATORS[defect_class]


@dataclass
class MutationResult:
    """Outcome of one mutation attempt."""

    defect_class: str
    mutated_html: str
    injection_record: dict = field(default_factory=dict)


class MutationError(RuntimeError):
    """Raised when a mutator cannot find a suitable target on the page."""


# --------------------------------------------------------------------------- helpers


def _rng(seed: int, salt: int) -> random.Random:
    """Deterministic per-(seed, defect) RNG (no builtin ``hash`` — it is salted)."""
    return random.Random(seed * 1_000_003 + salt)


def _ids_matching(soup: Soup, prefix: str) -> list[str]:
    """Return, in document order, the ids of tags whose id starts with ``prefix``."""
    out = []
    for tag in soup.find_all(id=True):
        tid = str(tag.get("id", ""))
        if tid.startswith(prefix):
            out.append(tid)
    return out


def _by_id(soup: Soup, tid: str) -> Tag:
    """Return the tag with id ``tid`` or raise :class:`MutationError`."""
    tag = soup.find(id=tid)
    if tag is None:
        raise MutationError(f"target #{tid} not found")
    return tag


def _add_style(tag: Tag, css: str) -> str:
    """Append ``css`` to a tag's inline ``style`` and return the prior style string."""
    prior = str(tag.get("style", ""))
    joined = (prior.rstrip("; ") + "; " + css).strip("; ") if prior else css
    tag["style"] = joined
    return prior


def _choose(rng: random.Random, candidates: list[str], what: str) -> str:
    """Pick one candidate deterministically or raise if none exist."""
    if not candidates:
        raise MutationError(f"no candidates for {what}")
    return rng.choice(candidates)


# --------------------------------------------------------------------------- a11y


@mutator("contrast:degrade", "wcag:1.4.3", "a11y")
def _contrast_degrade(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Shift a text element's color to a sub-4.5:1 ratio band against white."""
    target_ratio = {"mild": 3.8, "moderate": 2.8, "severe": 1.8}[severity]
    # Text elements known to sit on the white page background.
    pool = ["hero-text", "footer-text", "hero-heading", *_ids_matching(soup, "para-"), *_ids_matching(soup, "heading-")]
    tid = _choose(rng, [p for p in pool if soup.find(id=p)], "contrast text element")
    tag = _by_id(soup, tid)
    bg = (255, 255, 255)
    r, g, b = pick_color_for_ratio(bg, target_ratio)
    prior = _add_style(tag, f"color: rgb({r},{g},{b})")
    return {
        "selector": f"#{tid}",
        "before": {"style": prior or "(stylesheet default #1a1a1a)"},
        "after": {"color": f"rgb({r},{g},{b})"},
        "params": {"target_ratio": target_ratio, "background": "rgb(255,255,255)"},
    }


@mutator("alt:strip", "wcag:1.1.1", "a11y")
def _alt_strip(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Remove the ``alt`` attribute from one image."""
    tid = _choose(rng, _ids_matching(soup, "img-") + _ids_matching(soup, "card-img-"), "image")
    tag = _by_id(soup, tid)
    before = tag.get("alt")
    if "alt" in tag.attrs:
        del tag["alt"]
    return {"selector": f"#{tid}", "before": {"alt": before}, "after": {"alt": None}, "params": {}}


@mutator("alt:garble", "wcag:1.1.1", "a11y")
def _alt_garble(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Replace an image's ``alt`` with filename-like junk (present but non-descriptive)."""
    tid = _choose(rng, _ids_matching(soup, "img-") + _ids_matching(soup, "card-img-"), "image")
    tag = _by_id(soup, tid)
    before = tag.get("alt")
    junk = rng.choice(["IMG_20240117_0932.jpg", "DSC_0042.JPG", "image1.png", "Screenshot 2024-01-01.png"])
    tag["alt"] = junk
    return {"selector": f"#{tid}", "before": {"alt": before}, "after": {"alt": junk}, "params": {"semantic": True}}


@mutator("label:orphan", "wcag:4.1.2", "a11y")
def _label_orphan(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Detach a label from its input by pointing ``for`` at a non-existent id."""
    tid = _choose(rng, _ids_matching(soup, "label-"), "label")
    label = _by_id(soup, tid)
    before_for = label.get("for")
    label["for"] = f"{before_for}-detached"
    return {
        "selector": f"#{tid}",
        "input_selector": f"#{before_for}",
        "before": {"for": before_for},
        "after": {"for": label["for"]},
        "params": {},
    }


@mutator("heading:skip", "wcag:1.3.1", "a11y")
def _heading_skip(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Promote a section h3 to h5, skipping the h4 level."""
    tid = _choose(rng, _ids_matching(soup, "heading-"), "section heading")
    tag = _by_id(soup, tid)
    before = tag.name
    tag.name = "h5"
    return {"selector": f"#{tid}", "before": {"tag": before}, "after": {"tag": "h5"}, "params": {"skipped_level": "h4"}}


@mutator("target:shrink", "wcag:2.5.8", "a11y")
def _target_shrink(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Create an undersized, insufficiently spaced navigation target with no exception."""
    size = {"mild": 22, "moderate": 18, "severe": 12}[severity]
    nav_targets = _ids_matching(soup, "nav-")
    if len(nav_targets) < 2:
        raise MutationError("need two navigation targets for the WCAG 2.5.8 spacing check")
    tid, neighbor_id = nav_targets[0], nav_targets[1]
    tag = _by_id(soup, tid)
    nav_list = tag.find_parent("ul")
    if nav_list is None:
        raise MutationError("navigation target has no list container")
    prior = _add_style(
        tag,
        f"min-width:0;min-height:0;width:{size}px;height:{size}px;padding:0;"
        f"font-size:8px;line-height:1;overflow:hidden;box-sizing:border-box",
    )
    prior_list = _add_style(nav_list, "gap:0")
    return {
        "selector": f"#{tid}",
        "selector_b": f"#{neighbor_id}",
        "before": {
            "target_style": prior or "(stylesheet default)",
            "container_style": prior_list or "(stylesheet default)",
        },
        "after": {"width": f"{size}px", "height": f"{size}px", "target_gap": "0px"},
        "params": {
            "threshold_px": 24,
            "rectangular_target": True,
            "inline_exception": False,
            "equivalent_control_exception": False,
            "user_agent_exception": False,
            "essential_exception": False,
        },
    }


@mutator("focus:obscure", "wcag:2.4.11", "a11y")
def _focus_obscure(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Add a persistent author-created banner that fully hides a focused control."""
    _by_id(soup, "submit-btn")
    if soup.find(id="focus-obscurer") is not None:
        raise MutationError("focus obscurer already exists")
    height = {"mild": 96, "moderate": 144, "severe": 192}[severity]
    obscurer = soup.new_tag("div", id="focus-obscurer")
    obscurer["aria-hidden"] = "true"
    obscurer["style"] = (
        f"position:fixed;inset:auto 0 0 0;height:{height}px;z-index:9999;"
        "background:#243447;color:#fff;display:flex;align-items:center;"
        "justify-content:center;font:600 16px sans-serif"
    )
    obscurer.string = "Persistent site notice"
    if soup.body is None:
        raise MutationError("page has no body")
    soup.body.append(obscurer)
    return {
        "selector": "#submit-btn",
        "occluder_selector": "#focus-obscurer",
        "before": {"focused_component_obscured": False},
        "after": {"focused_component_obscured": True, "banner_height_px": height},
        "params": {
            "author_created": True,
            "opened_by_user": False,
            "configurable_interface": False,
            "reveal_without_advancing_focus": False,
        },
    }


@mutator("chart:label-occlude", "layout:occlusion", "layout")
def _chart_label_occlude(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Draw a plotted line over a chart's text label."""
    _by_id(soup, "chart-label")
    plot = _by_id(soup, "chart-plot")
    if soup.find(id="chart-line-occluder") is not None:
        raise MutationError("chart line occluder already exists")
    thickness = {"mild": 2, "moderate": 4, "severe": 8}[severity]
    line = soup.new_tag("div", id="chart-line-occluder")
    line["aria-hidden"] = "true"
    line["style"] = (
        f"position:absolute;left:260px;top:109px;width:260px;height:{thickness}px;z-index:6;background:#b42318"
    )
    plot.append(line)
    return {
        "selector": "#chart-label",
        "occluder_selector": "#chart-line-occluder",
        "before": {"line_crosses_label": False},
        "after": {"line_crosses_label": True, "line_thickness_px": thickness},
        "params": {"line_thickness_px": thickness, "min_intersection_px2": 1},
    }


# --------------------------------------------------------------------------- layout


@mutator("overlap:shift", "redecheck:element-collision", "layout")
def _overlap_shift(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Pull one card left with a negative margin until it collides with the previous card."""
    offset = {"mild": 100, "moderate": 140, "severe": 180}[severity]
    cards = _ids_matching(soup, "card-")
    cards = [c for c in cards if c.startswith("card-") and c[5:].isdigit()]
    if len(cards) < 2:
        raise MutationError("need >= 2 cards to overlap")
    tag = _by_id(soup, cards[1])
    prior = _add_style(tag, f"position:relative;left:-{offset}px;z-index:5")
    return {
        "selector": f"#{cards[1]}",
        "selector_b": f"#{cards[0]}",
        "before": {"style": prior or "(none)"},
        "after": {"left": f"-{offset}px"},
        "params": {"offset_px": offset, "min_intersection_px2": 200},
    }


@mutator("clip:overflow", "redecheck:element-protrusion", "layout")
def _clip_overflow(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Constrain a text block to a fixed short height with overflow hidden (content clipped)."""
    height = {"mild": 24, "moderate": 18, "severe": 12}[severity]
    tid = _choose(rng, _ids_matching(soup, "para-") + ["hero-text"], "text block")
    tag = _by_id(soup, tid)
    prior = _add_style(tag, f"display:block;height:{height}px;overflow:hidden")
    return {
        "selector": f"#{tid}",
        "before": {"style": prior or "(none)"},
        "after": {"height": f"{height}px", "overflow": "hidden"},
        "params": {"clip_height_px": height},
    }


@mutator("overflow:page", "layout:page-overflow", "layout")
def _overflow_page(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Widen a whole section past the viewport so the document scrolls horizontally."""
    width = {"mild": 2100, "moderate": 2500, "severe": 3000}[severity]
    sections = [str(t["id"]) for t in soup.find_all("section", id=True)]
    tid = _choose(rng, sections or ["hero"], "section")
    tag = _by_id(soup, tid)
    prior = _add_style(tag, f"width:{width}px;max-width:none")
    return {
        "selector": f"#{tid}",
        "before": {"style": prior or "(none)"},
        "after": {"width": f"{width}px"},
        "params": {"forced_width_px": width},
    }


@mutator("truncate:ellipsis", "layout:truncation", "layout")
def _truncate_ellipsis(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Ellipsis-truncate a text block by forcing nowrap + a narrow width."""
    width = {"mild": 160, "moderate": 110, "severe": 70}[severity]
    tid = _choose(rng, ["hero-text", *_ids_matching(soup, "para-")], "text block")
    tag = _by_id(soup, tid)
    prior = _add_style(
        tag,
        f"display:block;width:{width}px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis",
    )
    return {
        "selector": f"#{tid}",
        "before": {"style": prior or "(none)"},
        "after": {"width": f"{width}px", "text-overflow": "ellipsis"},
        "params": {"forced_width_px": width},
    }


@mutator("protrude:viewport", "redecheck:viewport-protrusion", "layout")
def _protrude_viewport(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Force a block past a horizontal viewport edge (right or left, rng-chosen)."""
    width = {"mild": 2000, "moderate": 2200, "severe": 2600}[severity]
    edge = rng.choice(["right", "left"])
    tid = _choose(rng, ["hero-text", *_ids_matching(soup, "para-")], "block")
    tag = _by_id(soup, tid)
    if edge == "right":
        prior = _add_style(tag, f"display:block;width:{width}px;max-width:none")
        after = {"width": f"{width}px"}
    else:
        # Left-edge protrusion: pull the block past x=0. The offset must clear
        # the target's layout position (centered template content starts near
        # x~500 at the desktop viewport), so anything below ~600px never
        # crosses the edge and the verifier rightly discards it.
        offset = {"mild": 700, "moderate": 900, "severe": 1100}[severity]
        prior = _add_style(tag, f"display:block;position:relative;left:-{offset}px")
        after = {"left": f"-{offset}px"}
    return {
        "selector": f"#{tid}",
        "before": {"style": prior or "(none)"},
        "after": after,
        "params": {"forced_width_px": width, "edge": edge},
    }


@mutator("z:occlude", "layout:occlusion", "layout")
def _z_occlude(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Cover the hero region with an opaque higher-stacked overlay."""
    hero = soup.find(id="hero")
    heading = soup.find(id="hero-heading")
    if hero is None or heading is None:
        raise MutationError("hero/hero-heading not found")
    _add_style(hero, "position:relative")
    overlay = soup.new_tag("div", id="occluder", attrs={"aria-hidden": "true"})
    overlay["style"] = "position:absolute;inset:0;background:#ffffff;z-index:99"
    hero.insert(0, overlay)
    return {
        "selector": "#hero-heading",
        "occluder_selector": "#occluder",
        "before": {"occluded": False},
        "after": {"occluded": True},
        "params": {"z_index": 99},
    }


@mutator("align:break", "layout:alignment", "layout")
def _align_break(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Offset one card vertically, breaking the row's top alignment."""
    offset = {"mild": 18, "moderate": 28, "severe": 40}[severity]
    cards = [c for c in _ids_matching(soup, "card-") if c[5:].isdigit()]
    if len(cards) < 3:
        raise MutationError("need >= 3 cards to break alignment")
    tid = cards[2]
    tag = _by_id(soup, tid)
    prior = _add_style(tag, f"position:relative;top:{offset}px")
    return {
        "selector": f"#{tid}",
        "row_selector": "#card-row",
        "before": {"style": prior or "(none)"},
        "after": {"top": f"{offset}px"},
        "params": {"offset_px": offset, "min_delta_px": 8},
    }


@mutator("responsive:fixed-width", "redecheck:small-range", "layout", verify_viewports=("mobile", "desktop"))
def _responsive_fixed_width(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Set a wide fixed px width that fits desktop but overflows the mobile viewport."""
    width = {"mild": 760, "moderate": 900, "severe": 1100}[severity]
    tid = _choose(rng, ["signup-form", "card-row"], "container")
    tag = _by_id(soup, tid)
    prior = _add_style(tag, f"width:{width}px;max-width:none")
    return {
        "selector": f"#{tid}",
        "before": {"style": prior or "(none)"},
        "after": {"width": f"{width}px"},
        "params": {"forced_width_px": width, "manifests_at": ["mobile"], "absent_at": ["desktop"]},
    }


# --------------------------------------------------------------------------- style feeders (L4)


@mutator("align:flip", "style:text-align", "referring")
def _align_flip(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Flip a text block's alignment from the left default to center."""
    tid = _choose(rng, ["hero-text", "footer-text", *_ids_matching(soup, "para-")], "text block")
    tag = _by_id(soup, tid)
    _add_style(tag, "text-align:center")
    return {
        "selector": f"#{tid}",
        "before": {"text-align": "left"},
        "after": {"text-align": "center"},
        "params": {"property": "text-align", "expected": "center"},
    }


@mutator("weight:strip", "style:font-weight", "referring")
def _weight_strip(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Strip the bold weight from a heading (700 -> normal)."""
    tid = _choose(
        rng, ["hero-heading", *_ids_matching(soup, "heading-"), *_ids_matching(soup, "card-title-")], "heading"
    )
    tag = _by_id(soup, tid)
    _add_style(tag, "font-weight:normal")
    return {
        "selector": f"#{tid}",
        "before": {"font-weight": "700"},
        "after": {"font-weight": "400"},
        "params": {"property": "font-weight", "expected": "400"},
    }


@mutator("size:jitter", "style:font-size", "referring")
def _size_jitter(soup: Soup, severity: str, rng: random.Random) -> dict:
    """Move one element's font-size off the type scale."""
    px = {"mild": 13, "moderate": 11, "severe": 27}[severity]
    tid = _choose(
        rng, [*_ids_matching(soup, "heading-"), *_ids_matching(soup, "card-title-"), "hero-heading"], "element"
    )
    tag = _by_id(soup, tid)
    _add_style(tag, f"font-size:{px}px")
    return {
        "selector": f"#{tid}",
        "before": {"font-size": "(scale)"},
        "after": {"font-size": f"{px}px"},
        "params": {"property": "font-size", "expected": f"{px}px"},
    }


# --------------------------------------------------------------------------- public API


def mutate(html: str, defect_class: str, severity: str, seed: int) -> MutationResult:
    """Plant ``defect_class`` on a copy of ``html`` and return the result + record.

    Args:
        html: The clean source HTML.
        defect_class: A registered defect class (see :func:`registered_classes`).
        severity: One of :data:`SEVERITIES`.
        seed: Determinism seed for target selection.

    Returns:
        A :class:`MutationResult` with mutated HTML and the injection record.

    Raises:
        ValueError: If ``severity`` is invalid.

    Notes:
        Registry lookup raises ``KeyError`` for an unknown class. The selected
        mutator raises ``MutationError`` when the page has no suitable target.
    """
    if severity not in SEVERITIES:
        raise ValueError(f"severity must be one of {SEVERITIES}, got {severity!r}")
    spec = _MUTATORS[defect_class]
    soup = BeautifulSoup(html, "html.parser")
    rng = _rng(seed, spec.salt)
    record = spec.fn(soup, severity, rng)
    record.update(
        {
            "defect_class": defect_class,
            "criterion_code": spec.criterion_code,
            "track": spec.track,
            "severity": severity,
            "seed": seed,
            "verify_viewports": list(spec.verify_viewports),
        }
    )
    return MutationResult(defect_class=defect_class, mutated_html=str(soup), injection_record=record)
