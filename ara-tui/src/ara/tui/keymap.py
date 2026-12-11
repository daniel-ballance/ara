"""Single source of truth for Ara TUI keybindings.

Defines stable action IDs, scopes, default keys, `Ctrl+X` leader chord sub-keys, labels,
hint formatters, and a pure layered builder:

    defaults  ->  trusted customization `KEYBINDINGS`  ->  `[tui.keymap]` overrides

Keys use Textual key names (`ctrl+g`, `shift+tab`, `left_square_bracket`). A chord is written
`"ctrl+x c"` (or `"leader c"`) and is stored as its sub-key so it follows a remapped leader.
This module is UI-pure (no Textual imports) so it stays trivially testable.
"""

from __future__ import annotations

import shlex
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

Scope = Literal["global", "composer", "canvas"]
Source = Literal["default", "customization", "config"]

LEADER_ACTION = "app.leader"
CUSTOM_PREFIX = "custom."
RESERVED_ALIASES: Mapping[str, str] = {
    "ctrl+i": "tab",
    "ctrl+m": "enter",
    "ctrl+left_square_bracket": "escape",
}
_MODIFIERS = ("ctrl", "alt", "shift", "super", "meta", "hyper")
_MOD_ALIASES = {"control": "ctrl", "c": "ctrl", "option": "alt", "opt": "alt", "m": "alt", "cmd": "super", "s": "shift"}
_KEY_ALIASES = {
    "esc": "escape", "return": "enter", "cr": "enter", "pgup": "pageup", "pgdn": "pagedown",
    "bs": "backspace", "del": "delete", "ins": "insert", "btab": "shift+tab", "spc": "space",
}
_KEY_LABELS = {
    "escape": "Esc", "enter": "Enter", "tab": "Tab", "up": "↑", "down": "↓", "left": "←",
    "right": "→", "space": "Space", "backspace": "Backspace", "delete": "Del", "insert": "Ins",
    "pageup": "PgUp", "pagedown": "PgDn", "home": "Home", "end": "End",
}
_MOD_LABELS = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "super": "Super", "meta": "Meta", "hyper": "Hyper"}
_NAMED_KEYS = frozenset(_KEY_LABELS) | {f"f{n}" for n in range(1, 25)}


@dataclass(frozen=True, slots=True)
class KeyAction:
    """One bindable TUI action with its default direct keys and leader chord sub-keys."""

    id: str
    description: str
    hint: str
    scope: Scope = "global"
    keys: tuple[str, ...] = ()
    leader: tuple[str, ...] = ()
    command: str = ""
    palette: str = ""
    target: str = ""  # Textual action string for `custom.*` customization bindings.


def _page_actions() -> tuple[KeyAction, ...]:
    return tuple(
        KeyAction(f"canvas.page_{n}", f"Jump to Canvas page {n}", f"page {n}", leader=(str(n),))
        for n in range(1, 10)
    )


