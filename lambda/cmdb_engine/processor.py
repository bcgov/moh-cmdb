"""Upsert engine: match CSV rows to CMDB cards, update what changed, create what is new."""
import csv
import io
from dataclasses import dataclass, field

from .mapping import PROFILES, row_to_attributes
from .resolve import Resolver


@dataclass
class Result:
    row: int
    key: str
    action: str            # created | updated | unchanged | skipped | error | would_create | would_update
    changes: dict = field(default_factory=dict)   # attr -> (old, new)
    detail: str = ""


def _same(old, new):
    if old is None or old == "":
        return new is None or new == ""
    return str(old).strip() == str(new).strip()


def parse_csv(text):
    reader = csv.DictReader(io.StringIO(text))
    reader.fieldnames = [f.strip().lower() for f in (reader.fieldnames or [])]
    return list(reader)


def _row_type(prof, row):
    return (row.get(prof.type_column) or "").strip().lower() if prof.type_column else ""


def _resolve(prof, resolver, row, card, type_of):
    """Resolve reference / lookup columns of one row to ids. Raises ValueError with a readable reason."""
    out = {}
    rtype = _row_type(prof, row)
    if prof.type_column:
        if card is None:
            if rtype not in prof.type_map:
                raise ValueError(f"new record needs '{prof.type_column}' = {' / '.join(prof.type_map)}")
        else:
            current = type_of.get(card.get("_type"))
            if rtype and current and rtype != current:
                raise ValueError(f"{prof.type_column} '{rtype}' does not match existing {current} server; "
                                 "records are never reclassified")
            rtype = current or rtype
    for col, ref in prof.refs.items():
        value = (row.get(col) or "").strip()
        if not value:
            continue
        if ref.only_types and rtype not in ref.only_types:
            raise ValueError(f"column '{col}' only applies to {' / '.join(ref.only_types)} servers")
        out[ref.attr] = resolver.card(ref, value)
    for col, (attr, ltype) in prof.lookups.items():
        value = (row.get(col) or "").strip()
        if value:
            out[attr] = resolver.lookup(ltype, value)
    return out


def process(client, csv_text, profile="infra_server", dry_run=False, confirm=None, allow_create=True):
    """Process CSV text against a profile (name or Profile). Returns a list of Result.

    confirm(result) -> bool is an optional hook called before each write (interactive runs).
    allow_create=False turns would-be creates into skips.
    """
    prof = PROFILES[profile] if isinstance(profile, str) else profile
    rows = parse_csv(csv_text)
    existing = {c[prof.key_attribute].strip().lower(): c
                for cls in (prof.load_classes or (prof.class_name,))
                for c in client.list_cards(cls) if c.get(prof.key_attribute)}
    parents = {}
    if prof.parent:
        parents = {c["Code"].strip().lower(): c["_id"]
                   for c in client.list_cards(prof.parent["class"]) if c.get("Code")}
    resolver = Resolver(client)
    type_of = {v: k for k, v in prof.type_map.items()}
    seen, results = set(), []

    for i, row in enumerate(rows, start=2):   # row 1 is the header
        label = ":".join((row.get(c) or "?").strip() for c in prof.key_columns)
        try:
            key, attrs = row_to_attributes(prof, row)
            if prof.parent:
                pcode = (row.get(prof.parent["column"]) or "").strip().lower()
                if pcode not in parents:
                    raise ValueError(f"parent {prof.parent['class']} '{pcode}' not found in CMDB")
                attrs[prof.parent["attribute"]] = parents[pcode]
            card = existing.get(key.lower())
            attrs.update(_resolve(prof, resolver, row, card, type_of))
        except ValueError as e:
            results.append(Result(i, label, "error", detail=str(e)))
            continue
        if key.lower() in seen:
            results.append(Result(i, key, "skipped", detail="duplicate key in file"))
            continue
        seen.add(key.lower())

        try:
            if card is None:
                create_cls = prof.type_map.get(_row_type(prof, row), prof.class_name)
                for a, (ltype, code) in prof.create_defaults.items():
                    attrs.setdefault(a, resolver.lookup(ltype, code))
                res = Result(i, key, "would_create" if dry_run else "created",
                             {a: (None, v) for a, v in attrs.items()})
                if not allow_create:
                    res.action, res.detail = "skipped", "new record; creation not allowed"
                elif not dry_run:
                    if confirm and not confirm(res):
                        res.action, res.detail = "skipped", "declined"
                    else:
                        created = client.create_card(create_cls, resolver.materialize(attrs))
                        existing[key.lower()] = created
            else:
                changes = {a: (card.get(a), v) for a, v in attrs.items()
                           if a != prof.key_attribute and not _same(card.get(a), v)}
                # Description is managed only when the file supplies it; otherwise leave manual edits alone.
                if not (row.get("description") or "").strip() and not prof.description_col:
                    changes.pop("Description", None)
                if not changes:
                    res = Result(i, key, "unchanged")
                else:
                    res = Result(i, key, "would_update" if dry_run else "updated", changes)
                    if not dry_run:
                        if confirm and not confirm(res):
                            res.action, res.detail = "skipped", "declined"
                        else:
                            client.update_card(card.get("_type", prof.class_name), card["_id"],
                                               resolver.materialize({a: new for a, (_, new) in changes.items()}))
            results.append(res)
        except Exception as e:   # one bad row must not abort the batch
            results.append(Result(i, key, "error", detail=str(e)))
    return results
