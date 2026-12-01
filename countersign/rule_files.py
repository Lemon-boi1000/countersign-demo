"""Where Countersign's packs and money-bug patterns are loaded from.

The starter packs and patterns ship with Countersign (countersign/packs, countersign/library).
A repo can add its own folders, for rules that shouldn't be public, in countersign.yaml:

    rule_dirs: [../countersign-private]     # relative to the base branch's folder

Each folder may hold packs/<name>.yaml (turned on with `packs: [<name>]`) and library/*.yaml.
Which folders are used is read from the base branch, so a pull request can't change it.

Anything doubtful raises RuleFilesError and the change is stopped: a missing folder, a folder
inside the pull request, a link that leads out of the folder, a name used twice, a rule that
can't be read. Error messages never quote a file's contents.

What this does NOT do: hide the files from code running on the same machine. The code under test
runs there, so treat every rule on a runner as readable by the people whose code runs on it.
"""

from pathlib import Path

import yaml

OWN = Path(__file__).resolve().parent
COMPARE = {"<=", "<", ">=", ">", "==", "!="}
SPOTS = {"ratio", "sign_flip", "small_diff", "same_diff", "turned_away"}


class RuleFilesError(Exception):
    """The packs or patterns can't be loaded safely."""


def rule_dirs(base: Path, config: dict, head: Path | None = None) -> list[Path]:
    listed = config.get("rule_dirs") or []
    if not isinstance(listed, list) or not all(isinstance(d, str) and d.strip() for d in listed):
        raise RuleFilesError("rule_dirs in countersign.yaml must be a list of folders")
    base, found = Path(base).resolve(), []
    for name in listed:
        folder = (base / name).resolve()
        if not folder.is_dir():
            raise RuleFilesError(f"the rule folder '{name}' isn't there")
        if head is not None and Path(head).resolve() != base and folder.is_relative_to(Path(head).resolve()):
            raise RuleFilesError(f"the rule folder '{name}' is inside the pull request")
        if folder in found:
            raise RuleFilesError(f"the rule folder '{name}' is listed twice")
        found.append(folder)
    return found


def _inside(path: Path, folder: Path) -> Path:
    if not path.resolve().is_relative_to(folder):
        raise RuleFilesError(f"'{path.name}' leads outside its rule folder")
    return path


def pack_files(base: Path, config: dict, head: Path | None = None) -> list[tuple[str, Path, bool]]:
    """(name, file, private) for each pack turned on in countersign.yaml, in that order."""
    folders, files = rule_dirs(base, config, head), []
    for name in config.get("packs") or []:
        if not isinstance(name, str) or not name.replace("-", "").replace("_", "").isalnum():
            raise RuleFilesError("a pack name may only have letters, numbers, - and _")
        hits = [(name, p, False) for p in [OWN / "packs" / f"{name}.yaml"] if p.is_file()]
        hits += [(name, _inside(f / "packs" / f"{name}.yaml", f), True)
                 for f in folders if (f / "packs" / f"{name}.yaml").is_file()]
        if len(hits) != 1:
            raise RuleFilesError(f"the pack '{name}' " + ("is in more than one place" if hits else "can't be found"))
        files += hits
    return files


def library_files(base: Path, config: dict, head: Path | None = None) -> list[tuple[Path, bool]]:
    """(file, private). Private patterns come first: the first match wins, and they are more specific."""
    private = [(_inside(p, f), True) for f in rule_dirs(base, config, head)
               for p in sorted((f / "library").glob("*.yaml"))]
    return private + [(OWN / "library" / "money_bugs.yaml", False)]


def _read(path: Path, key: str) -> list[dict]:
    try:
        data = yaml.safe_load(path.read_text())
        entries = data[key]
        assert isinstance(entries, list) and all(isinstance(e, dict) and isinstance(e.get("id"), str) for e in entries)
    except Exception:  # a YAML error quotes the file, and the file may be private
        raise RuleFilesError(f"'{path.name}' can't be read as a list of {key} with ids") from None
    return entries


def _check_rule(rule: dict, path: Path, names: set[str]) -> None:
    parts = str(rule["check"]).split()
    number = lambda t: t.lstrip("-").replace(".", "", 1).isdigit()
    applies = rule.get("applies_to")
    ok = (len(parts) == 3 and parts[1] in COMPARE and all(t in names or number(t) for t in (parts[0], parts[2]))
          and isinstance(rule.get("message"), str)
          and (not applies or (isinstance(applies, dict) and {"field", "is"} <= set(applies))))
    if not ok:
        raise RuleFilesError(f"the rule '{rule['id']}' in '{path.name}' isn't a valid rule")


def load_pack_rules(base: Path, config: dict, names: set[str], head: Path | None = None) -> list[dict]:
    """Active rules from the packs that are on. Rules marked reference or pending aren't checked yet."""
    rules = []
    for name, path, private in pack_files(base, config, head):
        for rule in _read(path, "rules"):
            if rule.get("status", "active") == "active" and rule.get("check"):
                _check_rule(rule, path, names)
                rules.append({**rule, "pack": name, "private": private})
    return rules


def load_patterns(base: Path, config: dict, head: Path | None = None) -> list[dict]:
    patterns = []
    for path, private in library_files(base, config, head):
        for p in _read(path, "patterns"):
            spot, only = p.get("spot"), p.get("only_if")
            if not (isinstance(spot, dict) and SPOTS & set(spot)
                    and all(isinstance(p.get(k), str) for k in ("name", "cause", "fix"))
                    and all(isinstance(spot.get(k, 1), (int, float)) for k in ("ratio", "tolerance", "max_paise", "min_rows", "min_share"))
                    and (not only or (isinstance(only, dict) and "field" in only))):
                raise RuleFilesError(f"the pattern '{p['id']}' in '{path.name}' isn't a valid pattern")
            if any(p["id"] == other["id"] for other in patterns):
                raise RuleFilesError(f"the pattern id '{p['id']}' is used twice")
            patterns.append({**p, "private": private})
    return patterns