DEFAULT_ACTIONS: tuple[KeyAction, ...] = (
    KeyAction(LEADER_ACTION, "Start a leader chord (Esc cancels)", "leader", keys=("ctrl+x",)),
    KeyAction("canvas.toggle", "Toggle Canvas pane / return to chat", "canvas",
              keys=("ctrl+g",), leader=("c", "g"), command="/canvas", palette="Toggle Canvas"),
    KeyAction("composer.external_editor", "Edit draft in external $VISUAL / $EDITOR", "editor",
              leader=("e", "ctrl+e"), command="/edit", palette="Edit draft in external editor"),
    KeyAction("composer.newline", "Insert newline in composer", "newline", "composer",
              keys=("ctrl+j", "shift+enter")),
    KeyAction("composer.queue", "Queue draft as follow-up (Tab while running)", "queue", "composer",
              keys=("tab",), leader=("q",), command="/queue", palette="Queue draft as follow-up"),
    KeyAction("composer.recall_queued", "Recall last queued prompt (↑ on empty composer)", "recall",
              "composer", keys=("up",), leader=("u",), palette="Recall last queued prompt"),
    KeyAction("composer.history", "Search previous prompts", "history", "composer",
              keys=("ctrl+r",), palette="Search prompt history"),
    KeyAction("composer.effort_cycle", "Cycle reasoning effort", "effort", "composer",
              keys=("shift+tab",), command="/effort"),
    KeyAction("view.toggle_tools", "Expand / collapse tool output", "tools",
              keys=("ctrl+o",), command="/tools", palette="Toggle tool output"),
    KeyAction("view.toggle_thinking", "Expand / collapse thinking blocks", "thinking",
              keys=("ctrl+t",), command="/thinking", palette="Toggle thinking blocks"),
    KeyAction("view.clear", "Clear visual transcript (keeps history & active cards)", "clear",
              keys=("ctrl+l",), command="/clear-view", palette="Clear view"),
    KeyAction("app.palette", "Command palette (commands, files, actions)", "palette",
              keys=("ctrl+p",), leader=("p",), command="/actions"),
    KeyAction("app.interrupt", "Copy selection, cancel run, clear draft, or quit (2x)", "interrupt",
              keys=("ctrl+c",)),
    KeyAction("app.dismiss", "Dismiss popup/picker/card/Canvas, then cancel run", "stop",
              keys=("escape",)),
    KeyAction("canvas.page_prev", "Previous Canvas page", "prev page", "canvas",
              keys=("left_square_bracket",), leader=("left_square_bracket",), palette="Previous Canvas page"),
    KeyAction("canvas.page_next", "Next Canvas page", "next page", "canvas",
              keys=("right_square_bracket",), leader=("right_square_bracket",), palette="Next Canvas page"),
    *_page_actions(),
    KeyAction("canvas.follow_toggle", "Toggle Canvas follow-agent mode", "follow",
              leader=("f",), palette="Toggle Canvas follow mode"),
    KeyAction("canvas.layout_cycle", "Cycle Canvas layout", "layout",
              leader=("l",), palette="Cycle Canvas layout"),
    KeyAction("app.keys", "Show effective keybindings", "keys", command="/keys", palette="Show keybindings"),
)
DEFAULT_ACTION_IDS: frozenset[str] = frozenset(a.id for a in DEFAULT_ACTIONS)


# --- Key normalization & labels ---


def char_to_key(char: str) -> str:
    """Textual key name for a single character (`[` -> `left_square_bracket`)."""
    if char.isalnum():
        return char
    try:
        return unicodedata.name(char).lower().replace("-", "_").replace(" ", "_")
    except ValueError:
        return char


def normalize_key(raw: str) -> str:
    """Normalize one key token to a canonical Textual key name (modifiers sorted & aliased)."""
    token = raw.strip()
    if not token:
        raise ValueError("empty key")
    if len(token) == 1:
        return char_to_key(token)
    token = _KEY_ALIASES.get(token.lower(), token)
    parts = token.split("+")
    if len(parts) > 1 and parts[-1] == "":  # `ctrl++`
        parts = [*parts[:-2], "+"]
    *mods_raw, base = parts
    mods: set[str] = set()
    for mod in mods_raw:
        norm = _MOD_ALIASES.get(mod.lower(), mod.lower())
        if norm not in _MODIFIERS:
            raise ValueError(f"unknown modifier {mod!r} in {raw!r}")
        mods.add(norm)
    if len(base) == 1:
        base = char_to_key(base.lower() if mods else base)
    else:
        base = _KEY_ALIASES.get(base.lower(), base.lower())
        if "+" in base:  # alias expanded to a modified key (`btab`)
            extra, base = base.rsplit("+", 1)
            mods.update(extra.split("+"))
    ordered = [m for m in _MODIFIERS if m in mods]
    return "+".join([*ordered, base])


def _base_label(base: str, *, chord: bool) -> str:
    if base in _KEY_LABELS:
        return _KEY_LABELS[base]
    if len(base) > 1 and base[0] == "f" and base[1:].isdigit():
        return base.upper()
    if len(base) == 1:
        return base if chord else base.upper()
    try:
        return unicodedata.lookup(base.replace("_", " ").upper())
    except KeyError:
        return base


