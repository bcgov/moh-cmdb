"""Resolve human-readable CSV values (OS name, VLAN id, FQDN, host name, lookup code) to CMDB card ids."""


class New:
    """Placeholder for a referenced card that does not exist yet and will be created at write time."""

    def __init__(self, target, code):
        self.target, self.code = target, code

    def __str__(self):
        return f"(new {self.target} '{self.code}')"

    __repr__ = __str__


class Resolver:
    def __init__(self, client):
        self.client = client
        self._cards = {}     # (class, attr) -> {lowercase value: id}
        self._lookups = {}   # type -> {lowercase code/description: id}

    def _index(self, target, attr):
        k = (target, attr)
        if k not in self._cards:
            self._cards[k] = {str(c[attr]).strip().lower(): c["_id"]
                              for c in self.client.list_cards(target) if c.get(attr) not in (None, "")}
        return self._cards[k]

    def card(self, ref, value):
        for attr in ref.match:
            hit = self._index(ref.target, attr).get(value.strip().lower())
            if hit is not None:
                return hit
        if ref.create:
            return New(ref.target, value.strip())
        raise ValueError(f"{ref.target} '{value}' not found in CMDB")

    def lookup(self, lookup_type, value):
        if lookup_type not in self._lookups:
            idx = {}
            for v in self.client.list_lookup_values(lookup_type):
                for f in ("description", "code"):
                    if v.get(f):
                        idx.setdefault(str(v[f]).strip().lower(), v["_id"])
            self._lookups[lookup_type] = idx
        hit = self._lookups[lookup_type].get(value.strip().lower())
        if hit is None:
            raise ValueError(f"{lookup_type} value '{value}' not found in CMDB")
        return hit

    def materialize(self, attrs):
        """Create any New placeholders (once each) and return attrs holding only real ids."""
        out = {}
        for a, v in attrs.items():
            if isinstance(v, New):
                created = self.client.create_card(v.target, {"Code": v.code, "Description": v.code})
                idx = self._index(v.target, "Code")
                idx[v.code.lower()] = created["_id"]
                v = created["_id"]
            out[a] = v
        return out