def key_label(key: str, *, chord: bool = False) -> str:
    """Human label for a canonical key (`ctrl+g` -> `Ctrl+G`, chord sub-key `c` -> `c`)."""
    if key in ("+", "plus_sign"):
        return "+"
    *mods, base = key.split("+")
    label = _base_label(base, chord=chord and not mods)
    return "+".join([*(_MOD_LABELS.get(m, m) for m in mods), label])


def is_printable_key(key: str) -> bool:
    """True when the key would type a character (bare char, `space`, or `shift+<char>`)."""
    *mods, base = key.split("+")
    if any(m != "shift" for m in mods):
        return False
    return base == "space" or base not in _NAMED_KEYS


# --- Resolved keymap ---


@dataclass(frozen=True, slots=True)
class ResolvedBinding:
    """Effective keys for one action plus the layer that last set them."""

    action: KeyAction
    keys: tuple[str, ...]
    leader: tuple[str, ...]
    source: Source = "default"

    @property
    def id(self) -> str:
        return self.action.id


@dataclass(frozen=True, slots=True)
class KeymapRow:
    """One `/keys` table row."""

    action_id: str
    keys: str
    description: str
    source: Source


def _scopes_overlap(a: Scope, b: Scope) -> bool:
    return a == b or "global" in (a, b)


class Keymap:
    """Immutable effective keymap with direct-key and leader-chord indexes."""

    def __init__(self, bindings: Iterable[ResolvedBinding]) -> None:
        self._bindings: dict[str, ResolvedBinding] = {b.id: b for b in bindings}
        self._direct: dict[str, list[ResolvedBinding]] = {}
        self._chords: dict[str, ResolvedBinding] = {}
        for binding in self._bindings.values():
            for key in binding.keys:
                self._direct.setdefault(key, []).append(binding)
            for sub in binding.leader:
                self._chords.setdefault(sub, binding)
        # Scoped actions (composer / canvas) win over global ones on the same key.
        for bucket in self._direct.values():
            bucket.sort(key=lambda b: b.action.scope == "global")

    @classmethod
    def defaults(cls) -> Keymap:
        return build_keymap().keymap

    def __contains__(self, action_id: object) -> bool:
        return action_id in self._bindings

    @property
    def bindings(self) -> tuple[ResolvedBinding, ...]:
        return tuple(self._bindings.values())

    def get(self, action_id: str) -> ResolvedBinding | None:
        return self._bindings.get(action_id)

    @property
    def leader_key(self) -> str | None:
        binding = self._bindings.get(LEADER_ACTION)
        return binding.keys[0] if binding is not None and binding.keys else None

    def direct(self, key: str) -> tuple[ResolvedBinding, ...]:
        return tuple(self._direct.get(key, ()))

    def chord(self, sub_key: str) -> ResolvedBinding | None:
        return self._chords.get(sub_key) if self.leader_key else None

    def chord_label(self, sub_key: str) -> str:
        leader = self.leader_key or "ctrl+x"
        return f"{key_label(leader)} {key_label(sub_key, chord=True)}"

    def labels(self, action_id: str) -> list[str]:
        binding = self._bindings.get(action_id)
        if binding is None:
            return []
        out = [key_label(k) for k in binding.keys]
        if self.leader_key:
            out.extend(self.chord_label(s) for s in binding.leader)
        return out

    def hint(self, action_id: str, *, lower: bool = False, fallback: str = "") -> str:
        """Primary key label for hints (`Ctrl+G`), or the chord, or `fallback` when unbound."""
        labels = self.labels(action_id)
        label = labels[0] if labels else fallback
        return label.lower() if lower else label

    def leader_hint(self) -> str:
        """Compact chord menu, e.g. `Ctrl+X → c canvas · e editor · … · Esc cancel`."""
        if not self.leader_key:
            return ""
        bits: list[str] = []
        for binding in self._bindings.values():
            if not binding.leader or binding.id.startswith("canvas.page_") or binding.id == "app.palette":
                continue
            bits.append(f"{key_label(binding.leader[0], chord=True)} {binding.action.hint}")
        prev, nxt = self._bindings.get("canvas.page_prev"), self._bindings.get("canvas.page_next")
        if prev is not None and nxt is not None and prev.leader and nxt.leader:
            bits.append(f"{key_label(prev.leader[0], chord=True)}/{key_label(nxt.leader[0], chord=True)} pages")
        palette = self._bindings.get("app.palette")
        if palette is not None and palette.leader:
            bits.append(f"{key_label(palette.leader[0], chord=True)} palette")
        return f"{key_label(self.leader_key)} → " + " · ".join([*bits, "Esc cancel"])

    def effective_direct_keys(self) -> dict[str, tuple[str, ...]]:
        """`action_id -> direct keys` (the keys a terminal multiplexer could shadow)."""
        return {aid: b.keys for aid, b in self._bindings.items() if b.keys}

    def rows(self) -> list[KeymapRow]:
        return [
            KeymapRow(b.id, ", ".join(self.labels(b.id)) or "(unbound)", b.action.description, b.source)
            for b in self._bindings.values()
        ]


# --- Layered builder ---


@dataclass(frozen=True, slots=True)
class KeymapIssue:
    """A validation problem (`fatal` issues reject a `[tui.keymap]` reload)."""

    layer: Source
    message: str
    fatal: bool = False
    warning: bool = False


@dataclass(frozen=True, slots=True)
class KeymapBuild:
    keymap: Keymap
    issues: tuple[KeymapIssue, ...] = ()

    @property
    def fatal(self) -> bool:
        return any(i.fatal for i in self.issues)

    @property
    def messages(self) -> list[str]:
        return [f"[{i.layer}] {'warning: ' if i.warning else ''}{i.message}" for i in self.issues]

    @property
    def errors(self) -> list[str]:
        return [f"[{i.layer}] {i.message}" for i in self.issues if not i.warning]


@dataclass(slots=True)
class _Builder:
    table: dict[str, ResolvedBinding]
    issues: list[KeymapIssue] = field(default_factory=list)

    def issue(self, layer: Source, message: str, *, fatal: bool = False, warning: bool = False) -> None:
        self.issues.append(KeymapIssue(layer, message, fatal, warning))

    def parse_spec(self, spec: str | Sequence[str], action: KeyAction, layer: Source) -> tuple[list[str], list[str]] | None:
        items = spec.split(",") if isinstance(spec, str) else [str(s) for s in spec]
        direct: list[str] = []
        chords: list[str] = []
        fatal = layer == "config"
        for item in (i.strip() for i in items):
            if not item:
                continue
            tokens = item.split()
            try:
                if len(tokens) == 2:
                    lead = tokens[0].lower()
                    if lead != "leader" and normalize_key(lead) != self._leader_key():
                        raise ValueError(f"chord {item!r} must start with the leader key or 'leader'")
                    sub = normalize_key(tokens[1])
                    self._check_reserved(sub)
                    chords.append(sub)
                elif len(tokens) == 1:
                    key = normalize_key(tokens[0])
                    self._check_reserved(key)
                    if action.scope != "canvas" and is_printable_key(key):
                        raise ValueError(f"{item!r} types a character; bind it as a chord ('leader {item}')")
                    direct.append(key)
                else:
                    raise ValueError(f"unsupported key sequence {item!r}")
            except ValueError as exc:
                self.issue(layer, f"{action.id}: {exc}", fatal=fatal)
                return None
        return direct, chords

    def _leader_key(self) -> str:
        binding = self.table.get(LEADER_ACTION)
        return binding.keys[0] if binding is not None and binding.keys else "ctrl+x"

    @staticmethod
    def _check_reserved(key: str) -> None:
        if key in RESERVED_ALIASES:
            raise ValueError(f"{key!r} is indistinguishable from {RESERVED_ALIASES[key]!r} in terminals")

    def apply_layer(self, layer: Source, updates: list[tuple[KeyAction, list[str], list[str]]]) -> None:
        claimed_keys: dict[str, ResolvedBinding] = {}
        claimed_chords: dict[str, str] = {}
        fatal = layer == "config"
        for action, direct, chords in updates:
            new = ResolvedBinding(action, tuple(dict.fromkeys(direct)), tuple(dict.fromkeys(chords)), layer)
            clash = next(
                (
                    f"{key_label(k)} bound to both {claimed_keys[k].id} and {action.id}"
                    for k in new.keys
                    if k in claimed_keys and _scopes_overlap(claimed_keys[k].action.scope, action.scope)
                ),
                None,
            ) or next(
                (f"chord {c!r} bound to both {claimed_chords[c]} and {action.id}" for c in new.leader if c in claimed_chords),
                None,
            )
            if clash is not None:
                self.issue(layer, clash, fatal=fatal)
                continue
            claimed_keys.update(dict.fromkeys(new.keys, new))
            claimed_chords.update(dict.fromkeys(new.leader, new.id))
            self.table[action.id] = new
        self._displace(layer, claimed_keys, claimed_chords)

    def _displace(self, layer: Source, keys: dict[str, ResolvedBinding], chords: dict[str, str]) -> None:
        for aid, binding in list(self.table.items()):
            if binding.source == layer:
                continue
            lost = [k for k in binding.keys if k in keys and _scopes_overlap(keys[k].action.scope, binding.action.scope)]
            lost_chords = [c for c in binding.leader if c in chords]
            if not lost and not lost_chords:
                continue
            for k in lost:
                self.issue(layer, f"{key_label(k)} moved from {aid} to {keys[k].id}", warning=True)
            for c in lost_chords:
                self.issue(layer, f"chord {c!r} moved from {aid} to {chords[c]}", warning=True)
            self.table[aid] = replace(
                binding,
                keys=tuple(k for k in binding.keys if k not in lost),
                leader=tuple(c for c in binding.leader if c not in lost_chords),
            )


def _customization_updates(
    builder: _Builder, entries: Sequence[tuple[str, str, str]]
) -> list[tuple[KeyAction, list[str], list[str]]]:
    updates: dict[str, tuple[KeyAction, list[str], list[str]]] = {}
    for keys_spec, action_name, desc in entries:
        if action_name in builder.table and not action_name.startswith(CUSTOM_PREFIX):
            action = builder.table[action_name].action
        else:
            aid = f"{CUSTOM_PREFIX}{action_name}"
            action = KeyAction(aid, desc or action_name, desc or action_name, target=action_name)
        parsed = builder.parse_spec(keys_spec, action, "customization")
        if parsed is None:
            continue
        prev = updates.get(action.id)
        if prev is not None:
            parsed = (prev[1] + parsed[0], prev[2] + parsed[1])
        updates[action.id] = (action, *parsed)
    return list(updates.values())


def build_keymap(
    customization: Sequence[tuple[str, str, str]] = (),
    overrides: Mapping[str, str | Sequence[str]] | None = None,
) -> KeymapBuild:
    """Apply defaults -> customization `KEYBINDINGS` -> `[tui.keymap]` overrides with validation."""
    builder = _Builder({
        a.id: ResolvedBinding(a, tuple(map(normalize_key, a.keys)), tuple(map(normalize_key, a.leader)))
        for a in DEFAULT_ACTIONS
    })
    builder.apply_layer("customization", _customization_updates(builder, customization))

    config_updates: list[tuple[KeyAction, list[str], list[str]]] = []
    items = dict(overrides or {})
    # Resolve a remapped leader first so chords in the same table validate against it.
    ordered = sorted(items.items(), key=lambda kv: kv[0] != LEADER_ACTION)
    for action_id, spec in ordered:
        if action_id not in DEFAULT_ACTION_IDS:
            builder.issue("config", f"unknown action id {action_id!r} (see /keys)", fatal=True)
            continue
        action = builder.table[action_id].action
        parsed = builder.parse_spec(spec, action, "config")
        if parsed is None:
            continue
        if action_id == LEADER_ACTION:
            if parsed[1]:
                builder.issue("config", "app.leader cannot itself be a chord", fatal=True)
                continue
            builder.table[LEADER_ACTION] = ResolvedBinding(action, tuple(parsed[0]), (), "config")
        config_updates.append((action, *parsed))
    builder.apply_layer("config", config_updates)
    return KeymapBuild(Keymap(builder.table.values()), tuple(builder.issues))


# --- tmux root-table shadow detection ---


@dataclass(frozen=True, slots=True)
class TmuxConflict:
    """A tmux `-T root` (`bind -n`) binding that swallows an Ara key before Ara sees it."""

    tmux_key: str
    key: str
    action_id: str
    tmux_command: str


_TMUX_NAMED = {
    "enter": "enter", "escape": "escape", "tab": "tab", "btab": "shift+tab", "space": "space",
    "bspace": "backspace", "up": "up", "down": "down", "left": "left", "right": "right",
    "home": "home", "end": "end", "ppage": "pageup", "pageup": "pageup", "npage": "pagedown",
    "pagedown": "pagedown", "ic": "insert", "dc": "delete",
}


def tmux_key_to_textual(tmux_key: str) -> str | None:
    """Translate a tmux key name (`M-Enter`, `C-g`, `BTab`, `M-1`) to a canonical Textual key."""
    key = tmux_key.replace("\\", "") if len(tmux_key) > 1 else tmux_key
    mods: list[str] = []
    while len(key) > 2 and key[1] == "-" and key[0] in "CMS":
        mods.append({"C": "ctrl", "M": "alt", "S": "shift"}[key[0]])
        key = key[2:]
    if key.lower().startswith("mouse") or key.lower().startswith("wheel"):
        return None
    lower = key.lower()
    if lower in _TMUX_NAMED:
        base = _TMUX_NAMED[lower]
    elif len(lower) > 1 and lower[0] == "f" and lower[1:].isdigit():
        base = lower
    elif len(key) == 1:
        base = key
    else:
        return None
    try:
        return normalize_key("+".join([*mods, base]))
    except ValueError:
        return None


def _parse_tmux_root_lines(tmux_output: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for line in tmux_output.splitlines():
        try:
            tokens = shlex.split(line, posix=True)
        except ValueError:
            tokens = line.split()
        if not tokens or tokens[0] not in ("bind-key", "bind"):
            continue
        rest = tokens[1:]
        table = "prefix"
        key = None
        idx = 0
        while idx < len(rest):
            tok = rest[idx]
            if tok == "-T" and idx + 1 < len(rest):
                table, idx = rest[idx + 1], idx + 2
                continue
            if tok == "-n":
                table, idx = "root", idx + 1
                continue
            if tok == "-N" and idx + 1 < len(rest):
                idx += 2
                continue
            if tok.startswith("-") and len(tok) > 1 and key is None:
                idx += 1
                continue
            key = tok
            break
        if table == "root" and key is not None:
            found.append((key, " ".join(rest[idx + 1 :])))
    return found


def detect_tmux_root_conflicts(
    effective_keys: Mapping[str, Sequence[str]], tmux_output: str
) -> list[TmuxConflict]:
    """Flag Ara keys shadowed by tmux root-table bindings (`tmux list-keys -T root` output)."""
    by_key: dict[str, list[str]] = {}
    for action_id, keys in effective_keys.items():
        for key in keys:
            by_key.setdefault(key, []).append(action_id)
    conflicts: list[TmuxConflict] = []
    for tmux_key, command in _parse_tmux_root_lines(tmux_output):
        textual_key = tmux_key_to_textual(tmux_key)
        if textual_key is None:
            continue
        for action_id in by_key.get(textual_key, ()):
            conflicts.append(TmuxConflict(tmux_key, textual_key, action_id, command))
    return conflicts
